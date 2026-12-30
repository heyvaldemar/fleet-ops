#!/usr/bin/env python3
"""Are the jobs that watch the fleet still running at all?

    fleet-heartbeat.py [--repo owner/name] [--tolerance 2.0] [--json beat.json]
    fleet-heartbeat.py --failing       this repository's own jobs that run and fail
    fleet-heartbeat.py --fleet          the same question asked of every public repository
    fleet-heartbeat.py --private        the private half, in the house copy only (FLEET_ROLE=house)

Everything here is scheduled: the catalog daily, triage twice a day,
conformance daily, the scout and the lifecycle review on Mondays. Each one
fails loudly when it finds something wrong. None of them can fail when it stops
running, and that is the failure with no symptom - the profile keeps showing
the numbers it last wrote, the catalog keeps showing yesterday's releases, and
everything looks exactly as it did when it worked.

Three ways that happens, all of them quiet:

  - GitHub disables a scheduled workflow after 60 days without activity in the
    repository, which is a state on the workflow, not a failed run;
  - a personal access token expires, and a workflow that cannot check out the
    repository it writes to never gets far enough to do anything;
  - a schedule simply does not fire. GitHub's own documentation says scheduled
    runs may be delayed or dropped under load.

So this reads what GitHub knows about every scheduled workflow in the
repository - its state, and when it last COMPLETED a scheduled run - and goes
red when one has been quiet for longer than its own interval allows. The list
of workflows is read from the directory, never written out here: a list kept by
hand falls behind the files it describes, which is the exact fault it would be
looking for.

AND TWO THINGS NOTHING ELSE COVERS, both of them consequences of switching
off GitHub's Actions emails on 2026-09-14.

Fleet triage walks repositories whose names end in -docker-compose, -docker or
-terraform, and opens an issue for anything in them that needs a person. Twenty
one public repositories match none of those patterns — the operations tools
this account publishes among them — and a red run in one of those now reaches
nobody at all. So --fleet reports a FAILING workflow in exactly the
repositories triage does not walk, and only there: inside triage's list a red
freshness job is the designed alarm and saying it twice is how a report stops
being read.

And a Dependabot pull request nobody merged. Most repositories here carry a
workflow that merges one after its own CI goes green; three do not have that
file at all, so their pull requests sit open for ever and the notification mail
was the only thing saying so. One had been waiting thirty-six hours.

AND THE SAME QUESTION FOR THE TEMPLATES. Every repository in the fleet boots
itself in CI on a daily schedule, and that is the claim the profile makes in
one sentence. A template nobody has touched for two months is exactly the one
GitHub disables the schedule on, and the badge in its README goes on showing
the last run that happened. --fleet asks GitHub about every public repository:
any workflow it has disabled, and any schedule that has stopped firing. The
interval is not read from the cron there but measured from the runs themselves,
so a weekly job is judged as weekly without this file being told.

AND A JOB THAT RUNS AND FAILS EVERY TIME.
Everything above measures whether a schedule FIRED, which is the right question
for the fleet: a template's freshness job going red is the designed alarm, and
triage consumes it. It is the wrong question for the machinery in this
repository. Until 2026-09-14 a broken job here was covered by GitHub's own
failure email; those were switched off that day, because eighteen of every
twenty were "a robot will fix this in forty minutes". That left nothing at all
watching for the case where triage itself cannot run — an expired token, an API
that moved, a bug pushed at five o'clock. Every issue this repository opens is
gated on a FINDING, and a job that crashes produces no findings.

So --failing reads the conclusions of this repository's own scheduled runs and
reports a workflow whose latest scheduled run failed and which has not had a
successful one inside its own interval. One flake is not a finding; a job that
has been failing since yesterday is.

AND THE SAME QUESTION FOR EVERY OTHER REPOSITORY, PRIVATE ONES INCLUDED.
--fleet and --private also read what each live schedule's latest SCHEDULED runs
ended in (scheduled_outcomes): a failure the workflow has not recovered from
inside its own interval, and a run still unfinished after twelve hours. They
reuse the twenty runs the lateness check had already fetched, ask again before
reporting, leave a red run inside triage's list to triage, and print how many
live schedules they actually read ("N of M"). A gap somebody owns goes into
scripts/known-gaps.txt as `repository:workflow.yml` and is reported as standing.

WHO WATCHES THIS ONE. Two jobs run it: this heartbeat every morning, and the
weekly lab sweep. Each checks every scheduled workflow including the other, so
if the heartbeat stops the sweep says so within a week, and if the sweep stops
the heartbeat says so the next morning. If both stop at once, the cause is that
GitHub disabled the schedules, and GitHub emails about that itself. There is no
fourth case where this repository is silent and nothing anywhere notices.
"""
import argparse
import base64
import datetime
import glob
import io
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import time
import urllib.request
import sys

# `- cron:` at the start of a list item, with whatever YAML allows after it.
# THE TRAILING COMMENT IS THE POINT. The first version required the line to end
# at the closing quote, so `- cron: '0 12 * * *'  # an hour before triage` was
# not a cron line at all - and fleet-conformance.yml, whose first schedule is
# written exactly like that, came back with one schedule instead of two. A
# workflow whose only cron carried a comment would have been read as having no
# schedule and dropped from this check without a word, which is the fault this
# file exists to catch, committed by the file itself.
CRON = re.compile(r"^\s+-\s*cron:\s*(?:'([^']*)'|\"([^\"]*)\"|([^#\s].*?))\s*(?:#.*)?$")


def cron_of(line):
    m = CRON.match(line)
    if not m:
        return None
    return (m.group(1) or m.group(2) or m.group(3) or "").strip() or None


# A FINDING THAT IS TRUE, FILED, AND NOT GOING TO CHANGE TODAY.
#
# On 2026-09-18 this job learned to look at the private half of the fleet and
# found eleven repositories its token cannot read. That is a real gap and it
# is reported. It is also a decision only the account's owner can make, and it
# turned this job red twice a day for as long as it went unmade.
#
# A job that is red every day cannot also mean "a watcher died last night",
# and that second meaning is the only reason this file exists. So a finding
# of this kind is printed, carried into the report and the JSON, and left out
# of the exit code. Nothing earns that on its own: it is standing only while
# it matches a baseline someone wrote down by hand, and the moment it grows
# past that baseline it is new again, and new is what a red run is for.
STANDING_PREFIX = "(standing) "


def is_standing(finding):
    return finding.startswith(STANDING_PREFIX)


def plain_finding(finding):
    return finding[len(STANDING_PREFIX):] if is_standing(finding) else finding


def known_gaps():
    """Repositories this token is known not to read, accepted on purpose.

    This is the second half of the finding's own sentence: "or accept that
    they are unwatched." Accepting it is an edit to a file that shows up in a
    diff and in review, never a default and never something this script
    decides for itself. A repository that becomes unreadable and is not named
    here has not been accepted by anyone.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known-gaps.txt")
    try:
        lines = io.open(path, encoding="utf-8").read().splitlines()
    except OSError:
        # Absent means nothing has been accepted, which is the safe reading:
        # every gap then counts as new and turns the run red.
        return set()
    # An entry may carry its owner after a " #": `owner/repo/workflow.yml  # who, why`.
    return {ln.split(" #")[0].strip() for ln in lines if ln.strip() and not ln.startswith("#")}


def report(findings):
    """Print every finding and answer how many of them should turn this red."""
    blocking = [f for f in findings if not is_standing(f)]
    for f in findings:
        if is_standing(f):
            print("::notice::%s" % plain_finding(f))
        else:
            print("::error::%s" % f)
    standing = len(findings) - len(blocking)
    if standing:
        print("%d finding(s) above are standing: reported, already filed, and waiting on a "
              "decision this job cannot make. They are not what a red run here means — see "
              "scripts/known-gaps.txt." % standing)
    return len(blocking)


# A SERVER ERROR IS ASKED AGAIN BEFORE IT ENDS THE SWEEP. On 2026-10-07 two
# sweeps in a row ended on one request, a check-runs read for one commit that
# GitHub answered with HTTP 500 and answered correctly minutes later. Ninety-
# four repositories went unreported for one transient answer. A 5xx, or a
# connection that did not complete, is asked twice more after a pause; a 4xx
# is an answer and is not. So is an answer cut off on the way: on 2026-10-21
# a list of thirty days of runs came back as "unexpected end of JSON input",
# matched none of the words here, and the fleet-wide schedule check produced
# nothing at all.
RETRY_PAUSES = (3, 10)

# AN EMPTY QUOTA IS NOT A BROKEN FLEET. Every token of the account shares one
# hourly API quota, and on 2026-11-03 three pushes that each started a catalog
# run emptied it at 15:09 UTC, inside both heartbeats. Each said only "did not
# produce a result at all", which read like a broken watcher and sent the
# question to a person. A rate limit is waited out for up to fifteen minutes;
# if the quota is still empty, the check says that it watched nothing because
# of the quota, in words that name no repository.
RATE_LIMITED = re.compile(r"API rate limit exceeded|secondary rate limit|HTTP 429", re.I)
RATE_PAUSES = (300, 300, 300)
QUOTA_EMPTY = ("the account's GitHub API quota, which all its tokens share, stayed empty for fifteen minutes, "
               "so this check watched nothing and says nothing about the fleet; the next run reads again")
JSON_OUT = None

# The twenty latest runs of each workflow, as unfiltered_schedule() already
# fetched them, keyed (repository, workflow id). None means "not collecting":
# the suites that call last_fired() directly keep their old behaviour, and only
# a sweep (main) turns it into a dict. scheduled_outcomes() reads from it, so
# asking what became of the scheduled runs costs no request for a workflow whose
# runs were read anyway.
RUN_CACHE = None


class QuotaEmpty(SystemExit):
    """The quota is gone, and the result file already says so.

    Its own class because two helpers below spare the sweep one list that
    could not be read, and they catch SystemExit to do it. On 2026-11-10 the
    fleet sweep (run 42845483621) reached this exit inside one of them: the
    file said the check had watched nothing, the exit was taken for one unread
    list, and the sweep went on until its own forty-minute bound cut it off,
    twenty minutes into the next hour's quota. This exit ends the check,
    wherever it is raised.
    """


def quota_empty():
    if JSON_OUT:
        open(JSON_OUT, "w", encoding="utf-8").write(json.dumps({"findings": [], "unreadable": QUOTA_EMPTY}))
    raise QuotaEmpty("cannot read: " + QUOTA_EMPTY)


def gh(path):
    return _gh(path)


def _gh(path, env=None):
    """gh() in another environment, for the two questions only his own token
    can answer (gh_user below). The environment is handed to gh as it is and
    never rendered."""
    pauses, waits = list(RETRY_PAUSES), list(RATE_PAUSES)
    kw = {} if env is None else {"env": env}
    while True:
        try:
            out = subprocess.check_output(["gh", "api", path], stderr=subprocess.PIPE, **kw)
        except subprocess.CalledProcessError as e:
            lines = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            said = lines[0] if lines else "gh api failed"
            if RATE_LIMITED.search(" ".join(lines)):
                if not waits:
                    quota_empty()
                time.sleep(waits.pop(0))
                continue
            transient = re.search(r"HTTP 5\d\d|connection (reset|refused)|timeout|EOF|unexpected end of JSON",
                                  " ".join(lines), re.I)
        else:
            try:
                return json.loads(out)
            except ValueError as e:
                said, transient = "an answer that is not whole JSON (%s)" % e, True
        if not pauses or not transient:
            sys.exit("cannot read %s: %s" % (path, said))
        time.sleep(pauses.pop(0))


def gh_run(path):
    """One gh api call with a rate limit waited out, for the helpers below that
    read the error themselves. A rate-limited answer is a 403, and gh_or_none
    would otherwise file it as a repository this token may not read."""
    waits = list(RATE_PAUSES)
    while True:
        p = subprocess.run(["gh", "api", path], capture_output=True)
        if p.returncode == 0 or not RATE_LIMITED.search((p.stderr or b"").decode("utf-8", "replace")):
            return p
        if not waits:
            quota_empty()
        time.sleep(waits.pop(0))


def gh_exists(path):
    """Whether something is there, with 404 as an answer rather than a failure.

    gh() above exits on any error, which is right for a listing that must not
    come back empty and wrong for a question whose answer can legitimately be
    "no". Only a 404 counts as absent here. Anything else, an expired token
    above all, would otherwise report every repository in the fleet as missing
    every file, and ninety-four findings that are all the same bug is worse
    than one finding that says the credential died.
    """
    p = gh_run(path)
    if p.returncode == 0:
        return True
    err = (p.stderr or b"").decode("utf-8", "replace")
    if "404" in err or "Not Found" in err:
        return False
    first = err.strip().splitlines()
    sys.exit("cannot read %s: %s" % (path, first[0] if first else "gh api failed"))


def gh_or_none(path):
    """gh(), with a repository this credential may not read as an answer.

    gh() exits on any error, and the private half of the account holds
    repositories the fleet token is not allowed to see: the first loop to ask
    one of them for its workflows would end the whole run. 403 and 404 come
    back as None; anything else, an expired token above all, still exits.
    """
    p = gh_run(path)
    if p.returncode == 0:
        return json.loads(p.stdout)
    err = (p.stderr or b"").decode("utf-8", "replace")
    if any(k in err for k in ("404", "Not Found", "403", "Resource not accessible")):
        return None
    first = err.strip().splitlines()
    sys.exit("cannot read %s: %s" % (path, first[0] if first else "gh api failed"))


# The supply-chain files every repository here carries: Dependabot to move the
# pinned action SHAs, Scorecard to score what that buys, and the automerge that
# waits for the repository's own verification before taking an update.
STANDARD_WORKFLOWS = ("scorecard.yml", "dependabot-automerge.yml")

# Filled from the repository listing, so unverified_heads asks about the branch
# a repository actually uses rather than assuming main.
DEFAULT_BRANCH = {}


# THE TWO THINGS A SECURITY REVIEWER OPENS FIRST. SECURITY.md says where a
# report goes; the branch rules say whether main can be rewritten. On
# 2026-09-24 OpenSSF Scorecard, read across all 97 public repositories, had
# nine without a policy and 91 without any rule on main, and nothing here had
# ever asked. Both are cheap, both are scored by a third party, and a new
# repository would have shipped without either again.
STANDARD_FILES = ("SECURITY.md",)
BRANCH_RULES = ("non_fast_forward", "deletion")
# A repository that publishes releases signs them: the archive, the keyless
# signature and the SLSA provenance come from this workflow, rolled out on
# 2026-09-24. A repository with no release yet is not asked for it.
RELEASE_WORKFLOW = "release-assets.yml"


URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.S)


def policy_links(text):
    """Every URL a SECURITY.md names, without trailing punctuation. A URL
    inside code is an argument, not a place a reporter is sent: the cosign
    identity regexp and OIDC issuer in aws-kubectl-docker's policy tripped
    the first sweep of this rule (2026-09-25)."""
    prose = CODE_RE.sub(" ", text or "")
    return sorted({u.rstrip(".,;:") for u in URL_RE.findall(prose)})


_LINK_CACHE = {}


def dead_links(urls, fetch=None, sleep=time.sleep, cache=None):
    """The URLs that do not answer. A policy that sends a reporter to a 404
    has no channel: every SECURITY.md in the fleet did, from April to
    2026-09-25, and nothing opened the link.

    ONCE PER SWEEP, AND ASKED TWICE. Ninety-seven policies name the same
    page, and the first version asked it ninety-seven times a sweep; on
    2026-09-26 one of those answers did not come and one repository was
    reported as sending reporters to a page that answered 200 before and
    after. A URL is asked once per run, and a failure is asked again after a
    pause before it is called dead."""
    fetch = fetch or _http_status
    cache = _LINK_CACHE if cache is None else cache
    dead = []
    for u in urls:
        if u not in cache:
            ok = 200 <= fetch(u) < 400
            if not ok:
                sleep(5)
                ok = 200 <= fetch(u) < 400
            cache[u] = ok
        if not cache[u]:
            dead.append(u)
    return dead


def _http_status(url):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "fleet-heartbeat"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        if e.code in (403, 405):  # a host that refuses HEAD or bots: try GET
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fleet-heartbeat"}), timeout=20) as r:
                    return r.status
            except Exception:
                return 0
        return e.code
    except Exception:
        return 0


def missing_branch_rules(rule_types):
    """Which of the two rules main lacks: no force-push, no deletion."""
    return [r for r in BRANCH_RULES if r not in rule_types]


def missing_standard_files(workflow_names, has_dependabot_config, has_security_policy=True, has_releases=False):
    """Which of the three a repository is missing, the policy file, and the
    release workflow where the repository publishes releases.

    There was no rule for this anywhere, and on 2026-09-15 one repository had
    been live for four days without any of them. The conformance check walks
    that repository by name and has nothing to say about these files; nothing
    else looks at all. The gap was not that a check failed, it was that the
    question had never been asked, which is the kind that survives any number
    of green runs.

    It lives in the heartbeat rather than in conformance because conformance
    walks templates and this applies to all ninety-four.
    """
    missing = [f for f in STANDARD_WORKFLOWS if f not in workflow_names]
    if not has_dependabot_config:
        missing.append(".github/dependabot.yml")
    if not has_security_policy:
        missing.append("SECURITY.md")
    if has_releases and RELEASE_WORKFLOW not in workflow_names:
        missing.append(RELEASE_WORKFLOW)
    return missing


def period_hours(cron):
    """How long between two firings, at the outside. Deliberately generous: a
    wrong answer here that is too small pages somebody for a job that is merely
    late, and an alarm that cries wolf is an alarm that gets muted."""
    f = cron.split()
    if len(f) != 5:
        return 24.0
    minute, hour, dom, _, dow = f
    if dow.strip() != "*":
        return 24.0 * 7
    if dom.strip() != "*":
        return 24.0 * 31
    if hour.startswith("*/"):
        return float(hour[2:])
    if hour == "*":
        return float(minute[2:]) / 60 if minute.startswith("*/") else 1.0
    return 24.0


MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "expected-workflows.txt")


def manifest_drift(root, manifest=MANIFEST):
    """The workflows this repository is supposed to carry, against the checkout.

    A commit from a broken clone deleted six of them on 2026-09-24 and the
    heartbeat, which lists what it watches from the checkout, watched fewer
    things and said nothing. The list may only change on purpose: a workflow
    named here and absent is a finding, and so is one present and unnamed,
    because a list that is allowed to fall behind the files is no list.
    """
    expected = {l.strip() for l in open(manifest, encoding="utf-8") if l.strip() and not l.startswith("#")}
    present = {os.path.basename(p) for p in glob.glob(os.path.join(root, ".github/workflows/*.yml"))}
    out = ["%s is named in scripts/expected-workflows.txt and is not in the checkout" % m for m in sorted(expected - present)]
    out += ["%s is in the checkout and not named in scripts/expected-workflows.txt" % u for u in sorted(present - expected)]
    return out


def scheduled_workflows(root):
    out = []
    for path in sorted(glob.glob(os.path.join(root, ".github/workflows/*.yml"))):
        crons = [c for c in (cron_of(l) for l in open(path, encoding="utf-8")) if c]
        if crons:
            # Several schedules on one workflow: the loosest one is what this
            # may assume, because a job firing twice a day is still a job that
            # has fired if only one of the two lands.
            out.append((os.path.basename(path), max(period_hours(c) for c in crons), crons))
    return out


# Past this, a windowed answer is confirmed against an unwindowed one before
# it is allowed to become a finding. Chosen above every daily cron here and
# below the tolerance a daily schedule is judged by, so the extra request is
# made only where it changes an answer.
CONFIRM_AFTER_HOURS = 30


def last_fired(repo, ident, settled=None):
    """When a workflow last FIRED on its schedule, whatever came of it.

    The first version asked for successful runs only, which made a job that
    runs every day and fails every day indistinguishable from one that has
    stopped running - and it reported the first as the second. GitLab's daily
    verification had failed three days running when this was written, and the
    check called it quiet. A failing run is GitHub's notification to send; this
    file answers one question, whether the schedule still fires.

    By numeric id, not by file name: GitHub also lists workflows it manages
    itself, whose "path" is not a file in the repository at all.

    `settled(age_hours)`, when given, says whether an age is inside the
    workflow's own period, so that a weekly schedule's five-day-old run is
    taken from the plain list as readily as a daily one's.
    """
    # THE PLAIN LIST FIRST, AND USUALLY ALONE. The filtered questions below
    # are the ones that go stale (see unfiltered_schedule). On 2026-10-07 the
    # event filter was stale across the fleet, nearly every workflow went on
    # to be confirmed, and with the plain list added as a third ask the sweep
    # outgrew its twenty minutes and reported nothing at all. A scheduled run
    # in the plain list younger than the confirm threshold proves the schedule
    # fires, in one request; only an answer older than that, or none, goes on
    # to the filtered questions, and the newest of everything still wins.
    plain = unfiltered_schedule(repo, ident)
    if plain:
        age = (datetime.datetime.now(datetime.timezone.utc) - plain).total_seconds() / 3600
        if age <= CONFIRM_AFTER_HOURS or (settled is not None and settled(age)):
            return plain

    # ASKED BY DATE, NOT BY POSITION, AND NOT BY SORTING WHAT COMES BACK.
    #
    # Sorting ten records fixes an order that arrived wrong. It cannot fix a
    # page that holds the wrong ten. On 2026-09-16 a request for the ten most
    # recent scheduled runs of keycloak's deployment-verification.yml came back
    # carrying a run from 13 July, and this file reported a workflow that had
    # fired ninety minutes earlier as having stopped 1564 hours ago, a figure
    # matching that July run to the minute.
    #
    # A date filter removes the question. The server decides what falls inside
    # the window, and the newest of those is the answer whatever order they
    # arrive in. Thirty days is chosen against the longest schedule here: a
    # weekly cron with the tolerance applied is late at fourteen days, so
    # thirty leaves room and stays far under one page.
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=30)).strftime("%Y-%m-%d")
    runs = gh("repos/%s/actions/workflows/%s/runs?event=schedule&per_page=100&created=%%3E%s"
              % (repo, ident, since))["workflow_runs"]
    if runs:
        newest = max(when(r) for r in runs)
        # TWO INDEPENDENT ANSWERS, AND THE NEWER ONE WINS.
        #
        # The date filter was supposed to end this and only made it rarer. On
        # 2026-09-22 this query answered for jediacademy's verification with
        # nothing newer than the 18th, while runs from the 19th, 20th, 21st and
        # 22nd sat in the same repository — the last of them finished two hours
        # before the run that asked. The report said a daily schedule had been
        # silent for ninety-eight hours, which is the one alarm here that has to
        # be believed.
        #
        # A run that EXISTS is proof the schedule fired; an absent one proves
        # nothing at all. So when the windowed answer looks old enough to
        # become a finding, ask again without the window and keep whichever is
        # newer. That can only ever remove a false alarm, never invent one.
        if (datetime.datetime.now(datetime.timezone.utc) - newest).total_seconds() > CONFIRM_AFTER_HOURS * 3600:
            again = newest_first(gh("repos/%s/actions/workflows/%s/runs?event=schedule&per_page=100"
                                    % (repo, ident))["workflow_runs"])
            if again:
                newest = max(newest, when(again[0]))
        return max(newest, plain) if plain else newest
    # Nothing inside the window at all. That is either a workflow with no
    # schedule, or one that stopped more than thirty days ago, and those are
    # different answers: the first must stay silent, the second must not. Ask
    # again without the window. Whatever comes back now is at least thirty days
    # old, so an imprecise answer here cannot invent an alarm, only confirm one.
    ever = newest_first(gh("repos/%s/actions/workflows/%s/runs?event=schedule&per_page=100"
                           % (repo, ident))["workflow_runs"])
    found = [when(ever[0])] if ever else []
    if plain:
        found.append(plain)
    return max(found) if found else None


def runs_of(repo, ident, event, branch=None, n=10):
    """A workflow's runs for one event (and branch), newest first, from two
    indexes: GitHub's filtered list and the plain list picked over here.

    The filtered list is the one that goes stale (see unfiltered_schedule): a
    latest run that is really three days old reads as the latest, and a red
    one from last week reads as the current state. Merged by run id with the
    plain list, a newer run in either is the answer.
    """
    q = "event=%s" % event + ("&branch=%s" % branch if branch else "")
    filtered = gh("repos/%s/actions/workflows/%s/runs?%s&per_page=%d" % (repo, ident, q, n))["workflow_runs"]
    try:
        plain = gh("repos/%s/actions/workflows/%s/runs?per_page=30" % (repo, ident))["workflow_runs"]
    # An empty quota is not one unread list (see QuotaEmpty).
    except QuotaEmpty:
        raise
    # gh() exits on a failed call, and SystemExit is not an Exception: a plain
    # list that could not be read must cost this answer, not the whole sweep.
    except (Exception, SystemExit):
        plain = []
    picked = [r for r in plain if r.get("event") == event
              and (branch is None or r.get("head_branch") == branch)]
    seen, out = set(), []
    for r in newest_first(filtered + picked):
        key = r.get("id") or r.get("created_at")
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def unfiltered_schedule(repo, ident):
    """The newest scheduled run among the workflow's latest twenty, asked
    WITHOUT the event filter and picked out here.

    Both questions above go through GitHub's event=schedule filter, and on
    2026-10-07 at 14:27 that filter was the stale part: it answered for
    keycloak's deployment-verification.yml with a run from the 4th while runs
    from the 5th, 6th and 7th sat in the same list, the last ninety minutes
    old, and the report said a daily schedule had been silent for 74 hours.
    The same filter, asked again an hour later, answered with a run from
    July. The unfiltered list was current both times, as the unfiltered list
    was when triage's branch filter went stale the day before. A third answer
    from a different index; like the second, it can only ever make a run
    newer, so it can remove a false alarm and never invent one.
    """
    try:
        # TWENTY, NOT A HUNDRED. A hundred runs is 1.6 MB and three and a half
        # seconds per workflow; across some 330 of them that alone was the
        # nineteen minutes the sweep spent on 2026-10-07. Twenty is 0.3 MB in
        # a second, and a daily schedule's latest run is inside it; a weekly
        # one crowded out by pushes falls through to the filtered questions.
        runs = gh("repos/%s/actions/workflows/%s/runs?per_page=20" % (repo, ident))["workflow_runs"]
    except QuotaEmpty:
        raise
    except (Exception, SystemExit):
        return None
    if RUN_CACHE is not None:
        # Kept for scheduled_outcomes(), which asks the same twenty runs what
        # became of them. Only the fields it reads, so 330 workflows stay small.
        RUN_CACHE[(repo, ident)] = [
            {k: r.get(k) for k in ("id", "event", "status", "conclusion", "created_at")} for r in runs]
    sched = [when(r) for r in runs if r.get("event") == "schedule"]
    return max(sched) if sched else None


def when(run):
    return datetime.datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))


def newest_first(runs):
    """Runs in real recency order, newest first.

    THE API'S ORDER IS NOT A CONTRACT, AND IT BROKE. It is almost always newest
    first. On 2026-09-15 at 18:03 it was not: a request for the single most
    recent scheduled run of sops-env-git's tests.yml came back with the run
    from 2026-09-12, and this file reported a workflow that had run at 09:42
    that same morning as having stopped 81 hours earlier. Ten minutes later the
    identical request answered correctly, which is the worst version of this
    bug: it cannot be reproduced on demand and it looks like a real finding.

    That matters more here than almost anywhere else in this repository. This
    file is the last thing watching the machinery, and a watcher that cries
    wolf is worse than no watcher at all, because the real alarm that comes
    afterwards is indistinguishable from the false ones before it.

    Sorting costs nothing on ten records and is correct whatever order arrives.
    """
    return sorted(runs, key=lambda r: r.get("created_at") or "", reverse=True)


def declared_period(repo, path):
    """The interval from the workflow's own cron, read from the file.

    NOT INFERRED FROM THE RUNS. Inferring it was the first version: take the
    gaps between the last few runs and call the median the interval. Every
    weekly workflow in this fleet has exactly one scheduled run in its history,
    so there were no gaps to take a median of, the fallback said "daily", and
    the check reported 91 repositories as having stopped - on a Sunday, about
    jobs that run on Tuesday. A schedule states its interval; there is no need
    to guess at it.
    """
    try:
        body = json.loads(subprocess.check_output(
            ["gh", "api", "repos/%s/contents/%s" % (repo, path)], stderr=subprocess.DEVNULL))
    except subprocess.CalledProcessError:
        return None
    text = base64.b64decode(body.get("content", "")).decode("utf-8", "replace")
    crons = [c for c in (cron_of(l) for l in text.splitlines()) if c]
    return max(period_hours(c) for c in crons) if crons else None


# The repositories fleet triage walks (scripts/fleet_kind.py decides). Anything
# else, Kubernetes repositories included, has no report of its own, so a red
# run there is reported here.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fleet_kind  # noqa: E402


# WHICH COPY IS SPEAKING, AND WHO READS IT.
#
# The fleet runs from the public heyvaldemar/fleet-ops: its run log, its step
# summary and its heartbeat issue are readable by anyone. The private copy
# (FLEET_ROLE=house) prints into its own. A finding about a private repository
# carries that repository's name, and a stuck pull request the title of the
# update, so only the house copy may produce one. Until 2026-10-27 the public
# sweep asked the private half too; nothing had leaked yet, and the first
# private Dependabot pull request left open for a day would have published both.
#
# Unset reads as public. A new copy, a rehearsal, a fork: none of them has
# been told it is the house, and the safe default is to say less.
def house():
    return os.environ.get("FLEET_ROLE") == "house"


# A CREDENTIAL WITH A QUOTA OF ITS OWN.
#
# Every token this file ran on until 2026-11-13 was his: the fleet token, the
# read-only one and his own gh on the Mac all draw on one allowance of 5000
# requests an hour, and the sweeps here spend well over a thousand of it. That
# afternoon it ran out for the seventh time, with some twenty sessions of his
# asking at once. A GitHub App installation (read-only, on every repository
# of the account) has an allowance of its own: 5000 an hour and 50 more for
# each repository past twenty. When the workflow mints one it passes it as
# GH_TOKEN and says so with FLEET_TOKEN_KIND=app.
#
# Three questions such a token cannot answer, because there is no person
# behind it: "my" repositories (/user/repos), the account itself (/user) and
# what that account watches (/user/subscriptions). The first is asked of the
# installation instead. The other two go to his token, FLEET_USER_TOKEN, and
# nothing else does. Unset, everything runs exactly as it did on the fleet
# token.
TOKEN_KIND = "FLEET_TOKEN_KIND"
USER_TOKEN = "FLEET_USER_TOKEN"


def on_app_token():
    return os.environ.get(TOKEN_KIND) == "app"


def user_env():
    """The environment for a question only his token can answer, or None when
    this runs on the app token and his was not given. Never logged: the value
    is moved from one variable to another and never rendered."""
    env = dict(os.environ)
    if not on_app_token():
        return env
    token = env.get(USER_TOKEN)
    if not token:
        return None
    env["GH_TOKEN"] = token
    env.pop("GITHUB_TOKEN", None)
    return env


def gh_user(path):
    """gh() for /user and /user/subscriptions. On the fleet token it IS gh();
    on the app token it asks with his, or answers None when there is none."""
    if not on_app_token():
        return gh(path)
    env = user_env()
    if env is None:
        return None
    return _gh(path, env)


def list_owned(include_private, private_only=False, owner="heyvaldemar"):
    """Repositories this token owns, newest naming first.

    /user/repos, not /users/OWNER/repos: the second is PUBLIC ONLY, whatever
    the token can see, which is how the private half of this estate stayed
    invisible to every check in this file. fleet-triage.sh learned the same
    thing about the same endpoint and its comment says so.

    On the app token there is no "me" to ask about. The installation is asked
    instead: it lists every repository it was installed on, the private ones
    included, and the account is checked by name, so a repository of anyone
    else's never enters a sweep. The order is the one /user/repos gives.
    """
    out, page, app = [], 1, on_app_token()
    while True:
        if app:
            batch = gh("installation/repositories?per_page=100&page=%d" % page)["repositories"]
        else:
            batch = gh("user/repos?affiliation=owner&per_page=100&page=%d&sort=full_name" % page)
        for r in batch:
            if app and (r.get("owner") or {}).get("login") != owner:
                continue
            if r["archived"] or r["fork"]:
                continue
            if r["private"] and not include_private:
                continue
            if private_only and not r["private"]:
                continue
            out.append(r["full_name"])
            DEFAULT_BRANCH[r["full_name"]] = r.get("default_branch") or "main"
        if len(batch) < 100:
            break
        page += 1
    return sorted(out, key=str.lower) if app else out


# A SECOND CREDENTIAL, BECAUSE THIS CHECK ONLY NEEDS TO READ.
#
# Widening the fine-grained token this fleet already runs on would hand every
# job that writes — and they do write: branches, releases, issues — the same
# reach into the home-lab config and the live website. This one question,
# "is a Dependabot pull request sitting unmerged", needs Pull requests: read
# and nothing else. So it may be answered by a separate read-only token, and
# falls back to the ambient one when there is none, which is what happens
# today and must keep working unchanged.
READ_TOKEN = "FLEET_READ_TOKEN"

# Told apart from every other error, because the fix is one checkbox and the
# symptom is a whole fleet reporting itself clean.
NO_PR_PERMISSION = "the credential cannot list pull requests on this repository"

# Not a fault: Issues are off, and a pull request is an issue, so there are no
# pull requests here to watch. It still has to be told apart from the silence
# of a repository with none, because Dependabot does not know that either.
NO_PR_FEATURE = "this repository has pull requests turned off with its issues"


def pr_env(base):
    """The environment to ask about pull requests in. Never logged: the value
    is moved from one variable to another and never rendered."""
    env = dict(base)
    token = env.get(READ_TOKEN)
    if token:
        env["GH_TOKEN"] = token
        env.pop("GITHUB_TOKEN", None)          # gh prefers GH_TOKEN, but leave nothing to guess at
    return env


def open_prs(full):
    """(pull requests, error). A repository with issues disabled answers 404
    here, and that is "there are none to list", not a failure. Anything else is
    an error the caller reports: a repository this could not read is a
    repository nothing is watching, and the two must not look the same.

    Its own function so the suite can replace it. A check nobody can show a
    violation to is the thing this file exists to refuse."""
    attempts = [pr_env(os.environ)] if os.environ.get(READ_TOKEN) else []
    if on_app_token():
        # The app token already reads every pull request list, on its own
        # quota; the read token draws on his, so it is the second try here.
        attempts.insert(0, dict(os.environ))
    else:
        attempts.append(dict(os.environ))      # whatever the job already runs on
    err, missing = "gh api failed", False
    for env in attempts:
        try:
            return json.loads(subprocess.check_output(
                ["gh", "api", "repos/%s/pulls?state=open&per_page=50" % full],
                stderr=subprocess.PIPE, env=env)), None
        except subprocess.CalledProcessError as e:
            text = (e.stderr or b"").decode("utf-8", "replace").strip()
            if "404" in text or "Not Found" in text:
                # NOT "there are none". GitHub answers 404 rather than 403 when
                # a credential may not know the repository exists at all, so
                # this is either a repository with pull requests turned off or
                # one this token cannot see — and reading the second as the
                # first is how 105 repositories came back with 0 pull requests
                # and a clean report on 2026-09-20. Try the next credential,
                # and if none of them gets further, ask something that can tell
                # the two apart.
                missing = True
                continue
            err = text.splitlines()[0] if text else "gh api failed"
    if missing:
        for env in attempts:
            try:
                meta = json.loads(subprocess.check_output(
                    ["gh", "api", "repos/%s" % full], stderr=subprocess.PIPE, env=env))
            except subprocess.CalledProcessError:
                continue
            # THE REPOSITORY READS AND ITS PULL REQUEST LIST DOES NOT, which is
            # two different facts wearing the same status code.
            #
            # A pull request IS an issue on GitHub, so turning Issues off takes
            # the pull request endpoint with it and that repository answers 404
            # to anyone, including a credential that can read everything else
            # about it. The other cause is a credential without the Pull
            # requests permission, which GitHub also reports as 404 rather than
            # 403 on this route.
            #
            # Measured across all 105 repositories on this account: issues on,
            # the endpoint answered 103 times out of 103; issues off, it
            # refused 2 out of 2. No exceptions either way.
            if meta.get("has_issues") is False:
                return [], NO_PR_FEATURE
            return [], NO_PR_PERMISSION
        return [], "404 on %s with every credential — this token cannot see the repository" % full
    return [], err


def unverified_heads(owner, repos, now, hours=3):
    """Repositories whose main has sat with no check on it at all.

    A merge pushed with GITHUB_TOKEN triggers no workflow, so a Dependabot
    automerge used to leave main at a commit nothing had verified and the
    repository page showing its latest commit with no tick. On 2026-09-17 that
    was fourteen repositories, up from four two days earlier. The automerge now
    dispatches the verification after merging, and this is what notices if that
    dispatch ever stops working, because its failure mode is silence: the merge
    still lands, the page still updates, and nothing says a word.

    Three hours of grace, because a dispatched run has to be queued and
    started, and a head that is minutes old with no check yet is not a finding.
    """
    out = []
    for full in repos:
        head = gh("repos/%s/commits/%s" % (full, DEFAULT_BRANCH.get(full, "main")))
        landed = datetime.datetime.fromisoformat(
            head["commit"]["committer"]["date"].replace("Z", "+00:00"))
        age = (now - landed).total_seconds() / 3600
        if age < hours:
            continue
        checks = gh("repos/%s/commits/%s/check-runs?per_page=1" % (full, head["sha"]))
        if checks.get("total_count", 0) == 0:
            out.append("%s: main has sat at %s for %.0f hours with no check on it — nothing has verified what is there"
                       % (full, head["sha"][:8], age))
    return out


def waiting_on_us(owner, now, only, hours=48):
    """Issues and pull requests a person outside the fleet opened, still
    waiting for its maintainer to say something, in the repositories `only`
    names.

    Everything else here watches the machinery, and the machinery never
    watched the people it serves. On 2026-09-23 a Keycloak user asked for a
    way to tune Traefik's timeouts (keycloak #45). The request was reasonable,
    the fix was a day's work, and three days later it had no reply, because no
    job read the issue trackers of 97 repositories and the notification email
    went where every other notification goes. A question from outside is the
    one signal no test can produce, and silence is what a reader of the
    tracker sees.

    Waiting means: opened by someone who is not the owner and not a bot, open
    longer than `hours`, and either never answered or answered last by them.

    `only` is not an optimisation. The search answers for every repository the
    token can see, private ones included, and each finding carries the
    repository in its link; which repositories a copy may name is decided by
    its caller (see house()), and anything outside that list is dropped here.
    """
    # One query per kind: since late September 2026 the search API answers
    # 422 to a query that names neither is:issue nor is:pull-request, and the
    # first version of this rule took the whole fleet check down with it.
    items = []
    for kind in ("is:issue", "is:pull-request"):
        q = urllib.parse.quote("user:%s is:open %s -author:%s" % (owner, kind, owner))
        items += (gh("search/issues?q=%s&per_page=100&sort=created&order=asc" % q) or {}).get("items", [])
    out = []
    for it in items:
        who = (it.get("user") or {})
        if who.get("type") == "Bot" or who.get("login", "").endswith("[bot]"):
            continue
        full = it["repository_url"].split("/repos/", 1)[1]
        if full not in only:
            continue
        opened = datetime.datetime.fromisoformat(it["created_at"].replace("Z", "+00:00"))
        age = (now - opened).total_seconds() / 3600
        if age < hours:
            continue
        kind = "pull request" if "pull_request" in it else "issue"
        if it.get("comments", 0):
            thread = gh("repos/%s/issues/%d/comments?per_page=100" % (full, it["number"]))
            last = (thread[-1].get("user") or {}).get("login") if thread else None
            if last == owner:
                continue                       # answered; the next word is theirs
            said = "last word is %s's" % last
        else:
            said = "no reply at all"
        out.append("%s#%d: %s opened this %s %.0f hours ago and it has %s: %s"
                   % (full, it["number"], who.get("login", "someone"), kind, age, said, it["html_url"]))
    return out


def dependabot_branches(full):
    """Branch names Dependabot pushed and could not turn into a pull request.

    Its own function so the suite can replace it: the case it exists for cannot
    be produced on demand against a live repository."""
    try:
        refs = json.loads(subprocess.check_output(
            ["gh", "api", "repos/%s/branches?per_page=100" % full], stderr=subprocess.PIPE))
    except subprocess.CalledProcessError:
        return []
    return [b["name"] for b in refs if b.get("name", "").startswith("dependabot/")]


def stuck_dependabot(owner, repos, now, hours=24, stats=None):
    """Pull requests opened by Dependabot that nobody merged.

    Not a style point: three repositories here have no automerge workflow at
    all, so their pull requests wait for a human who was being told by an email
    that no longer arrives. A pull request open for a day has either failed its
    checks or has nothing watching it, and both are worth a line.
    """
    out = []
    unreadable, readable, why = [], [], ""
    denied = []
    seen = 0
    for full in repos:
        prs, err = open_prs(full)
        if not err:
            readable.append(full.split("/")[-1])
        if err == NO_PR_FEATURE:
            # DEPENDABOT DOES NOT KNOW EITHER. It clones, finds an update,
            # pushes a branch, and then fails to open the pull request that
            # would deliver it — quietly, on a schedule, for as long as nobody
            # looks. Two repositories here carried a branch from 2026-09-06
            # holding action digest bumps that had nowhere to go.
            for b in dependabot_branches(full):
                out.append("%s: Dependabot pushed %s and cannot open a pull request for it — "
                           "this repository has issues turned off, and a pull request is an issue. "
                           "Merge the branch, turn issues on, or stop Dependabot here."
                           % (full, b))
            continue
        if err == NO_PR_PERMISSION:
            denied.append(full.split("/")[-1])
            continue
        if err:
            # ONE FINDING, NOT ONE PER REPOSITORY. A token that cannot reach a
            # repository cannot reach eleven of them either, and eleven lines
            # saying so is eleven copies of a single fact — the shape this file
            # already refuses in missing_standard_files. The repositories are
            # named because the fix is scoped to them.
            unreadable.append(full.split("/")[-1])
            why = why or err
            continue
        for pr in prs or []:
            seen += 1
            if not pr["user"]["login"].startswith("dependabot"):
                continue
            age = (now - datetime.datetime.fromisoformat(pr["created_at"].replace("Z", "+00:00"))).total_seconds() / 3600
            if age >= hours:
                out.append("%s#%d has been open %.0f hours: %s" % (full, pr["number"], age, pr["title"][:70]))
    # A LIST THAT ACCEPTS WHAT NO LONGER NEEDS ACCEPTING IS A LIST THAT
    # ACCEPTS ANYTHING. Every name in known-gaps.txt buys silence for one
    # repository. The day access is widened, or a repository is renamed or
    # retired, that name goes on buying silence for nothing — and if the same
    # repository ever falls out of reach again it would be waved through as
    # standing instead of turning this red. So the list is checked against
    # what actually happened this run, and a name that no longer earns its
    # place is a finding like any other.
    # Only names this run actually READ. A name missing from the listing
    # altogether is not evidence of anything: the repository may be gone, or
    # this token may simply not see it, and telling him to delete the line for
    # a repository that still exists and is still unwatched is the one wrong
    # answer available here.
    # HOW MUCH OF THE FLEET THIS ACTUALLY LOOKED AT.
    #
    # A run that examined nothing and a run that found nothing print the same
    # empty result, and the second is the one this whole check exists to
    # produce. On 2026-09-20 a Dependabot pull request 45 hours old on
    # gaseous-server sat through a run that reported the fleet clean, and
    # nothing in the output could say whether it had been looked at.
    if denied:
        # Named, not just counted: the fix is per repository on the token, so a
        # number alone leaves him comparing two lists by hand. Capped, because
        # a hundred names is a wall and the count already carries the scale.
        shown = sorted(denied)
        names = ", ".join(shown[:20]) + ("" if len(shown) <= 20 else ", and %d more" % (len(shown) - 20))
        out.append("the credential can reach %d repository(ies) but not their pull request lists (%s). "
                   "Pull requests cannot be turned off on GitHub, so an accessible repository always "
                   "answers this endpoint — a 404 is the Pull requests permission missing. Grant "
                   "Pull requests: Read-only on the token behind FLEET_READ_PAT."
                   % (len(denied), names))
    if stats is not None:
        stats["given"] = len(repos)
        stats["read"] = len(readable)
        stats["prs"] = seen
        stats["denied"] = len(denied)
    if not repos:
        # The one blindness nothing else here would say out loud. A repository
        # that cannot be read is already reported by name above; a listing that
        # handed over nothing at all leaves this check with nothing to report
        # and no way to tell that apart from a quiet fleet.
        out.append("the stuck-pull-request check was handed no repositories at all — that is the "
                   "listing being broken, not the fleet being quiet")

    settled = sorted(known_gaps() & set(readable))
    if settled:
        out.append("this token can read %d repository(ies) that scripts/known-gaps.txt still "
                   "accepts as unwatched: %s. Delete those lines — while they stay, a repository "
                   "that falls out of reach again is waved through instead of reported."
                   % (len(settled), ", ".join(settled)))
    if unreadable:
        said = ("nothing is watching pull requests on %d repositories this token cannot read (%s) — %s. "
                "Widen the fine-grained PAT's repository access to include them, or accept that they are "
                "unwatched by naming them in scripts/known-gaps.txt."
                % (len(unreadable), ", ".join(sorted(unreadable)), why))
        fresh = sorted(set(unreadable) - known_gaps())
        if fresh:
            # NOT ON THE LIST, SO NOBODY HAS ACCEPTED IT. A repository that
            # drops out of reach after the baseline was written is the case
            # this check was built for, and it is worth a red run on its own.
            out.append("%s Nobody has accepted %s: %s"
                       % (said, "these" if len(fresh) > 1 else "this", ", ".join(fresh)))
        else:
            out.append(STANDING_PREFIX + said)
    return out


def schedule_late(full, wf, now, tolerance):
    """(finding or None, 1 if a schedule was judged else 0) for one workflow."""
    # The period costs a request, so it is read once, and only for a run
    # older than a day: the same reads this function always made.
    memo = {}
    def period_of():
        if "p" not in memo:
            memo["p"] = declared_period(full, wf["path"])
        return memo["p"]
    def settled(age):
        p = period_of()
        return p is not None and age <= p * tolerance + 2
    fired = last_fired(full, wf["id"], settled)
    if fired is None:
        return None, 0                        # no schedule, or one that has never fired
    age = (now - fired).total_seconds() / 3600
    if age <= 24:
        return None, 1                        # inside a day: no schedule here is that fast
    period = period_of()
    if period is None:
        return None, 0                        # scheduled runs but no cron now: descheduled on purpose
    if age > period * tolerance + 2:
        # A SCHEDULE CHANGED SINCE IT LAST FIRED HAS NOT MISSED ANYTHING YET.
        # On 2026-09-23 three templates went from a weekly cron to a daily one
        # at 15:41; their last run was the weekly one two days before, and this
        # would have reported them 62 hours late the next morning, before the
        # new daily time had even come round. The clock starts at whichever is
        # later: the last run, or the last change to the workflow file.
        changed = last_changed(full, wf["path"])
        if changed and changed > fired:
            age = (now - changed).total_seconds() / 3600
        if age > period * tolerance + 2:
            return ("%s: %s last fired %.0f hours ago; its cron is every %.0f hours"
                    % (full, wf["path"].split("/")[-1], age, period)), 1
    return None, 1


def last_changed(full, path):
    """When the workflow file last changed on the default branch, or None."""
    commits = gh_or_none("repos/%s/commits?path=%s&per_page=1" % (full, path))
    if not commits:
        return None
    return datetime.datetime.fromisoformat(commits[0]["commit"]["committer"]["date"].replace("Z", "+00:00"))


# A SCHEDULED RUN THAT FAILED, OR THAT NEVER ENDED, IN ANY REPOSITORY.
#
# The sweeps above answer "did the schedule FIRE". That is the right question
# for a template, whose red freshness job is the designed alarm triage consumes,
# and it says nothing about a run that fired and failed in the flagship, the
# website, Oxy or any other repository triage does not walk, nor about one that
# fired and is still "in progress" a day later. Until 2026-12-20 the public
# sweep looked at the newest run of a non-triaged workflow whatever its event,
# and the private half looked at no outcome at all: a daily job in the live
# website's repository could fail every morning and the heartbeat, which asks
# only whether it fired, stayed green. With the Actions mail off, that reached
# nobody.
#
# GitHub ends a hosted job after six hours, so a run that has been going, or
# waiting for a runner, for twelve is not slow, it is stuck.
STUCK_HOURS = 12
STUCK_STATES = ("in_progress", "queued", "waiting", "pending", "requested")
BROKEN = ("failure", "timed_out", "startup_failure")


def hours_since(run, now):
    return (now - when(run)).total_seconds() / 3600


def left_behind(run, scheduled):
    """Whether `run` still reads "queued" although a newer one of `scheduled`,
    the same workflow's scheduled runs, has finished green.

    GitHub can leave a run listed as queued for good and refuse to cancel it
    ("Cannot cancel a workflow run that is completed"). One from 2026-12-07 was
    reported as stuck for 524 hours while the schedule had since run green, and
    there was nothing for a person to do about it. Queued only: a run that is
    in progress may still be holding a runner.
    """
    return run.get("status") == "queued" and any(
        r.get("conclusion") == "success" and when(r) > when(run) for r in scheduled)


def judge_scheduled(runs, now, period_of, tolerance, failures=True, stuck_hours=STUCK_HOURS):
    """What the SCHEDULED runs among `runs` say, as (kind, run, hours) tuples.

    Pure: no request, so the suite can hand it any list. Sorted by created_at
    here, because the order GitHub returns them in is not a contract (see
    newest_first).

    "hung": the newest scheduled run still not finished after `stuck_hours`,
    passing over one that is left_behind().
    "failing": the newest scheduled run ended broken and nothing green is
    inside the workflow's own interval (hours is None when no green one was
    read at all). A flake with a recent green is not a finding, exactly as in
    failing_here; a cancelled or skipped run is neither. `period_of` is called
    only when it is needed, because the period costs a request.
    """
    sched = newest_first([r for r in runs if r.get("event") == "schedule"])
    out = []
    for r in sched:
        if r.get("status") in STUCK_STATES and hours_since(r, now) > stuck_hours and not left_behind(r, sched):
            out.append(("hung", r, hours_since(r, now)))
            break
    if failures and sched and sched[0].get("conclusion") in BROKEN:
        period = period_of()
        if period is not None:                 # None: descheduled on purpose
            green = next((r for r in sched if r.get("conclusion") == "success"), None)
            age = hours_since(green, now) if green else None
            if age is None or age > period * tolerance + 2:
                out.append(("failing", sched[0], age))
    return out


def confirm_stuck(full, run):
    """Whether this run is still unfinished, asked of the run itself. A list can
    lag; a false alarm costs more than a morning's delay."""
    fresh = gh_or_none("repos/%s/actions/runs/%s" % (full, run.get("id")))
    return bool(fresh) and fresh.get("status") in STUCK_STATES


def hung_text(full, name, run, hours):
    return ("%s: %s has had a scheduled run %s for %.0f hours (run %s); a hosted job ends after six, "
            "so this one is stuck, not slow" % (full, name, run["status"].replace("_", " "), hours, run["id"]))


def scheduled_outcomes(full, wf, now, tolerance, failures=True):
    """(findings, state) for one workflow: what its latest scheduled runs ended in.

    state is "read" (judged), "none" (its twenty latest runs hold no scheduled
    one, so nothing here can say) or "unread" (the runs were never fetched).
    Nothing is ever guessed from a state other than "read".

    A candidate is asked about again before it becomes a finding: a failure by
    the merged list runs_of() builds (two indexes, ten scheduled runs), a hang
    by the run itself. Either answer that disagrees drops it.
    """
    runs = (RUN_CACHE or {}).get((full, wf["id"]))
    if runs is None:
        return [], "unread"
    if not any(r.get("event") == "schedule" for r in runs):
        return [], "none"
    name = wf["path"].split("/")[-1]
    memo = {}
    def period_of():
        if "p" not in memo:
            memo["p"] = declared_period(full, wf["path"])
        return memo["p"]
    out = []
    for kind, run, h in judge_scheduled(runs, now, period_of, tolerance, failures):
        try:
            if kind == "hung":
                if not confirm_stuck(full, run):
                    continue
                text = hung_text(full, name, run, h)
            else:
                seen = {r.get("id"): r for r in runs}
                for r in runs_of(full, wf["id"], "schedule"):
                    seen.setdefault(r.get("id"), r)
                again = [x for x in judge_scheduled(list(seen.values()), now, period_of, tolerance, True)
                         if x[0] == "failing"]
                if not again:
                    continue
                _k, run, h = again[0]
                if h is None:
                    text = ("%s: %s has no successful scheduled run among the ones read, and its latest "
                            "ended in %s (run %s)" % (full, name, run["conclusion"], run["id"]))
                else:
                    text = ("%s: %s last succeeded %.0f hours ago and its latest scheduled run ended in %s "
                            "(run %s); its schedule is every %.0f hours"
                            % (full, name, h, run["conclusion"], run["id"], period_of()))
        except QuotaEmpty:
            raise
        except (Exception, SystemExit):
            continue                           # could not ask again: say nothing, never guess
        # A gap accepted by name, `repository:workflow.yml` in known-gaps.txt
        # (no owner, as the repository names there have none).
        out.append(STANDING_PREFIX + text if "%s:%s" % (full.split("/")[-1], name) in known_gaps() else text)
    return out, "read"


def outcome_line(stats):
    """The coverage, said every run: N of M, and what the rest were."""
    return ("scheduled-run outcomes: %d of %d live schedules read (%d had no scheduled run among their "
            "latest 20 runs and were judged on lateness only; %d could not be read)"
            % (stats.get("read", 0), stats.get("of", 0), stats.get("none", 0), stats.get("unread", 0)))


def tally(stats, state):
    stats["of"] = stats.get("of", 0) + 1
    stats[state] = stats.get(state, 0) + 1


def fleet(owner, tolerance, now):
    """Every public repository: what GitHub has disabled, and what has stopped
    firing. The claim this fleet makes in one line - every template boots in CI
    daily - is only true while these schedules are alive, and a schedule that
    GitHub switches off after sixty days of quiet leaves the badge showing the
    last run it managed."""
    repos = list_owned(include_private=False)

    findings, checked, disabled = [], 0, 0
    outcomes = {}
    for full in repos:
        workflows = gh("repos/%s/actions/workflows?per_page=100" % full)["workflows"]
        gone = missing_standard_files(
            {w["path"].split("/")[-1] for w in workflows
             if w["path"].startswith(".github/workflows/")},
            gh_exists("repos/%s/contents/.github/dependabot.yml" % full),
            gh_exists("repos/%s/contents/SECURITY.md" % full),
            gh_exists("repos/%s/releases/latest" % full))
        if gone:
            findings.append("%s: carries none of %s" % (full, ", ".join(gone))
                            if len(gone) >= 3 else
                            "%s: is missing %s" % (full, ", ".join(gone)))
        policy = gh_or_none("repos/%s/contents/SECURITY.md" % full)
        if policy and policy.get("content"):
            text = base64.b64decode(policy["content"]).decode("utf-8", "replace")
            for u in dead_links(policy_links(text)):
                findings.append("%s: SECURITY.md sends a reporter to %s, which does not answer" % (full, u))
        rules = gh_or_none("repos/%s/rules/branches/%s" % (full, DEFAULT_BRANCH.get(full, "main"))) or []
        lack = missing_branch_rules({r.get("type") for r in rules})
        if lack:
            findings.append("%s: %s has no rule against %s" % (
                full, DEFAULT_BRANCH.get(full, "main"),
                " or ".join({"non_fast_forward": "force-push", "deletion": "deletion"}[r] for r in lack)))
        for wf in workflows:
            if not wf["path"].startswith(".github/workflows/"):
                continue                      # GitHub's own, not this repository's
            name = wf["path"].split("/")[-1]
            if wf["state"] != "active":
                # The sixty-day case lands here. It is not a failed run, it is
                # not a red badge, and nothing else in this fleet looks for it.
                disabled += 1
                findings.append("%s: %s is %s" % (full, name, wf["state"]))
                continue
            # A RED RUN WHERE NOTHING ELSE LOOKS. Inside triage's list this is
            # the designed alarm and it has a report of its own; outside it,
            # with the Actions mail switched off, a failure reaches nobody.
            untriaged = not fleet_kind.triaged(full.split("/")[-1])
            named = False
            if untriaged:
                runs = newest_first(gh("repos/%s/actions/workflows/%s/runs?per_page=5"
                                       % (full, wf["id"]))["workflow_runs"])
                if runs and runs[0].get("conclusion") == "failure":
                    if not any(r.get("conclusion") == "success" for r in runs[1:3]):
                        named = True
                        findings.append("%s: %s has failed its last runs, and this repository has no triage report of its own" % (full, name))

            late, seen = schedule_late(full, wf, now, tolerance)
            checked += seen
            if late:
                findings.append(late)
            if seen:
                # What the scheduled runs ENDED in, which the line above never
                # asked: it reads the newest run of any event, so a green push
                # run hides a red scheduled one. A red run inside triage's list
                # is its designed alarm and stays out, and a workflow named
                # above is not named twice. A run that never ended is nobody's
                # alarm, triaged or not.
                more, state = scheduled_outcomes(full, wf, now, tolerance, failures=untriaged and not named)
                findings += more
                tally(outcomes, state)
    # The private half is private_half()'s, in the house copy (see house()).
    pr_stats = {"outcomes": outcomes}
    findings += stuck_dependabot(owner, repos, now, stats=pr_stats)
    findings += waiting_on_us(owner, now, only=set(repos))
    findings += unverified_heads(owner, repos, now)
    return findings, len(repos), checked, disabled, pr_stats


def private_half(owner, tolerance, now):
    """The private repositories, asked the questions that apply to them, and
    only ever in the house copy.

    Whether a pull request is stuck applies to every repository a person owns.
    On 2026-09-18 two Dependabot pull requests had been sitting on
    heyvaldemar-com, the live website, for four and seven days, one of them
    green and mergeable the whole time, and nothing here had ever looked at
    them — not because a check failed but because the listing never handed
    them over. The same repository carries the daily job that copies the
    fleet's numbers into its HTML, and GitHub switches off a private
    repository's schedule after sixty quiet days as readily as a public one's.

    So: stuck pull requests, people waiting, and two questions of each
    schedule, is it disabled and has it stopped firing. Not the standard files:
    a private config repository is not expected to carry Scorecard, and
    reporting that every morning would be noise.
    """
    private = list_owned(include_private=True, private_only=True)
    findings, checked, disabled, pr_stats = [], 0, 0, {"outcomes": {}}
    findings += stuck_dependabot(owner, private, now, stats=pr_stats)
    findings += waiting_on_us(owner, now, only=set(private))
    for full in private:
        listing = gh_or_none("repos/%s/actions/workflows?per_page=100" % full)
        if listing is None:
            continue                          # unreadable here is reported above, as standing
        for wf in listing["workflows"]:
            if not wf["path"].startswith(".github/workflows/"):
                continue
            if wf["state"] != "active":
                disabled += 1
                findings.append("%s: %s is %s" % (full, wf["path"].split("/")[-1], wf["state"]))
                continue
            late, seen = schedule_late(full, wf, now, tolerance)
            checked += seen
            if late:
                findings.append(late)
            if seen:
                more, state = scheduled_outcomes(full, wf, now, tolerance,
                                                 failures=not fleet_kind.triaged(full.split("/")[-1]))
                findings += more
                tally(pr_stats["outcomes"], state)
    if private and not checked and not disabled:
        # Said as a finding, not as an exit: the report reads the JSON, and a
        # half that judged nothing must not file itself as a quiet one.
        findings.append("not one live schedule was judged across %d private repositories — that is this "
                        "check being blind, not the private half being quiet" % len(private))
    return findings, len(private), checked, disabled, pr_stats


def token_expiry():
    """When the credential everything here depends on stops working.

    A fine-grained token answers this in a response header. It is the single
    most likely quiet death of this machinery: the token expires, every job
    that writes anything starts failing, and the jobs that only read carry on
    looking healthy. An absent header is not a finding - a classic token or an
    OAuth session has no expiry to report - but it is said out loud, because
    "checked and there is nothing to report" and "could not check" must not
    look the same.
    """
    # On the app token the question is about his token, the one every job that
    # writes runs on, and it is asked with that token; the app's own expires
    # within the hour by design and is not what can die quietly.
    env = user_env()
    if env is None:
        return None, ("not read: this ran on the app token and FLEET_USER_TOKEN, the token "
                      "the jobs that write run on, was not given")
    kw = {"env": env} if on_app_token() else {}
    try:
        out = subprocess.check_output(["gh", "api", "user", "-i"], stderr=subprocess.DEVNULL, **kw).decode("utf-8", "replace")
    except subprocess.CalledProcessError:
        return None, "the token could not read /user at all"
    for line in out.splitlines():
        if line.lower().startswith("github-authentication-token-expiration:"):
            raw = line.split(":", 1)[1].strip()
            for fmt in ("%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%dT%H:%M:%SZ"):
                try:
                    when = datetime.datetime.strptime(raw, fmt).replace(tzinfo=datetime.timezone.utc)
                    return when, raw
                except ValueError:
                    continue
            return None, "expiry header present but unparsed: %s" % raw
        if line.strip() == "":
            break
    return None, "no expiry header: this token does not expire, or does not say so"


def watch_drift(keep=("heyvaldemar/fleet-ops", "heyvaldemar/fleet-ops-private")):
    """Repositories this account is watching beyond the ones it means to.

    Every report the fleet produces is an issue in fleet-ops, and every report
    about the home servers an issue in fleet-ops-private, so those two are
    the repositories worth watching; the rest were turned down to Participating
    on 2026-09-15 to stop a hundred Dependabot threads a week. It drifts back
    on its own: GitHub subscribes the creator of a repository, and there is no
    longer a setting to opt out of that - the checkbox the documentation used
    to describe is gone from the notification settings page and from the
    documentation.

    So the policy is asserted here instead of remembered. Repositories owned by
    other people are left alone: watching somebody else's work is a decision,
    not drift.
    """
    if on_app_token() and user_env() is None:
        # Said as a finding: a watch list nobody read must not pass for a clean one.
        return ["the watch list was not read: this ran on the app token, which watches nothing, "
                "and FLEET_USER_TOKEN was not given"]
    subs, page, out = [], 1, []
    while page <= 5:
        b = gh_user("user/subscriptions?per_page=100&page=%d" % page)
        if not b:
            break
        subs += b
        if len(b) < 100:
            break
        page += 1
    drift = [r for r in subs if r["owner"]["login"] == "heyvaldemar" and r["full_name"] not in keep]
    # COUNTED, NOT NAMED, OUTSIDE THE HOUSE. GitHub subscribes the creator of a
    # new private repository as readily as a public one, and this line goes
    # into the public copy's log. The fix is the same click either way, on the
    # watching page, so the count is all a person needs from here. A repository
    # whose answer leaves its visibility out is taken to be private.
    mine = [r["full_name"] for r in drift if house() or r.get("private") is False]
    hidden = len(drift) - len(mine)
    if drift:
        named = sorted(mine)[:6]
        listed = ", ".join(named) + (" …" if len(mine) > 6 else "")
        if hidden:
            listed += "%s%d private repository(ies), not named in this copy" % ("; and " if named else "", hidden)
        out.append("watching %d of its own repositories beyond %s, so their Dependabot threads will mail again: %s"
                   % (len(drift), ", ".join(keep), listed))
    return out


def explained(workflow, finding, run_id=None):
    """THIS JOB GOING RED IS NOT NEWS ABOUT THIS JOB — WHEN IT WAS THE REPORT.

    It fails on purpose whenever it finds something, so its own red run arrived
    as a second finding underneath the first, saying only that the report above
    exists. A crash is different and has to stay loud.

    The first version asked whether a report was open, which loops: the report
    would contain nothing but this finding, close for having nothing to say,
    and reopen on the next run. What actually separates the two is WHICH STEP
    failed. The reporting step is the one that exits non-zero on findings;
    anything else failing is a crash, and that is the case this exists for.
    """
    if workflow != OWN_WORKFLOW or not run_id:
        return finding
    env = dict(os.environ)
    own = env.get(SELF_TOKEN)
    if own:
        env["GH_TOKEN"] = own
        env.pop("GITHUB_TOKEN", None)
    try:
        jobs = json.loads(subprocess.check_output(
            ["gh", "api", "repos/%s/actions/runs/%s/jobs" % (env.get("GITHUB_REPOSITORY", ""), run_id)],
            stderr=subprocess.PIPE, env=env))["jobs"]
    except (subprocess.CalledProcessError, ValueError, KeyError):
        return finding                     # could not check: stay loud
    failed = [st["name"] for j in jobs for st in (j.get("steps") or [])
              if st.get("conclusion") == "failure"]
    if not failed:
        return finding                     # failed with no failing step: say so
    if all(name == REPORT_STEP for name in failed):
        return STANDING_PREFIX + finding + " — it was the reporting step, which is this job saying it found something"
    return finding


REPORT_STEP = "Say it where it will be read"
OWN_WORKFLOW = "fleet-heartbeat.yml"
SELF_TOKEN = "FLEET_SELF_TOKEN"


def failing_here(repo, tolerance, now):
    """Scheduled workflows in THIS repository whose latest run failed and which
    have not succeeded inside their own interval."""
    findings, rows = [], []
    states = {w["path"].split("/")[-1]: w for w in gh("repos/%s/actions/workflows?per_page=100" % repo)["workflows"]}
    for name, period, _crons in scheduled_workflows("."):
        meta = states.get(name)
        if not meta or meta["state"] != "active":
            continue
        runs = runs_of(repo, meta["id"], "schedule")
        if not runs:
            continue
        latest = runs[0]
        # A scheduled run that never ended is not "still running" after twelve
        # hours (see STUCK_HOURS); its conclusion is None, which is why the line
        # below would have called it ok for ever.
        for r in runs:
            if (r.get("status") in STUCK_STATES and hours_since(r, now) > STUCK_HOURS
                    and not left_behind(r, runs) and confirm_stuck(repo, r)):
                findings.append(hung_text(repo, name, r, hours_since(r, now)))
                break
        if latest.get("conclusion") in (None, "success", "cancelled", "skipped"):
            rows.append((name, "ok", ""))
            continue
        ok = next((r for r in runs if r.get("conclusion") == "success"), None)
        age = (now - when(ok)).total_seconds() / 3600 if ok else None
        allowed = period * tolerance + 2
        if age is None:
            findings.append(explained(name,
                            "%s has never completed a scheduled run successfully, and its latest one ended in %s"
                            % (name, latest["conclusion"]), latest.get("id")))
            rows.append((name, "FAILING", "never green"))
        elif age > allowed:
            findings.append(explained(name,
                            "%s last succeeded %.0f hours ago and its latest scheduled run ended in %s; its schedule is every %.0f hours"
                            % (name, age, latest["conclusion"], period), latest.get("id")))
            rows.append((name, "FAILING", "%.0fh since green" % age))
        else:
            rows.append((name, "flaked", "green %.0fh ago" % age))
    return findings, rows


def push_workflows(root):
    """Workflows here that run on a push: `on: push` in any of its spellings."""
    out = []
    for path in sorted(glob.glob(os.path.join(root, ".github/workflows/*.yml"))):
        text = open(path, encoding="utf-8").read()
        if re.search(r"(?m)^\s{1,4}push:\s*($|\n)", text) or re.search(r"(?m)^on:\s*(push\s*$|\[[^\]]*\bpush\b)", text):
            out.append(os.path.basename(path))
    return out


def red_on_main(repo, root="."):
    """Push-triggered workflows here whose latest run on main failed.

    The scheduled check never sees them: Verify runs on a push, not a cron,
    and it was red for fourteen hours on 2026-09-24/25 while every scheduled
    job was green and the heartbeat said the machinery was fine. With mail
    off, a red push run in a private repository reaches nobody; this line
    puts it in the same issue as everything else."""
    findings, rows = [], []
    states = {w["path"].split("/")[-1]: w for w in gh("repos/%s/actions/workflows?per_page=100" % repo)["workflows"]}
    # A workflow that also runs on a schedule is judged by failing_here, with
    # its tolerance for a flake; judged here as well it would be named twice,
    # and named for a push run its schedule has since succeeded past. The
    # first sweep of this rule did exactly that to fleet-catalog.yml.
    scheduled = {name for name, _period, _crons in scheduled_workflows(root)}
    for name in push_workflows(root):
        meta = states.get(name)
        if not meta or meta["state"] != "active" or name in scheduled:
            continue
        runs = runs_of(repo, meta["id"], "push", branch="main", n=1)
        if not runs or runs[0].get("conclusion") in (None, "success", "cancelled", "skipped"):
            rows.append((name, "ok", "on push"))
            continue
        findings.append(explained(name, "%s is red on main: its latest push run ended in %s"
                                  % (name, runs[0]["conclusion"]), runs[0].get("id")))
        rows.append((name, "FAILING", "red on main"))
    return findings, rows


def workflow_born(repo, name, now, max_details=20):
    """When a workflow file last came into being: the newest commit that ADDED it.

    The first version took the oldest commit that ever touched the path. In
    the private copy of this repository scorecard.yml was added on
    2026-09-05, deleted the same evening, and added again on 2026-09-25; the
    heartbeat called it 482 hours old and never fired, about a file that had
    existed for a day. A file's age runs from the last time it appeared.

    Walked newest-first, one commit detail per step, because only the detail
    says whether a commit added, changed or removed the file; bounded, since
    this is asked only of a workflow that has never fired, which is almost
    always a new one with a short history. Falls back to the oldest commit
    when the walk finds no add inside its bound, and to now when there is no
    history at all.
    """
    path = ".github/workflows/%s" % name
    commits = gh("repos/%s/commits?path=%s&per_page=100" % (repo, path)) or []
    when = lambda c: datetime.datetime.fromisoformat(c["commit"]["author"]["date"].replace("Z", "+00:00"))
    for c in commits[:max_details]:
        detail = gh("repos/%s/commits/%s" % (repo, c["sha"])) or {}
        if any(f.get("filename") == path and f.get("status") == "added" for f in detail.get("files") or []):
            return when(c)
    return when(commits[-1]) if commits else now


def schedule_here(repo, name, meta, period, allowed, now):
    """One scheduled workflow of this repository: its finding or None, and its table row."""
    if not meta:
        return ("%s is scheduled in this repository but GitHub does not list it as a workflow at all" % name,
                (name, period, "not registered", "—"))
    if meta["state"] != "active":
        # The 60-day case lands here, and it is the whole reason this file
        # exists: a disabled workflow has no failed run to notice.
        return ("%s is %s: it is not running, and it has no failing run to show for it" % (name, meta["state"]),
                (name, period, meta["state"], "—"))
    fired = last_fired(repo, meta["id"], lambda age: age <= allowed)
    if fired is None:
        # Never fired on its schedule. New is fine; old is not, and the age
        # of the file is what tells them apart.
        age = (now - workflow_born(repo, name, now)).total_seconds() / 3600
        if age <= allowed:
            return None, (name, period, "new", "—")
        return ("%s has never fired on its schedule, and it was added %.0f hours ago" % (name, age),
                (name, period, "never fired", "—"))
    age = (now - fired).total_seconds() / 3600
    quiet = age
    if quiet > allowed:
        # THE CLOCK STARTS AT THE LATER OF THE LAST RUN AND THE LAST CHANGE TO
        # THE FILE, as it does in the fleet sweep. codeql.yml here was removed
        # on 2026-10-07, the day it last fired, and added again on 2026-11-01;
        # that afternoon this called it 600 hours quiet, three days before its
        # first Wednesday came round.
        changed = last_changed(repo, ".github/workflows/%s" % name)
        if changed and changed > fired:
            quiet = (now - changed).total_seconds() / 3600
    if quiet <= allowed:
        return None, (name, period, "ok", "%.0fh ago" % age)
    return ("%s last fired %.0f hours ago; its schedule is every %.0f hours, so anything past %.0f is it having stopped"
            % (name, age, period, allowed)), (name, period, "QUIET", "%.0fh ago" % age)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--failing", action="store_true", help="this repository's own jobs that run and fail")
    ap.add_argument("--fleet", action="store_true", help="ask the same question of every public repository")
    ap.add_argument("--private", action="store_true",
                    help="the private repositories' pull requests and schedules; house copy only")
    ap.add_argument("--owner", default="heyvaldemar")
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "heyvaldemar/fleet-ops"))
    ap.add_argument("--root", default=".")
    ap.add_argument("--tolerance", type=float, default=2.0,
                    help="how many intervals a workflow may miss before this is a finding")
    ap.add_argument("--json", dest="js")
    a = ap.parse_args()
    global JSON_OUT, RUN_CACHE
    JSON_OUT = a.js
    if a.fleet or a.private:
        RUN_CACHE = {}                        # collect the runs the schedule check reads anyway

    now = datetime.datetime.now(datetime.timezone.utc)
    if a.failing or a.fleet or a.private:
        # Which allowance this spent, said every run: a mint step that failed
        # falls back to the fleet token, and that must not be silent.
        print("reading on: %s" % ("the app installation's token, its own quota" if on_app_token()
                                  else "the token in GH_TOKEN, his quota"))

    if a.failing:
        findings, rows = failing_here(a.repo, a.tolerance, now)
        red, red_rows = red_on_main(a.repo)
        findings += red
        rows += red_rows
        findings += watch_drift()
        exp, note = token_expiry()
        if exp is not None:
            days = (exp - now).total_seconds() / 86400
            print("  token expires in %.0f days (%s)" % (days, note))
            if days < 14:
                findings.append("the token these jobs run on expires in %.0f days (%s) — every job that writes anything stops that day" % (days, note))
        else:
            print("  token expiry: %s" % note)
        width = max([len(r[0]) for r in rows] or [20])
        for name, state, detail in rows:
            print("%-*s  %-8s %s" % (width, name, state, detail))
        if a.js:
            open(a.js, "w", encoding="utf-8").write(json.dumps(
                dict(repo=a.repo, checked=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     workflows=[dict(name=n, state=s_, detail=d) for n, s_, d in rows],
                     token=note, findings=findings), indent=2) + "\n")
        if not rows:
            sys.exit("no scheduled workflows found to judge — that is this check being broken, not the machinery being well")
        sys.exit(1 if report(findings) else 0)

    if a.fleet:
        findings, repos, checked, disabled, pr_stats = fleet(a.owner, a.tolerance, now)
        print("%d public repositories, %d live schedules among them, %d quiet, %d disabled by GitHub"
              % (repos, checked, len(findings) - disabled, disabled))
        print(outcome_line(pr_stats.get("outcomes", {})))
        # Said out loud every run, clean or not: "looked at nothing" and "found
        # nothing" are the two answers that must never print the same way.
        # Whether a read-only credential was configured at all, never its
        # value. "Checked and there is nothing" and "could not check" must not
        # look the same, and neither must "no such credential".
        print("stuck pull requests: %d of %d repositories read, %d open pull requests seen "
              "(%d refused the list; read credential: %s)"
              % (pr_stats.get("read", 0), pr_stats.get("given", 0), pr_stats.get("prs", 0),
                 pr_stats.get("denied", 0),
                 "present" if os.environ.get(READ_TOKEN) else "absent"))
        if a.js:
            open(a.js, "w", encoding="utf-8").write(json.dumps(
                dict(owner=a.owner, checked=now.strftime("%Y-%m-%dT%H:%M:%SZ"), repositories=repos,
                     scheduled_workflows=checked, outcomes=pr_stats.get("outcomes", {}),
                     findings=findings), indent=2) + "\n")
        if not checked:
            sys.exit("not one scheduled workflow found across %d repositories - that is this check being broken, not the fleet being quiet" % repos)
        sys.exit(1 if report(findings) else 0)

    if a.private:
        # Refused before the first request, not filtered after the last one:
        # a copy that never asks has nothing to print by mistake.
        if not house():
            sys.exit("the private half is named only in the house copy (FLEET_ROLE=house); this one is public")
        findings, repos, checked, disabled, pr_stats = private_half(a.owner, a.tolerance, now)
        print("%d private repositories, %d live schedules among them, %d disabled by GitHub"
              % (repos, checked, disabled))
        print(outcome_line(pr_stats.get("outcomes", {})))
        print("stuck pull requests: %d of %d repositories read, %d open pull requests seen "
              "(%d refused the list; read credential: %s)"
              % (pr_stats.get("read", 0), pr_stats.get("given", 0), pr_stats.get("prs", 0),
                 pr_stats.get("denied", 0),
                 "present" if os.environ.get(READ_TOKEN) else "absent"))
        if a.js:
            open(a.js, "w", encoding="utf-8").write(json.dumps(
                dict(owner=a.owner, checked=now.strftime("%Y-%m-%dT%H:%M:%SZ"), repositories=repos,
                     scheduled_workflows=checked, outcomes=pr_stats.get("outcomes", {}),
                     findings=findings), indent=2) + "\n")
        sys.exit(1 if report(findings) else 0)

    states = {w["path"].split("/")[-1]: w for w in gh("repos/%s/actions/workflows?per_page=100" % a.repo)["workflows"]}

    findings, rows = manifest_drift(a.root), []
    for name, period, crons in scheduled_workflows(a.root):
        finding, row = schedule_here(a.repo, name, states.get(name), period, period * a.tolerance + 2, now)
        if finding:
            findings.append(finding)
        rows.append(row)

    width = max(len(r[0]) for r in rows) if rows else 20
    print("%-*s  %9s  %-13s %s" % (width, "workflow", "every", "state", "last fired"))
    for name, period, state, when in rows:
        print("%-*s  %8.0fh  %-13s %s" % (width, name, period, state, when))
    print()
    if a.js:
        open(a.js, "w", encoding="utf-8").write(json.dumps(
            dict(repo=a.repo, checked=now.strftime("%Y-%m-%dT%H:%M:%SZ"), tolerance=a.tolerance,
                 workflows=[dict(name=n, period_hours=p, state=s, last=w) for n, p, s, w in rows],
                 findings=findings), indent=2) + "\n")
    if not rows:
        # An empty check that exits 0 is the thing this file exists to catch.
        sys.exit("no scheduled workflows found under %s/.github/workflows - either the directory moved or this ran in the wrong place" % a.root)
    if findings and report(findings):
        sys.exit(1)
    print("%d scheduled workflows, all of them have run inside their own interval" % len(rows))


if __name__ == "__main__":
    main()
