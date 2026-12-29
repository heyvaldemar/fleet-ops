#!/usr/bin/env python3
"""Fail when a pinned version is named by a critical or high security advisory
of the project that ships it.

    GH_TOKEN=... scripts/check-advisories.py
    scripts/check-advisories.py selftest   no network: recorded answers

The freshness check says a pin is behind, never that it is dangerous. GitHub's
global advisory database does not close the gap: on 29 December 2026 it still
returned an empty list for Argo CD 3.6.4, two weeks after the project had
published two critical advisories for it. So this reads each project's own
advisories, GET /repos/<owner>/<name>/security-advisories.

ONE FILE FOR EVERY REPOSITORY THAT OPTS IN. fleet-ops keeps it as
templates/check-advisories.py, a repository carries a byte-for-byte copy as
scripts/check-advisories.py, and fleet conformance holds the copy to the
template. What it watches is in advisories.json at the repository root. A
repository without the copy is not touched.

advisories.json:

  watch     {name: entry}, each entry:
              repository      owner/name of the project on GitHub
              version         {"file": path, "pattern": regex with one group}:
                              where the pinned version is read; every match
                              must be the same version
              packages        the names the project gives the package in its
                              advisories. An advisory that names one of them is
                              judged by those rows alone (Argo CD lists its v2
                              module with no upper bound beside the v3 ranges);
                              an advisory that names none is judged by all
              expect          advisory ids the project has published. An answer
                              without one of them is not an answer: an empty or
                              cut list must never read as clean
              publishes_none  true, in place of expect, for a project that has
                              published nothing
              two_part_releases
                              true for a project whose releases have two numbers
                              ("4.48"). Without it a two-number pin is a line,
                              not a release, and is not checked
  reviewed  {advisory id: {"version": ..., "updated_at": ..., "why": ...}}: a
            person read it and it does not apply to this pin. It holds for that
            revision of the advisory and that version of the pin; an edit or a
            moved pin is judged again

A key this file does not know fails the run.

HOW A RANGE IS READ. Projects type these by hand: "< 1.2.3", "a || b", "1.2.0
through 1.4.1", "1.27.0, 1.26.4", "All versions" and much else. Where a form
can be read two ways, the reading that calls more versions affected wins. Two
things narrow it, both from the advisory's own patched_versions, and only when
that field is a plain list of whole versions and every part of the range was
read: a pin at or above every fix on its own minor line is fixed, unless the
range names a later version of that line; and a range with no upper bound ends
at the highest fix, unless it starts after it. What cannot be read is
not checked, which fails the run for a critical or high advisory as an affected
pin does.

The second of those two is an inference about a range that has no end, so what
it decides is in view: every run names, in a line of its own, the advisories
that only that reading keeps from counting against the pin.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = "advisories.json"
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
# One refused or broken request must not turn a day red: three tries.
WAITS = (30, 90)
API = "https://api.github.com/"
SERIOUS = ("critical", "high")
ANY = 10 ** 9  # the "x" of 1.2.x, and the open end of "<= 1.2"
ADVISORY_ID = re.compile(r"GHSA(-[23456789cfghjmpqrvwx]{4}){3}")

security, not_checked, warnings, notes = [], [], [], []
# (name, advisory id, severity) cleared only because an open range was ended.
by_open_end = []


class ConfigError(Exception):
    """advisories.json cannot be trusted to say what to watch."""


class Unchecked(Exception):
    """No trustworthy answer: the pin is neither clean nor affected."""


def clean(text, limit=90):
    """Text from an advisory, safe to print: one line, no workflow command."""
    text = re.sub(r"\s+", " ", str(text)).replace("::", ": :").strip()
    return text if len(text) <= limit else text[:limit] + "..."


# --- Versions and ranges --------------------------------------------------------

VERSION = r"[vV]?\d+(?:\.(?:\d+|x)){0,3}(?:-[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?"
PRERELEASE = re.compile(r"(?i)(alpha|beta|rc|preview|pre|dev)[0-9A-Za-z.]*")


def key(version, top=False):
    """A version as (major, minor, patch, fourth, release), or None when it
    cannot be ordered. A release sorts above its own candidates. A missing part
    and an "x" mean the start of the line, or its end when `top`: a lower bound
    and an upper bound of "1.2.x" are different versions. A suffix that is not
    a prerelease ("-1", "-security-01") may sit either side of the release, so
    it is not guessed at."""
    m = re.fullmatch(r"[vV]?(\d+(?:\.(?:\d+|x)){0,3})(?:-([0-9A-Za-z.]+))?", version)
    if not m or (m.group(2) and not PRERELEASE.fullmatch(m.group(2))):
        return None
    fill = ANY if top else 0
    nums = [fill if p == "x" else int(p) for p in m.group(1).split(".")]
    nums += [fill] * (4 - len(nums))
    return tuple(nums) + (0 if m.group(2) else 1,)


def fixed_versions(row, least=3):
    """The fixes a row names, when "patched_versions" is a plain list of whole
    versions, and nothing otherwise: text that only mentions a version must not
    clear a pin. `least` is how many numbers the project's releases have."""
    text = str(row.get("patched_versions") or "").replace("`", "").replace("\\", "").strip()
    found = []
    for part in re.split(r",|;|\|\||\band\b", text):
        if not part.strip():
            continue
        m = re.fullmatch(r"(?:>=|=)?\s*(%s)" % VERSION, part.strip())
        if not m or not re.match(r"[vV]?\d+(\.\d+){%d}" % (least - 1), m.group(1)) or key(m.group(1)) is None:
            return []
        found.append(key(m.group(1)))
    return found


def alternative(text, pinned):
    """(affected, has an upper bound, a bound on the pin's own line holds it,
    the lower bounds the pin has reached) for one alternative of a range, or
    None when it cannot be read."""
    s = text.strip().rstrip(".").strip()
    if re.fullmatch(r"(?i)all(\s+versions)?", s):
        return True, False, False, []
    lower_word = upper_word = False
    # A hyphen with no spaces between two whole versions is a range.
    s = re.sub(r"(?<![\w.-])([vV]?\d+\.\d+\.\d+)-([vV]?\d+\.\d+\.\d+)(?![\w.-])", r"\1 through \2", s)
    m = re.fullmatch(r"(?i)all versions (?:until|prior to|before)\s+(.*)", s)
    if m:
        s, upper_word = m.group(1), True
    m = re.fullmatch(r"(?i)(.*?)\s+(?:or older|and earlier|and before|and below)", s)
    if m:
        s, upper_word = m.group(1), True
    m = re.fullmatch(r"(?i)(.*?)\s+(?:or newer|or later|and later|and newer|and above)", s)
    if m:
        s, lower_word = m.group(1), True
    lowers, uppers, exact, bare = [], [], [], []
    m = re.fullmatch(r"(%s)(?:\s*–\s*|\s+-\s+|\s+(?:through|until|to)\s+)(%s)(.*)" % (VERSION, VERSION), s)
    if m:
        lowers.append((key(m.group(1)), True))
        uppers.append((key(m.group(2), True), True))
        s = m.group(3)
    token = re.compile(r"(?:\s*(?:,|\band\b))*\s*(>=|<=|>|<|=)?\s*(%s)" % VERSION)
    at = 0
    while at < len(s):
        t = token.match(s, at)
        if not t:
            if re.fullmatch(r"[\s,]*", s[at:]):
                break
            return None
        op, v = t.group(1), t.group(2)
        at = t.end()
        if op in (">=", ">"):
            lowers.append((key(v), op == ">="))
        elif op == "<=":
            uppers.append((key(v, True), True))
        elif op == "<":
            uppers.append((key(v, "x" in v.split("-")[0]), False))
        elif op == "=":
            exact.append((key(v), key(v, True)))
        else:
            bare.append(v)
    if not (lowers or uppers or exact or bare):
        return None
    # A direction word this cannot apply to what it follows is not dropped.
    if lower_word and (uppers or exact):
        return None
    if upper_word and (lowers or exact):
        return None
    if lower_word:
        lowers += [(key(v), True) for v in bare]
    elif bare:
        # A bare list names the last affected release of each line.
        uppers += [(key(v, True), True) for v in bare]
    elif upper_word:
        uppers = [(u, True) for u, _ in uppers]
    if any(b is None for b, _ in lowers + uppers) or any(None in e for e in exact):
        return None
    if any(low <= pinned <= high for low, high in exact):
        return True, True, True, []
    if not (lowers or uppers):
        return False, True, False, []
    # Several bounds in one alternative: the widest interval they allow.
    low = min(lowers, key=lambda b: (b[0], not b[1])) if lowers else None
    high = max(uppers, key=lambda b: (b[0], b[1])) if uppers else None
    above = low is None or pinned > low[0] or (low[1] and pinned == low[0])
    below = high is None or pinned < high[0] or (high[1] and pinned == high[0])
    held = any(u[:2] == pinned[:2] and (pinned < u or (inclusive and pinned == u)) for u, inclusive in uppers)
    return above and below, high is not None, above and held, [b for b, _ in lowers if b <= pinned]


def affects(row, pinned, least=3, open_ends=True):
    """True, False, or None (cannot be read) for one row of an advisory's
    "vulnerabilities". open_ends=False leaves a range with no upper bound open."""
    patched = fixed_versions(row, least)
    text = str(row.get("vulnerable_version_range") or "").replace("`", "").replace("\\", "").strip()
    verdicts = [alternative(a, pinned) for a in re.split(r"\|\||;", text) if a.strip()]
    readable = [v for v in verdicts if v is not None]
    hit = any(affected for affected, _, _, _ in readable)
    # A fix clears a pin only when every part of the range was read: what was
    # not read may say otherwise. One readable part that holds the pin is
    # enough to say it is affected.
    if not verdicts or len(readable) != len(verdicts):
        return True if hit else None

    def starts_after(fix):
        # The range takes the pin from a version later than this fix.
        return any(affected and any(low > fix for low in lows) for affected, _, _, lows in readable)

    # A fix on the pin's own minor line clears it, unless the range names a
    # version of that line the pin has not reached.
    line = [p for p in patched if p[:2] == pinned[:2]]
    if (line and pinned >= max(line) and not any(held for _, _, held, _ in readable)
            and not starts_after(max(line))):
        return False
    if not hit:
        return False
    if (open_ends and patched and not any(bounded for _, bounded, _, _ in readable) and pinned > max(patched)
            and not starts_after(max(patched))):
        return False
    return True


def judge(advisory, pinned, packages, least=3, open_ends=True):
    """(affected / None, the fixes named) for one advisory."""
    rows = advisory.get("vulnerabilities") or []
    named = [r for r in rows if str((r.get("package") or {}).get("name") or "").strip() in packages]
    rows = named or rows
    if not rows:
        return None, ""
    verdicts = [affects(r, pinned, least, open_ends) for r in rows]
    fixes = []
    for r in rows:
        for v in re.findall(VERSION, str(r.get("patched_versions") or "")):
            if v not in fixes:
                fixes.append(v)
    verdict = True if True in verdicts else None if None in verdicts else False
    return verdict, ", ".join(fixes)


# --- The answers ----------------------------------------------------------------

def http(url):
    """(body, the next page's address or None)."""
    headers = {"User-Agent": "check-advisories", "Accept": "application/vnd.github+json"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
        link = r.headers.get("Link") or ""
        body = r.read()
    m = re.search(r'<([^>]+)>;\s*rel="next"', link)
    return body, m.group(1) if m else None


def page(url):
    error = None
    for wait in (0,) + tuple(WAITS):
        time.sleep(wait)
        try:
            body, following = http(url)
            data = json.loads(body)
            if not isinstance(data, list):
                raise ValueError("the answer is not a list")
            return data, following
        except urllib.error.HTTPError as e:
            error = "HTTP %d" % e.code
            if e.code == 404:
                break
        except (OSError, ValueError) as e:  # URLError, timeout, a cut answer
            error = "%s: %s" % (type(e).__name__, e)
    raise Unchecked(clean(error))


def advisories(repository):
    url = API + "repos/%s/security-advisories?state=published&per_page=100" % repository
    found = []
    while url:
        if not url.startswith(API):
            raise Unchecked("the next page is not on api.github.com")
        data, url = page(url)
        found += data
    return found


# --- What is watched ------------------------------------------------------------

ENTRY_KEYS = {"repository", "version", "packages", "expect", "publishes_none", "two_part_releases"}


def validate_config(cfg):
    if not isinstance(cfg, dict) or set(cfg) - {"watch", "reviewed"}:
        raise ConfigError("%s takes \"watch\" and \"reviewed\", nothing else" % CONFIG_FILE)
    watch = cfg.get("watch")
    if not isinstance(watch, dict) or not watch:
        raise ConfigError("\"watch\" names nothing to watch")
    for name, entry in watch.items():
        if not isinstance(entry, dict) or set(entry) - ENTRY_KEYS:
            raise ConfigError("%s: the keys are %s" % (name, ", ".join(sorted(ENTRY_KEYS))))
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", str(entry.get("repository", ""))):
            raise ConfigError("%s: \"repository\" is owner/name" % name)
        version = entry.get("version")
        if not isinstance(version, dict) or set(version) != {"file", "pattern"}:
            raise ConfigError("%s: \"version\" is {\"file\": ..., \"pattern\": ...}" % name)
        try:
            groups = re.compile(version["pattern"]).groups
        except (re.error, TypeError):
            raise ConfigError("%s: the version pattern is not a regular expression" % name)
        if groups != 1:
            raise ConfigError("%s: the version pattern needs exactly one group" % name)
        if not isinstance(entry.get("packages", []), list):
            raise ConfigError("%s: \"packages\" is a list" % name)
        if entry.get("two_part_releases", True) is not True:
            raise ConfigError("%s: \"two_part_releases\" is true or absent" % name)
        expect, none = entry.get("expect"), entry.get("publishes_none")
        ids = isinstance(expect, list) and expect and all(ADVISORY_ID.fullmatch(str(i)) for i in expect)
        if not (ids and none is None) and not (none is True and expect is None):
            raise ConfigError("%s: give \"expect\", advisory ids the project has published, or "
                              "\"publishes_none\": true if it has published none" % name)
    for ident, review in cfg.get("reviewed", {}).items():
        if (not ADVISORY_ID.fullmatch(ident) or not isinstance(review, dict)
                or set(review) != {"version", "updated_at", "why"}
                or not all(isinstance(review[k], str) and review[k].strip() for k in review)
                or not re.fullmatch(r"\d+(\.\d+){1,3}", review["version"])):
            raise ConfigError("reviewed %s: give the pinned \"version\" it was read for, the advisory's "
                              "\"updated_at\" and \"why\"" % clean(ident))
    return cfg


def load_config():
    try:
        with open(os.path.join(ROOT, CONFIG_FILE), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError("%s cannot be read: %s" % (CONFIG_FILE, e))
    return validate_config(cfg)


def pinned_version(version, least=3):
    try:
        with open(os.path.join(ROOT, version["file"]), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        raise Unchecked("%s cannot be read" % version["file"])
    found = sorted(set(re.findall(version["pattern"], text)))
    if len(found) != 1 or not re.fullmatch(r"[vV]?\d+(\.\d+){%d,3}" % (least - 1), found[0]):
        raise Unchecked("%s gives %s for the version pattern, not one plain release"
                        % (version["file"], clean(found) if found else "nothing"))
    return found[0]


def holds(review, advisory, pinned):
    """A reading is of one revision of the advisory and one version of the pin."""
    return review["updated_at"] == advisory.get("updated_at") and key(review["version"]) == pinned


def check(name, entry, reviewed):
    least = 2 if entry.get("two_part_releases") else 3
    try:
        version = pinned_version(entry["version"], least)
        published = advisories(entry["repository"])
        ids = {a.get("ghsa_id") for a in published}
        missing = [i for i in entry.get("expect", []) if i not in ids]
        if missing:
            raise Unchecked("%s answered %d advisories without %s, which it has published"
                            % (entry["repository"], len(published), ", ".join(missing)))
    except Unchecked as e:
        not_checked.append("%s: not checked: %s" % (name, e))
        return
    if entry.get("publishes_none"):
        if not published:
            notes.append("%s %s: %s has published no advisory" % (name, version, entry["repository"]))
            return
        warnings.append("%s: %s now publishes advisories: replace publishes_none with expect"
                        % (name, entry["repository"]))
    pinned, packages, hits = key(version), set(entry.get("packages", [])), 0
    for advisory in published:
        if advisory.get("withdrawn_at"):
            continue
        verdict, fixes = judge(advisory, pinned, packages, least)
        ident = str(advisory.get("ghsa_id"))
        ident = ident if ADVISORY_ID.fullmatch(ident) else "GHSA-unreadable"
        severity = advisory.get("severity")
        severity = severity if severity in ("critical", "high", "medium", "low") else "unrated"
        if verdict is False:
            if judge(advisory, pinned, packages, least, open_ends=False)[0] is not False:
                by_open_end.append((name, ident, severity))
            continue
        url = "https://github.com/%s/security/advisories/%s" % (entry["repository"], ident)
        review = reviewed.get(ident)
        if review and holds(review, advisory, pinned):
            notes.append("%s %s: %s (%s) was reviewed: %s" % (name, version, ident, severity, review["why"]))
            continue
        again = " (its review no longer holds: edited, or read for another version)" if review else ""
        serious = severity in SERIOUS or severity == "unrated"
        if verdict is None:
            if serious:
                ranges = "; ".join(str(r.get("vulnerable_version_range")) for r in advisory.get("vulnerabilities") or [])
                not_checked.append("%s %s: not checked: %s (%s) has a range this cannot read%s: \"%s\" %s"
                                   % (name, version, ident, severity, again, clean(ranges), url))
                hits += 1
            continue
        line = "%s %s: %s (%s)%s, fixed in %s %s" % (name, version, ident, severity, again,
                                                     clean(fixes) or "no version yet", url)
        (security if serious else warnings).append(line)
        hits += 1
    if not hits:
        notes.append("%s %s: none of %d advisories of %s names it at critical or high"
                     % (name, version, len(published), entry["repository"]))


def open_end_line():
    """What only the open-range reading clears, in one line."""
    line = "cleared by the open-range rule alone: %d" % len(by_open_end)
    if not by_open_end:
        return line
    serious = sum(1 for _, _, severity in by_open_end if severity in SERIOUS or severity == "unrated")
    named = {}
    for name, ident, _ in by_open_end:
        named.setdefault(name, []).append(ident)
    return "%s (%d critical or high): %s" % (line, serious, "; ".join(
        "%s %s" % (name, " ".join(sorted(idents))) for name, idents in named.items()))


def report():
    for line in security:
        print("::error::SECURITY %s" % line)
    for line in not_checked:
        print("::error::%s" % line)
    for line in warnings:
        print("::warning::%s" % line)
    for line in notes:
        print("ok  %s" % line)
    opened = open_end_line()
    print(("::notice::" if by_open_end else "") + opened)
    total = "%d in a critical or high advisory, %d not checked" % (len(security), len(not_checked))
    print(total)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Security advisories\n\n%s\n\n" % total)
            for title, lines in (("Affected", security), ("Not checked", not_checked),
                                 ("Medium and low", warnings), ("Clear", notes),
                                 ("Cleared by the open-range reading", [opened] if by_open_end else [])):
                if lines:
                    f.write("### %s\n\n%s\n\n" % (title, "\n".join("- " + l for l in lines)))
    return 1 if security or not_checked else 0


def reset():
    for found in (security, not_checked, warnings, notes, by_open_end):
        del found[:]


def main(cfg=None):
    reset()
    try:
        cfg = load_config() if cfg is None else validate_config(cfg)
    except ConfigError as e:
        print("::error::%s" % e)
        return 1
    for name, entry in cfg["watch"].items():
        check(name, entry, cfg.get("reviewed", {}))
    return report()


# --- The selftest ---------------------------------------------------------------

# Argo CD's two critical advisories of 15 December 2026 as the API returned
# them on 29 December: the rows that matter, nothing else of them.
V3_RANGE = ">= 3.0.0, < 3.4.19 || >= 3.5.0, < 3.5.13 || >= 3.6.0, < 3.6.7"
V3_FIXED = "3.4.19, 3.5.13, 3.6.7"
ARGO = "github.com/argoproj/argo-cd"


def row(package, vulnerable, patched=""):
    return {"package": {"ecosystem": "go", "name": package}, "vulnerable_version_range": vulnerable,
            "patched_versions": patched}


def recorded(ident, rows, severity="critical", updated="2026-12-15T21:53:27Z", withdrawn=None):
    return {"ghsa_id": ident, "severity": severity, "updated_at": updated, "withdrawn_at": withdrawn,
            "vulnerabilities": rows}


GIT_DIRECTORY = recorded("GHSA-32j2-vqvw-hj3m", [row(ARGO, ">= 1.8.0, < 2.0.0"), row(ARGO + "/v2", ">= 2.0.0"),
                                                 row(ARGO + "/v3", V3_RANGE, V3_FIXED)])
RELEASE_NAME = recorded("GHSA-43vj-mr2c-f2gw", [row(ARGO + "/v2", ">= 2.1.0"), row(ARGO + "/v3", V3_RANGE, V3_FIXED)])

# (range, patched, version, expected): forms taken from real advisories.
RANGES = [
    (V3_RANGE, V3_FIXED, "3.6.4", True), (V3_RANGE, V3_FIXED, "3.6.7", False), (V3_RANGE, "", "3.5.0", True),
    (V3_RANGE, "", "3.4.19", False), ("< 1.2.3", "", "1.2.3", False), ("<=1.2.3", "", "1.2.3", True),
    ("<= 1.36", "", "1.36.9", True), ("> 1.0.0", "", "1.0.0", False), (">=1.29 <1.31", "", "1.30.0", True),
    (">= 1.18.0, <= 1.20.2", "", "1.21.3", False), ("< 1.8.4, < 1.9.1", "", "1.9.0", True),
    ("< 1.8.4, < 1.9.1", "1.8.4, 1.9.1", "1.9.1", False), ("< 3.5.3 ; >= 3.6.0 and <3.11.3", "", "3.16.0", False),
    ("3.0.0-rc1 through 3.2.0-rc1, 3.1.6, 3.0.17", "", "3.1.0", True), ("v0.10.0–v1.3.1", "", "2.15.0", False),
    ("0.10.1 until 0.19.2", "", "0.15.0", True), ("3.2.0 - 3.3.8", "", "3.6.4", False),
    ("1.27.0, 1.26.4, 1.25.9", "", "1.40.2", False), ("1.27.0, 1.26.4, 1.25.9", "", "1.26.0", True),
    ("1.14.2, 1.13.2, 1.12.4 or older", "", "1.40.2", False), ("2.2 or newer", "", "8.6.4", True),
    ("1.17.1, 1.16.2, 1.15.3, and 1.14.6", "", "1.40.2", False), ("1.17.1, and 1.14.6", "", "1.16.0", True),
    ("V1.21.0 and earlier", "", "1.20.0", True), ("6.2.x", "", "6.2.14", True), ("6.2.x", "", "8.6.4", False),
    ("All versions", "", "9.9.9", True), ("all versions until 2.11.0, 2.10.9", "", "3.6.7", False),
    ("\\>= 1.11.0, \\<= 1.16.2", "", "1.20.0", False), ("`<= v1.18.2`", "", "1.18.2", True),
    (">= 2.0.0", "2.11.6", "3.6.7", False), (">= 2.0.0", "", "3.6.7", True),
    (">= 1.0.0", "3.4.19", "3.4.0", True),
    ("main @ 21168fdf", "", "1.20.0", None), ("Grafana Enterprise 8.1.0 - 8.4.5", "", "13.3.2", None),
    (">= 4.0 (32-bit only)", "", "8.6.4", None), ("", "", "1.0.0", None),
    ("< 1.0.0 || somewhere on main", "", "0.9.0", True), ("< 1.0.0 || somewhere on main", "", "1.5.0", None),
    # A wildcard is the start of its line below and the end of it above.
    (">= 3.6.x, < 3.7.2", "", "3.6.4", True), ("3.6.x through 3.7.x", "", "3.6.4", True),
    ("= 3.6.x", "", "3.6.4", True), ("= 3.6.x", "", "3.7.0", False),
    # What cannot be ordered is not guessed at.
    ("< 1.2.3.1", "", "1.2.3", True), ("< 1.2.3-patch1", "", "1.2.3", None),
    (">= 1.0.0", "1.2.3+security-01", "1.2.3", True), (">= 1.0.0", "1.2.3-1", "1.2.3", True),
    (">= 1.0.0", "1.2.3.1", "1.2.3", True), (">= 1.0.0", "see the 1.2.0 notes", "1.5.0", True),
    # A fix clears a pin only if the range does not say otherwise.
    (">= 3.6.0, < 3.6.7", "3.6.3", "3.6.4", True), (">= 1.0.0", "1.4.1, 1.4.5", "1.4.3", True),
    ("< 3.7.0", "3.5.13", "3.6.4", True), (">= 1.0.0", "1.2.0, see the notes", "1.5.0", True),
    ("< 1.36.0", "1.35.8", "1.35.8", False), ("1.36.3, 1.35.7", "1.36.4, 1.35.8", "1.35.8", False),
    ("1.8.3-1.8.4", "1.8.5", "1.20.0", False), ("1.8.3-1.8.4", "", "1.8.4", True),
    ("1.35.0, 1.34.0-4", "1.35.1, 1.34.5", "1.40.2", None),
    ("3.6.0 up to 3.6.6", "3.6.3", "3.6.4", None), ("", "3.6.3", "3.6.4", None),
    (">= 3.6.5", "3.6.3", "3.6.6", True), (">= 3.6.0", "3.4.19", "3.6.4", True),
    ("< 1.0.0 || >= 3.6.5", "3.6.3", "3.6.6", True),
    ("= 1.2.3 and earlier", "", "1.2.0", None), ("1.2.0 through 1.4.1 or newer", "", "1.5.0", None),
    ("= 3.6.0 or later", "", "3.6.4", None),
]


def selftest():
    """Each rule against an answer that must turn the run red and one that must
    not. tests/test-check-advisories.sh in fleet-ops breaks each rule in turn
    and requires this to fail."""
    global http, ROOT, WAITS
    import contextlib
    import io
    import shutil
    import tempfile
    saved = http, ROOT, WAITS, os.environ.pop("GITHUB_STEP_SUMMARY", None)
    failures = []

    for text, patched, version, want in RANGES:
        got = affects(row("p", text, patched), key(version))
        if got is not want:
            failures.append("range %r (patched %r) at %s: wanted %s, got %s" % (text, patched, version, want, got))

    ROOT = tempfile.mkdtemp()
    WAITS = (0, 0)
    calls = []
    pages = {}

    def answer(url):
        calls.append(url)
        answers = pages[url]
        now = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(now, Exception):
            raise now
        body, following = now
        return body if isinstance(body, bytes) else json.dumps(body).encode(), following

    http = answer
    first = API + "repos/argoproj/argo-cd/security-advisories?state=published&per_page=100"
    second = first + "&after=2"

    def pin(*versions):
        with open(os.path.join(ROOT, "images.yaml"), "w", encoding="utf-8") as f:
            f.write("".join("    tag: v%s@sha256:%s\n" % (v, "0" * 64) for v in versions))

    def watch(**extra):
        entry = {"repository": "argoproj/argo-cd", "version": {"file": "images.yaml", "pattern": r"tag: v([\d.]+)@"},
                 "packages": [ARGO + "/v3"], "expect": ["GHSA-32j2-vqvw-hj3m"]}
        entry.update(extra)
        return {k: v for k, v in entry.items() if v is not None}

    def run(name, answers, version=("3.6.7",), entry=None, reviewed=None, want=0, carries=(), lacks=(), tries=None):
        pin(*version)
        pages.clear()
        pages.update({url: list(a) for url, a in answers.items()})
        del calls[:]
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = main({"watch": {"argo-cd": entry or watch()}, "reviewed": reviewed or {}})
        except Exception as e:
            code = "raised %s: %s" % (type(e).__name__, clean(e))
        text = out.getvalue()
        if (code != want or any(c not in text for c in carries) or any(c in text for c in lacks)
                or (tries is not None and len(calls) != tries)):
            failures.append("%s: exit %s after %d request(s)\n%s"
                            % (name, code, len(calls), "".join("    | %s\n" % l for l in text.splitlines())))

    both = {first: [([GIT_DIRECTORY, RELEASE_NAME], None)]}
    run("3.6.4 is named by both", both, version=("3.6.4",), want=1,
        carries=("SECURITY argo-cd 3.6.4: GHSA-32j2-vqvw-hj3m (critical), fixed in 3.4.19, 3.5.13, 3.6.7",
                 "SECURITY argo-cd 3.6.4: GHSA-43vj-mr2c-f2gw", "2 in a critical or high advisory"))
    run("3.6.7 is clear, though v2 is listed with no upper bound", both, carries=("0 in a critical or high",),
        lacks=("SECURITY",))
    run("an answer without a known advisory is not clean", {first: [([RELEASE_NAME], None)]}, want=1,
        carries=("not checked", "without GHSA-32j2-vqvw-hj3m"))
    run("an empty answer is not clean", {first: [([], None)]}, want=1, carries=("answered 0 advisories",))
    run("one broken request does not turn the day red",
        {first: [urllib.error.URLError("reset"), ([GIT_DIRECTORY], None)]}, tries=2)
    run("three broken requests are not checked", {first: [urllib.error.URLError("reset")]}, want=1,
        carries=("not checked",), tries=3)
    run("a refusal is tried again", {first: [urllib.error.HTTPError(first, 429, "slow down", {}, None),
                                             ([GIT_DIRECTORY], None)]}, tries=2)
    run("a repository that is not there", {first: [urllib.error.HTTPError(first, 404, "no", {}, None)]}, want=1,
        carries=("HTTP 404",), tries=1)
    run("an error object is not a list", {first: [({"message": "rate limited"}, None)]}, want=1,
        carries=("not checked",), tries=3)
    run("a cut answer", {first: [(b"[{", None)]}, want=1, carries=("not checked",))
    run("an advisory on the second page", {first: [([GIT_DIRECTORY], second)], second: [([RELEASE_NAME], None)]},
        version=("3.6.4",), want=1, carries=("GHSA-43vj-mr2c-f2gw",), tries=2)
    run("a next page somewhere else", {first: [([GIT_DIRECTORY], "https://example.com/next")]}, want=1,
        carries=("not on api.github.com",), tries=1)
    odd = recorded("GHSA-2222-3333-4444", [row(ARGO + "/v3", "main @ 21168fdf")])
    run("a critical range that cannot be read", {first: [([GIT_DIRECTORY, odd], None)]}, want=1,
        carries=("not checked", "has a range this cannot read"))
    run("a medium range that cannot be read",
        {first: [([GIT_DIRECTORY, dict(odd, severity="medium")], None)]}, lacks=("cannot read",))
    medium = recorded("GHSA-2222-3333-5555", [row(ARGO + "/v3", "<= 3.6.7")], severity="medium")
    run("medium warns and does not fail", {first: [([GIT_DIRECTORY, medium], None)]},
        carries=("::warning::argo-cd 3.6.7: GHSA-2222-3333-5555 (medium)",))
    unrated = recorded("GHSA-2222-3333-6666", [row(ARGO + "/v3", "<= 3.6.7")], severity=None)
    run("no severity counts as serious", {first: [([GIT_DIRECTORY, unrated], None)]}, want=1,
        carries=("(unrated)",))
    withdrawn = dict(RELEASE_NAME, withdrawn_at="2026-12-20T00:00:00Z")
    run("a withdrawn advisory is not counted", {first: [([dict(GIT_DIRECTORY, withdrawn_at="x"), withdrawn], None)]},
        version=("3.6.4",), lacks=("SECURITY",))
    def read_at(version):
        return {"GHSA-32j2-vqvw-hj3m": {"version": version, "updated_at": "2026-12-15T21:53:27Z",
                                        "why": "read by a person"}}

    run("a review holds for the version it was read at", {first: [([GIT_DIRECTORY], None)]}, version=("3.6.4",),
        reviewed=read_at("3.6.4"), carries=("was reviewed: read by a person",), lacks=("SECURITY",))
    run("a review lapses when the advisory is edited",
        {first: [([dict(GIT_DIRECTORY, updated_at="2026-12-30T00:00:00Z")], None)]}, version=("3.6.4",),
        reviewed=read_at("3.6.4"), want=1, carries=("its review no longer holds",))
    for name, version in (("a review does not carry to a later patch", "3.6.2"),
                          ("a review does not carry to an earlier one", "3.6.6")):
        run(name, {first: [([GIT_DIRECTORY], None)]}, version=("3.6.4",), reviewed=read_at(version), want=1,
            carries=("its review no longer holds", "SECURITY"))
    run("a review without a version", {first: [([GIT_DIRECTORY], None)]}, tries=0, want=1,
        reviewed={"GHSA-32j2-vqvw-hj3m": {"updated_at": "2026-12-15T21:53:27Z", "why": "read"}},
        carries=("give the pinned",))
    none = watch(expect=None, publishes_none=True)
    run("a project that has published nothing", {first: [([], None)]}, entry=none,
        carries=("has published no advisory",))
    run("it publishes after all", {first: [([GIT_DIRECTORY], None)]}, version=("3.6.4",), entry=none, want=1,
        carries=("replace publishes_none with expect", "SECURITY"))
    run("two versions for one pattern", both, version=("3.6.4", "3.6.7"), want=1, carries=("not one plain release",))
    run("no version for the pattern", both, version=(), want=1, carries=("gives nothing",))
    short = {first: [([recorded("GHSA-32j2-vqvw-hj3m", [row(ARGO + "/v3", ">= 4.06", "4.49")])], None)]}
    two = watch(two_part_releases=True)
    run("two numbers are a line unless the entry says they are a release", short, version=("4.50",), want=1,
        tries=0, carries=("not one plain release",))
    run("a two-number release past its fix", short, version=("4.50",), entry=two, lacks=("SECURITY",))
    run("a two-number release before its fix", short, version=("4.48",), entry=two, want=1, carries=("SECURITY",))
    run("a prerelease pin cannot be ordered", both, version=("3.6.7-rc.1",), want=1, tries=0,
        entry=watch(version={"file": "images.yaml", "pattern": r"tag: v([\w.-]+)@"}), carries=("not one plain release",))
    for name, entry in (("neither expect nor publishes_none", watch(expect=None)),
                        ("an empty expect", watch(expect=[])),
                        ("an unknown key", watch(severity="low"))):
        run(name, both, entry=entry, want=1, carries=("::error::argo-cd:",), tries=0)
    older = recorded("GHSA-2222-3333-8888", [row(ARGO + "/v3", ">= 2.0.0", "3.4.19")])
    run("an open range ended at the fix is named", {first: [([GIT_DIRECTORY, older], None)]}, lacks=("SECURITY",),
        carries=("::notice::cleared by the open-range rule alone: 1 (1 critical or high): argo-cd GHSA-2222-3333-8888",))
    run("a medium one is named and not counted as serious",
        {first: [([GIT_DIRECTORY, dict(older, severity="medium")], None)]},
        carries=("open-range rule alone: 1 (0 critical or high)",))
    run("a bounded range is not that rule's", {first: [([GIT_DIRECTORY], None)]},
        carries=("open-range rule alone: 0",), lacks=("::notice::",))
    same = recorded("GHSA-2222-3333-9999", [row(ARGO + "/v3", ">= 1.0.0", "3.6.3")])
    run("a fix on the pin's own line is not that rule's", {first: [([GIT_DIRECTORY, same], None)]},
        carries=("open-range rule alone: 0",), lacks=("GHSA-2222-3333-9999",))
    loud = recorded("GHSA-2222-3333-7777", [row(ARGO + "/v3", "x\n::add-mask::y")])
    run("an advisory cannot write a workflow command", {first: [([GIT_DIRECTORY, loud], None)]}, want=1,
        lacks=("\n::add-mask", "::add-mask"))

    shutil.rmtree(ROOT)
    reset()
    http, ROOT, WAITS = saved[:3]
    if saved[3] is not None:
        os.environ["GITHUB_STEP_SUMMARY"] = saved[3]
    for f in failures:
        # Indented: a failing case prints the run it saw, and a line that
        # starts with ::error:: would be taken for this run's own.
        print("  FAIL %s" % f)
    print("selftest: %s (%d range forms, %d failure(s))" % ("FAILED" if failures else "ok", len(RANGES), len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:] == ["selftest"] else main())
