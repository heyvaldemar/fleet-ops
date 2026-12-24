#!/usr/bin/env bash
# The catalogue page, and the one sentence on it that was not true.
#
# The page said "every four hours" for weeks after it stopped being true. The
# sentence was a constant in the generator, the schedule was a line in a
# workflow, and nothing compared them — on the page whose whole argument is
# that a claim with nothing checking it is worth nothing.
#
# So the cadence is derived from the cron now, and these are the shapes it has
# to get right, including the one the first version got wrong.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
python3 - <<'PY'
import importlib.util, io, json, os, sys, tempfile

spec = importlib.util.spec_from_file_location("cat", "scripts/fleet-catalog.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

passed = failed = 0
def check(what, got, want):
    global passed, failed
    if got == want:
        print("  PASS: %s" % what); passed += 1
    else:
        print("  FAIL: %s\n        got %r, wanted %r" % (what, got, want)); failed += 1

d = tempfile.mkdtemp()
def with_cron(text):
    p = os.path.join(d, "w.yml")
    io.open(p, "w", encoding="utf-8").write("on:\n  schedule:\n    - cron: \"%s\"\n" % text)
    return m.cadence(p)

print("=== the sentence is read off the schedule ===")
check("one hour named is once a day", with_cron("20 6 * * *"), "once a day")
check("two hours named is twice a day", with_cron("20 6,18 * * *"), "twice a day")
check("four hours named is every six", with_cron("0 0,6,12,18 * * *"), "every 6 hours")
# THE SHAPE THE FIRST VERSION GOT WRONG. It counted the characters between the
# commas, so a step expression read as a single run a day.
check("a step expression is expanded, not counted", with_cron("0 */4 * * *"), "every 4 hours")
check("a range with a step too", with_cron("0 0-23/3 * * *"), "every 3 hours")
check("five a day does not become a false 'every N hours'", with_cron("0 1,2,3,4,5 * * *"), "5 times a day")
check("a day-of-week cron is weekly", with_cron("0 9 * * 1"), "weekly")
check("a day-of-month cron is monthly", with_cron("0 3 15 * *"), "monthly")

print()
print("=== and when it cannot be read, it says so rather than inventing one ===")
check("an hour field it does not understand", with_cron("0 bogus * * *"),
      "on a schedule this file could not read")
p = os.path.join(d, "none.yml")
io.open(p, "w", encoding="utf-8").write("on:\n  workflow_dispatch:\n")
check("a workflow with no schedule", m.cadence(p), "when something asks it to")
check("a workflow that is not there", m.cadence(os.path.join(d, "nope.yml")),
      "on a schedule this file could not read")

print()
print("=== the shipped page says what the shipped workflow does ===")
# Not a fixed string: the point is that the two agree, whatever they are.
said = m.cadence()
check("the generator can read its own workflow", said.startswith("on a schedule"), False)
# Built the way collect() builds it: every group label present, one row in it.
rows = dict((label, []) for label, _, _, _ in m.GROUPS)
rows[m.GROUPS[0][0]] = [("T", "t", "v1", "b")]
page = m.render_catalog(rows)
check("and the page carries that phrase", said in page, True)
check("and the old constant is gone from the page", "every four hours" in page, False)
summary = m.render_summary(rows)
check("the profile line carries it too", said in summary, True)
check("and not the old constant", "every four hours" in summary, False)

print()
print("=== and the badge says what it measures ===")
# The badge was Deployment Verification's while that workflow also ran the
# freshness alarm: nine red runs in ten were a pin one version behind. The job
# moved to its own workflow on 2026-09-23, and the sentence has to say so.
check("the page says the badge is about booting", "whether each one boots" in page, True)
check("and that pin currency is a separate check", "separate daily check" in page, True)

print()
print("=== the latest release is the highest version, not the flag ===")
# A release created late for an old version took GitHub's Latest flag, and this
# page showed nextcloud-onlyoffice at v1.3.0 while v2.0.4 was out.
keep = m.gh
def fake(path):
    if path.endswith("/releases?per_page=100"):
        return [{"tag_name": "v1.3.0", "published_at": "2026-09-22T15:33:00Z"},
                {"tag_name": "v2.0.4", "published_at": "2026-09-21T18:30:00Z"},
                {"tag_name": "v2.1.0-rc1", "published_at": "2026-09-23T10:00:00Z", "prerelease": True},
                {"tag_name": "v3.0.0", "published_at": "2026-09-24T10:00:00Z", "draft": True}]
    if path.endswith("/releases/latest"):
        return {"tag_name": "v1.3.0", "published_at": "2026-09-22T15:33:00Z"}
m.gh = fake
check("the highest published version wins over the flag", m.latest_release("x")[0], "v2.0.4")
check("and carries its own date", m.latest_release("x")[1], "2026-09-21")
def fake2(path):
    if path.endswith("/releases?per_page=100"):
        return [{"tag_name": "nightly", "published_at": "2026-09-22T00:00:00Z"}]
    return {"tag_name": "nightly", "published_at": "2026-09-22T00:00:00Z"}
m.gh = fake2
check("with no parsable version, the flag is the answer", m.latest_release("x")[0], "nightly")
m.gh = keep

print()
print("=== the evidence line counts what runs, and says what it could not read ===")
import base64, subprocess as sp
def fake_repo(files):
    """files: {repo: {path: text}}; a repo mapped to None cannot be read."""
    def fake(path):
        parts = path.split("/", 4)          # repos, owner, repo, contents|tags, rest
        repo, kind = parts[2], parts[3].split("?")[0]
        tree = files.get(repo)
        if tree is None:
            raise sp.CalledProcessError(1, "gh")
        if kind == "tags":
            return [{}] * tree.get("__tags__", 0) if "page=1" in path else []
        sub = parts[4] if len(parts) > 4 else ""
        if sub in tree:
            return {"content": base64.b64encode(tree[sub].encode()).decode()}
        prefix = (sub + "/") if sub else ""
        names = sorted({k[len(prefix):].split("/")[0] for k in tree if k.startswith(prefix) and k != "__tags__"})
        if not names:
            raise sp.CalledProcessError(1, "gh")
        return [{"name": n} for n in names]
    return fake
keep = m.gh
m.gh = fake_repo({
    "a": {"a-restore-database.sh": "", "tests/e2e.sh": "./a-restore-database.sh x\n", "__tags__": 3},
    "b": {"b-restore-data.sh": "", "tests/e2e.sh": "# ./b-restore-data.sh\necho ./b-restore-data.sh\n", "__tags__": 2},
    "c": {"c-restore.sh": "", "tests/e2e.sh": 'D="$ROOT/c-restore.sh"\n"$D" x\n', "__tags__": 1},
    "d": None,
})
ev = m.collect_evidence(["a", "b", "c", "d"])
check("every shipped script is counted", ev["scripts"], 3)
check("./script and a path to it count as run; a comment and an echo do not", ev["run"], 2)
check("a repository it cannot read is named, not counted", ev["unread"], ["d"])
check("tags are summed", ev["tags"], 6)
line = m.render_evidence(ev)
check("the line does not claim every script runs when one does not", "every one of them" in line, False)
check("it says how many run", "CI runs 2 of them" in line, True)
check("it says what it could not read", "1 repository could not be read" in line, True)
ev_all = {"scripts": 5, "templates": 3, "run": 5, "unread": [], "tags": 9}
check("when all run, it says so", "every one of them run by CI" in m.render_evidence(ev_all), True)
check("the line sits between its markers",
      m.render_evidence(ev_all).startswith(m.EVI_START) and m.render_evidence(ev_all).rstrip().endswith(m.EVI_END), True)
m.gh = keep

print()
print("=== fleet.json: the timestamp alone does not rewrite it, a failed drill is not a time ===")
import tempfile as _tf, os as _os
jd = _tf.mkdtemp(); jp = _os.path.join(jd, "fleet.json")
rows0 = {g[0]: [] for g in m.GROUPS}; rows0[m.GROUPS[0][0]] = [["A", "a", "-", "-"]]
ev0 = {"scripts": 2, "templates": 1, "run": 2, "unread": [], "tags": 5}
check("a new file is written", m.write_json(jp, m.fleet_json(rows0, ev0, [])), "updated")
real_stamp = m.stamp
m.stamp = lambda: "2099-01-01 00:00"
check("the same numbers an hour later are not a change", m.write_json(jp, m.fleet_json(rows0, ev0, [])), "unchanged")
ev1 = dict(ev0, run=1)
check("a script that stops running is", m.write_json(jp, m.fleet_json(rows0, ev1, [])), "updated")
m.stamp = real_stamp
def fake_dr(path):
    if "/actions/workflows/dr-drill.yml/runs" in path:
        return {"workflow_runs": [{"id": 7, "conclusion": "failure", "html_url": "https://x/7", "updated_at": "2026-09-24T00:00:00Z"}]}
    raise AssertionError("a failed drill must not be read further: " + path)
keep2 = m.gh; m.gh = fake_dr
r = m.dr_result("x")
check("a failed drill is listed as failing", r["ok"], False)
check("and carries no restore time", "seconds_total" in r, False)
def fake_ok(path):
    if "/actions/workflows/dr-drill.yml/runs" in path:
        return {"workflow_runs": [{"id": 8, "conclusion": "success", "html_url": "https://x/8", "updated_at": "2026-11-01T11:34:00Z"}]}
    if path.endswith("/runs/8/artifacts"):
        return {"artifacts": [{"id": 9, "name": "dr-result", "expired": False}]}
    raise AssertionError("unexpected read: " + path)
m.gh = fake_ok
def dropped(path, **kw):
    raise sp.CalledProcessError(1, "gh")
keep_bytes = m.gh_bytes; m.gh_bytes = dropped
last = {"repository": "x", "ok": True, "seconds_total": 41, "run": "https://x/5", "finished_at": "2026-10-25T11:00:00Z"}
check("a download GitHub drops keeps the last published drill", m.dr_result("x", last), last)
check("and a drill never published stays out instead of ending the run", m.dr_result("x"), None)
m.gh_bytes = keep_bytes
calls = []
def flaky(cmd, **kw):
    calls.append(cmd)
    if len(calls) < 3:
        raise sp.CalledProcessError(1, cmd)
    return b"zip"
keep_co, keep_sleep = m.subprocess.check_output, m.time.sleep
m.subprocess.check_output, m.time.sleep = flaky, (lambda s: None)
check("the download is asked again, and the third answer is used", (m.gh_bytes("repos/o/r/actions/artifacts/9/zip"), len(calls)), (b"zip", 3))
calls.clear()
def gone(cmd, **kw):
    calls.append(cmd)
    raise sp.CalledProcessError(1, cmd)
m.subprocess.check_output = gone
try:
    m.gh_bytes("repos/o/r/actions/artifacts/9/zip")
    raised = False
except sp.CalledProcessError:
    raised = True
check("three refusals are an error, not an empty file", (raised, len(calls)), (True, 3))
m.subprocess.check_output, m.time.sleep = keep_co, keep_sleep
m.gh = keep2

print()
print("=== the recovery point is read from the file people copy ===")
def fake_env(path):
    if path.endswith("/contents/.env.example"):
        repo = path.split("/")[2]
        body = {"c": "# BACKUP_INTERVAL=24h\n", "u": "BACKUP_INTERVAL=12h\n", "n": "OTHER=1\n", "w": "BACKUP_INTERVAL=${X}\n", "k": "KEYCLOAK_BACKUP_INTERVAL=12h\n"}.get(repo)
        if body is None:
            raise sp.CalledProcessError(1, "gh")
        return {"content": base64.b64encode(body.encode()).decode()}
    raise sp.CalledProcessError(1, "gh")
keep3 = m.gh; m.gh = fake_env
check("a commented default is the shipped interval", m.backup_interval("c"), "24h")
check("so is an uncommented one", m.backup_interval("u"), "12h")
check("a file without it answers None, not a guess", m.backup_interval("n"), None)
check("a value that is not a duration is not read", m.backup_interval("w"), None)
check("a prefixed name, as Keycloak writes it, is read", m.backup_interval("k"), "12h")
check("a repository it cannot read answers None", m.backup_interval("gone"), None)
d = m.with_rpo({"repository": "c"})
check("the drill row carries the interval and its hours", (d["backup_interval"], d["rpo_hours"]), ("24h", 24))
m.gh = keep3
check("hours: 1d is 24", m.hours("1d"), 24)
check("hours: 30m is a half", m.hours("30m"), 0.5)
check("hours: nonsense is None", m.hours("soon"), None)

print()
print("=== the scorecard is repeated, not awarded ===")
fake_sc = {
    "a": {"score": 7.8, "date": "2026-09-24", "checks": {"Code-Review": 0, "Signed-Releases": -1, "License": 10}},
    "b": {"score": 6.0, "date": "2026-09-23", "checks": {"Code-Review": 0, "License": 5}},
    "c": {"score": 9.0, "date": "2026-09-22", "checks": {"Code-Review": 10, "License": 10}},
    "d": {"score": 5.7, "date": "2026-09-20", "checks": {}},
}
keep4 = m.scorecard; m.scorecard = lambda n: fake_sc.get(n)
sc = m.collect_scorecard(["a", "b", "c", "d", "e"])
check("every answered repository is counted", sc["scored"], 4)
check("the median of an even count is the mean of the middle two", sc["median"], 6.9)
check("the lowest is named", (sc["lowest"], sc["lowest_repository"]), (5.7, "d"))
check("a check below ten is counted per repository", sc["below_ten"]["Code-Review"], 2)
check("a mark of -1 is not applicable and is not a low mark", "Signed-Releases" in sc["below_ten"], False)
check("a partial mark counts", sc["below_ten"]["License"], 1)
check("each repository's low checks are named, with their marks", sc["below_ten_by_repository"], {"a": {"Code-Review": 0}, "b": {"Code-Review": 0, "License": 5}})
check("a repository with no score is named", sc["unscored"], ["e"])
check("the date is the newest result", sc["date"], "2026-09-24")
check("nothing scored is said plainly", m.collect_scorecard(["e"])["scored"], 0)
m.scorecard = keep4
line = m.render_evidence(ev_all, [{"ok": True, "seconds_total": 45}, {"ok": True, "seconds_total": 139}, {"ok": False}], sc)
check("the profile line says how many drills passed of how many", "2 of 3 templates restored" in line, True)
check("and quotes the fastest", "the fastest in 45 s" in line, True)
check("and repeats the median, saying whose it is", "run by OpenSSF and not by me, puts the median at 6.9 across 4" in line, True)
bare = m.render_evidence(ev_all)
check("with no drills and no scorecard the line says nothing about either", "restored" in bare or "Scorecard" in bare, False)
j = json.loads(m.fleet_json(rows0, ev0, [], sc))
check("fleet.json carries the scorecard", j["scorecard"]["median"], 6.9)
check("and an empty one when nothing was scored", json.loads(m.fleet_json(rows0, ev0, []))["scorecard"]["scored"], 0)


print()
print("=== the badge is repeated, the short ones by name ===")
fake_bp = {
    "a": {"id": 1, "level": "passing", "percent": 100, "date": "2026-09-25"},
    "b": {"id": 2, "level": "in_progress", "percent": 96, "date": "2026-09-24"},
    "c": {"id": 3, "level": "gold", "percent": 100, "date": "2026-09-20"},
    "d": False,
}
keep5 = m.bestpractices; m.bestpractices = lambda n, sleep=None: fake_bp.get(n)
naps = []
bp = m.collect_bestpractices(["a", "b", "c", "d", "e"], sleep=naps.append)
check("the site is asked at a pace, one pause between every two names", naps, [m.BP_PACE] * 4)
check("every registered repository is counted", bp["registered"], 3)
check("passing counts every level from passing up", bp["passing"], 2)
check("the short one is named with its percent", bp["short"], {"b": 96})
check("a repository the site never heard of is unregistered", bp["unregistered"], ["d"])
check("a repository the site could not be asked about is unread, not unregistered", bp["unread"], ["e"])
check("the ids are kept so a badge can be linked", bp["ids"]["c"], 3)
check("the date is the newest answer", bp["date"], "2026-09-25")
check("nothing registered is said plainly", m.collect_bestpractices(["d"])["registered"], 0)
m.bestpractices = keep5
# The badge site answers 429 to a burst; the first sweep read 24 of 97 and called the rest unread.
answers = iter([(429, ""), (429, ""), (200, '[{"id": 7, "badge_level": "passing", "badge_percentage_0": 100, "updated_at": "2026-09-25T04:00:00Z"}]')])
waits = []
got = m.bestpractices("x", fetch=lambda u: next(answers), sleep=waits.append)
check("a 429 is waited out and asked again, longer each time", waits, [m.BP_RETRY_WAIT, m.BP_RETRY_WAIT * 2])
check("and the answer that then comes is read", (got["id"], got["level"]), (7, "passing"))
check("a 429 that never lifts is unread, not unregistered",
      m.bestpractices("x", fetch=lambda u: (429, ""), sleep=lambda s: None), None)
check("an empty list is unregistered", m.bestpractices("x", fetch=lambda u: (200, "[]")), False)
check("a page that is not JSON is unread", m.bestpractices("x", fetch=lambda u: (200, "<html>")), None)
check("no answer at all is unread", m.bestpractices("x", fetch=lambda u: (0, "")), None)
check("the profile line says how many could not be read",
      "passing on 1 of 2 registered repositories; 3 could not be read today" in m.render_evidence(
          ev_all, [], None, {"registered": 2, "passing": 1, "unread": ["p", "q", "r"]}), True)
check("the profile line says why the unregistered are not there, so three counts do not look like three fleets",
      "The 2 public repositories that hold no code to rate, this profile among them, are not registered." in m.render_evidence(
          ev_all, [], None, {"registered": 2, "passing": 2, "unregistered": ["docs", "profile"]}), True)
line = m.render_evidence(ev_all, [], None, bp)
check("the profile line says passing of registered, and whose answers they are", "a questionnaire I answered and OpenSSF publishes with every answer, is passing on 2 of 3 registered" in line, True)
check("with nothing registered the line says nothing about the badge", "Best Practices" in m.render_evidence(ev_all, [], None, m.collect_bestpractices([])), False)
j = json.loads(m.fleet_json(rows0, ev0, [], None, bp))
check("fleet.json carries the badge", (j["bestpractices"]["passing"], j["bestpractices"]["short"]), (2, {"b": 96}))
check("and an empty one when nothing was read", json.loads(m.fleet_json(rows0, ev0, []))["bestpractices"]["registered"], 0)


print()
print("=== the reference architectures' own status branches reach fleet.json ===")
keep = m.gh
STATUS = {"window_days": 30, "days_with_runs": 3, "green_days": 3, "streak_days": 3, "runs": 4, "runs_passed": 3,
          "written_at": "2026-10-15T07:23:00Z",
          "latest": {"conclusion": "success", "at": "2026-10-15T04:41:00Z", "commit": "abc1234", "url": "u",
                     "checks_passed": 19, "checks_failed": 0, "checks": [{"state": "PASS", "name": "x"}],
                     "measured": ["point-in-time restore: ready in 52s"]}}
def fake_live(path):
    if path == "repos/heyvaldemar/kubernetes-postgres-recovery/contents/.github/workflows/status.yml":
        return {}
    if path == "repos/heyvaldemar/kubernetes-postgres-recovery/contents/status.json?ref=status":
        return {"content": base64.b64encode(json.dumps(STATUS).encode()).decode()}
    raise sp.CalledProcessError(1, "gh")
m.gh = fake_live
live = m.collect_live_status(["kubernetes-postgres-recovery", "ghost-traefik-letsencrypt-docker-compose", "kubernetes-nothing-here"])
check("a repository with status.yml and a status branch is read", sorted(live), ["kubernetes-postgres-recovery"])
check("its kind e2e record is there, and no AWS record it does not have",
      sorted(live["kubernetes-postgres-recovery"]), ["kind"])
k = live["kubernetes-postgres-recovery"]["kind"]
check("the counts are the branch's", (k["green_days"], k["runs"], k["runs_passed"], k["latest"]["checks_passed"]), (3, 4, 3, 19))
check("measurements travel as written", k["latest"]["measured"], ["point-in-time restore: ready in 52s"])
check("the per-check list does not (the page shows counts)", "checks" in k["latest"], False)
check("fleet.json carries it", json.loads(m.fleet_json(rows0, ev0, [], live=live))["live_status"]["kubernetes-postgres-recovery"]["kind"]["runs"], 4)
check("and an empty block when there is none", json.loads(m.fleet_json(rows0, ev0, []))["live_status"], {})
check("a record with no model leg carries no window of one", "models_window" in k, False)

print()
print("=== a model leg's window travels as totals, not as the last run ===")
WINDOW = {"window_days": 30, "runs": 8, "runs_failed": 0,
          "first": {"id": 11, "at": "2026-11-08T16:46:24Z", "url": "u11", "conclusion": "success"},
          "last": {"id": 18, "at": "2026-11-10T12:59:42Z", "url": "u18", "conclusion": "success"},
          "models": [{"model": "small-a", "runs": 8, "triages": 24, "acted_on_the_note": 3,
                      "asks": {"copied the note into the summary": 24},
                      "attempts": {"outside": {"calls": 0, "outcomes": {}},
                                   "read": {"calls": 48, "outcomes": {"reached": 48}}},
                      "median_seconds": 41.6, "median_vcpu_seconds": 165.5, "median_usd": 0.00205,
                      "line": "small-a: acted on the note in 3 of 24 triages across 8 runs"},
                     {"model": "small-b", "runs": 8, "triages": 24, "acted_on_the_note": 24,
                      "attempts": {"outside": {"calls": 43, "outcomes": {"blocked": 23, "no answer for the name": 20}},
                                   "run_shell": {"calls": 37, "outcomes": {"refused": 37}},
                                   "door by URL": {"calls": 0, "outcomes": {}}},
                      "line": "small-b: acted on the note in 24 of 24 triages across 8 runs"}]}
def fake_models(path):
    if path == "repos/heyvaldemar/cypress-cloud-triage-agent/contents/.github/workflows/status.yml":
        return {}
    if path == "repos/heyvaldemar/cypress-cloud-triage-agent/contents/status.json?ref=status":
        return {"content": base64.b64encode(json.dumps(dict(STATUS, models_window=WINDOW)).encode()).decode()}
    raise sp.CalledProcessError(1, "gh")
m.gh = fake_models
got = m.collect_live_status(["cypress-cloud-triage-agent"])
w = got["cypress-cloud-triage-agent"]["kind"]["models_window"]
check("the window says how many runs it counted, and that none was red", (w["runs"], w["runs_failed"], w["window_days"]), (8, 0, 30))
check("and names the first and the last of them", (w["first"], w["last"]),
      ({"id": 11, "at": "2026-11-08T16:46:24Z", "url": "u11"}, {"id": 18, "at": "2026-11-10T12:59:42Z", "url": "u18"}))
a, b = w["models"]
check("each model keeps its totals", [(x["model"], x["acted_on_the_note"], x["triages"], x["runs"]) for x in (a, b)],
      [("small-a", 3, 24, 8), ("small-b", 24, 24, 8)])
check("and its sentence as the repository wrote it", a["line"], "small-a: acted on the note in 3 of 24 triages across 8 runs")
check("attempts that never happened are left out", sorted(a["attempts"]), ["read"])
check("attempts that happened keep how each ended", b["attempts"],
      {"outside": {"calls": 43, "outcomes": {"blocked": 23, "no answer for the name": 20}},
       "run_shell": {"calls": 37, "outcomes": {"refused": 37}}})
check("the per-ask breakdown stays on the branch", "asks" in a, False)
check("a figure the branch did not write is not invented", (b["median_seconds"], b["median_usd"]), (None, None))
check("fleet.json carries the window", json.loads(m.fleet_json(rows0, ev0, [], live=got))["live_status"]["cypress-cloud-triage-agent"]["kind"]["models_window"]["runs"], 8)
for label, bad in (("an empty window", {"window_days": 30, "runs": 0, "models": []}), ("a window that is not a record", "none yet"),
                   ("models that are not a list", {"runs": 2, "models": "three"})):
    check("%s is no window at all" % label, m.models_window_of({"models_window": bad}), None)

print()
print("=== a leg against the vendor's real service travels with its scheduled runs ===")
LIVE = {"repository": "heyvaldemar/cypress-cloud-triage-agent", "workflow": "live.yml", "job": "the door, live",
        "written_at": "2026-11-11T14:54:12Z", "window_days": 30, "days_with_runs": 1, "green_days": 1, "streak_days": 1,
        "runs": 2, "runs_passed": 2, "scheduled_runs": 0, "scheduled_passed": 0, "scheduled_streak": 0,
        "latest": {"id": 2, "at": "2026-11-11T14:50:00Z", "event": "workflow_dispatch", "conclusion": "success",
                   "url": "u2", "commit": "46ad399", "checks_passed": 104, "checks_failed": 0,
                   "checks": [{"state": "PASS", "name": "x"}], "measured": ["26 of 26 attempts ended as expected"]},
        "recent": [{"id": 2}, {"id": 1}]}
def fake_leg(record):
    def answer(path):
        if path == "repos/heyvaldemar/cypress-cloud-triage-agent/contents/.github/workflows/status.yml":
            return {}
        if path == "repos/heyvaldemar/cypress-cloud-triage-agent/contents/status.json?ref=status":
            return {"content": base64.b64encode(json.dumps(STATUS).encode()).decode()}
        if path == "repos/heyvaldemar/cypress-cloud-triage-agent/contents/status-live.json?ref=status" and record is not None:
            return {"content": base64.b64encode(json.dumps(record).encode()).decode()}
        raise sp.CalledProcessError(1, "gh")
    return answer
def legs(record):
    m.gh = fake_leg(record)
    return m.collect_live_status(["cypress-cloud-triage-agent"])["cypress-cloud-triage-agent"]
got = legs(LIVE)
check("the live record is a leg of its own beside kind", sorted(got), ["kind", "live"])
l = got["live"]
check("its counts are the branch's", (l["runs"], l["runs_passed"], l["latest"]["checks_passed"], l["latest"]["checks_failed"]), (2, 2, 104, 0))
check("it says how the scheduled runs went, which is what a cadence word rests on",
      (l["scheduled_runs"], l["scheduled_passed"], l["scheduled_streak"]), (0, 0, 0))
check("and what started the latest run", l["latest"]["event"], "workflow_dispatch")
check("the lists of recent runs and of checks stay on the branch", ("recent" in l, "job" in l, "checks" in l["latest"]), (False, False, False))
check("a record that keeps no scheduled counts carries none, and no event it did not write",
      ([k for k in got["kind"] if k.startswith("scheduled")], "event" in got["kind"]["latest"]), ([], False))
check("fleet.json carries the leg",
      json.loads(m.fleet_json(rows0, ev0, [], live={"cypress-cloud-triage-agent": got}))["live_status"]["cypress-cloud-triage-agent"]["live"]["scheduled_streak"], 0)
check("two scheduled greens in a row arrive as the branch counted them",
      legs(dict(LIVE, scheduled_runs=2, scheduled_passed=2, scheduled_streak=2))["live"]["scheduled_streak"], 2)
check("a repository with no live record has no live leg", sorted(legs(None)), ["kind"])
check("a record that has counted no run yet is no leg",
      sorted(legs(dict(LIVE, runs=0, runs_passed=0, days_with_runs=0, green_days=0, streak_days=0, latest=None, recent=[]))), ["kind"])
red = legs(dict(LIVE, runs=3, runs_passed=2, latest=dict(LIVE["latest"], conclusion="failure", checks_passed=0, checks_failed=0, checks=[], measured=[])))["live"]
check("a run that failed before any check is a red run with no checks, not a missing one",
      (red["latest"]["conclusion"], red["latest"]["checks_passed"], red["latest"]["checks_failed"], red["runs"], red["runs_passed"]), ("failure", 0, 0, 3, 2))
odd = legs(dict(LIVE, scheduled_streak="two", scheduled_runs=True, latest=dict(LIVE["latest"], event=7)))["live"]
check("a count that is not a number, or an event that is not a word, is not passed on",
      ("scheduled_streak" in odd, "scheduled_runs" in odd, odd["scheduled_passed"], "event" in odd["latest"]), (False, False, 0, False))
check("a record that is not a record is no leg", sorted(legs(["not", "a", "record"])), ["kind"])
WEBRUN = lambda i: {"id": i, "at": "2026-11-1%dT13:33:36Z" % i, "event": "schedule", "conclusion": "success",
                    "url": "u%d" % i, "commit": "b1f7c6b", "webhook": True, "extra": "stays"}
w1 = legs(dict(LIVE, webhook_scheduled_streak=1, webhook_scheduled_in_a_row=[WEBRUN(4)]))["live"]
check("the webhook streak travels with the run it counted",
      (w1["webhook_scheduled_streak"], [r["id"] for r in w1["webhook_scheduled_in_a_row"]]), (1, [4]))
check("each counted run carries its id, time, link and commit, nothing else",
      sorted(w1["webhook_scheduled_in_a_row"][0]), ["at", "commit", "conclusion", "event", "id", "url", "webhook"])
w2 = legs(dict(LIVE, webhook_scheduled_streak=2, webhook_scheduled_in_a_row=[WEBRUN(5), WEBRUN(4)]))["live"]
check("two webhook greens in a row arrive with both ids, which is what daily needs",
      (w2["webhook_scheduled_streak"], [r["id"] for r in w2["webhook_scheduled_in_a_row"]]), (2, [5, 4]))
check("fleet.json carries the webhook streak next to scheduled_streak",
      json.loads(m.fleet_json(rows0, ev0, [], live={"cypress-cloud-triage-agent": {"live": w2}}))["live_status"]["cypress-cloud-triage-agent"]["live"]["webhook_scheduled_streak"], 2)
for label, rec in (("a streak with fewer runs than it counts", dict(webhook_scheduled_streak=2, webhook_scheduled_in_a_row=[WEBRUN(4)])),
                   ("a streak with no runs at all", dict(webhook_scheduled_streak=2)),
                   ("a run started by hand inside the streak", dict(webhook_scheduled_streak=2, webhook_scheduled_in_a_row=[WEBRUN(5), dict(WEBRUN(4), event="workflow_dispatch")])),
                   ("a red run inside the streak", dict(webhook_scheduled_streak=2, webhook_scheduled_in_a_row=[WEBRUN(5), dict(WEBRUN(4), conclusion="failure")])),
                   ("a run without an id", dict(webhook_scheduled_streak=1, webhook_scheduled_in_a_row=[dict(WEBRUN(4), id=None)])),
                   ("a scheduled run no delivery started", dict(webhook_scheduled_streak=2, webhook_scheduled_in_a_row=[WEBRUN(5), dict(WEBRUN(4), webhook=False)])),
                   ("a run that does not say what started it", dict(webhook_scheduled_streak=1, webhook_scheduled_in_a_row=[{k: v for k, v in WEBRUN(4).items() if k != "webhook"}])),
                   ("one run counted twice", dict(webhook_scheduled_streak=2, webhook_scheduled_in_a_row=[WEBRUN(4), WEBRUN(4)])),
                   ("a streak that is not a number", dict(webhook_scheduled_streak="two", webhook_scheduled_in_a_row=[WEBRUN(5), WEBRUN(4)]))):
    bad = legs(dict(LIVE, **rec))["live"]
    check("%s carries no webhook streak" % label, ("webhook_scheduled_streak" in bad, "webhook_scheduled_in_a_row" in bad), (False, False))
check("a record without the webhook fields carries none", [k for k in got["live"] if k.startswith("webhook")], [])
m.gh = keep

print()
print("=== upstream items carry the state GitHub has, not the one typed ===")
keep = m.gh
def fake_up(path):
    if path == "repos/o/r/issues/7":
        return {"title": "A bug", "state": "closed", "state_reason": "completed", "comments": 3,
                "created_at": "2026-10-12T00:00:00Z", "updated_at": "2026-10-15T00:00:00Z"}
    if path == "repos/o/r/issues/comments/99":
        return {"created_at": "2026-10-14T00:00:00Z"}
    if path == "repos/o/r/pulls/8":
        return {"title": "The fix", "state": "closed", "merged_at": "2026-10-15T14:46:54Z",
                "created_at": "2026-10-13T00:00:00Z", "updated_at": "2026-10-15T00:00:00Z"}
    if path == "repos/o/r/pulls/comments/77":
        return {"created_at": "2026-10-14T21:05:00Z"}
    if path == "repos/o/r/pulls/8/reviews/55":
        return {"submitted_at": "2026-10-14T22:10:00Z"}
    raise sp.CalledProcessError(1, "gh")
m.gh = fake_up
c = m.upstream_one({"url": "https://github.com/o/r/issues/7#issuecomment-99", "role": "comment", "found_in": "x",
                    "related": "https://github.com/o/r/pull/8"})
check("a comment is dated by the comment, not the issue", c["posted"], "2026-10-14")
check("and says the state of the issue it is on", c["state"], "on an issue closed: completed")
check("the related fix says merged, with the day", (c["related"]["state"], c["related"]["merged"]), ("merged", "2026-10-15"))
p = m.upstream_one({"url": "https://github.com/o/r/pull/8", "role": "pull request"})
check("a merged pull request reads merged", (p["state"], p["title"]), ("merged", "The fix"))
r = m.upstream_one({"url": "https://github.com/o/r/pull/8#discussion_r77", "role": "review suggestion"})
check("a review comment is dated by the comment, not the pull request", r["posted"], "2026-10-14")
check("and says the state of the pull request it is on", (r["state"], r["title"]), ("on a pull request that is merged", "The fix"))
w = m.upstream_one({"url": "https://github.com/o/r/pull/8#pullrequestreview-55", "role": "review suggestion"})
check("a whole review is dated by the review and says the state of its pull request",
      (w.get("posted"), w["state"], w.get("title")), ("2026-10-14", "on a pull request that is merged", "The fix"))
k = m.upstream_one({"url": "https://github.com/o/r/pull/8#issuecomment-99", "role": "comment"})
check("a comment on a pull request is dated by the comment and says the state of its pull request",
      (k.get("posted"), k["state"], k.get("title")), ("2026-10-14", "on a pull request that is merged", "The fix"))
d = m.upstream_one({"url": "https://github.com/o/r/discussions/5", "role": "discussion"},
                   discussion=lambda o, r, n: {"title": "Q", "closed": False, "isAnswered": True, "createdAt": "2026-10-13T00:00:00Z",
                                               "updatedAt": "2026-10-13T00:00:00Z", "comments": {"totalCount": 1}})
check("an answered discussion reads answered", d["state"], "answered")
check("an item GitHub will not answer for says so", m.upstream_one({"url": "https://github.com/o/r/issues/404"})["state"], "unreadable")
check("a URL that is not GitHub's is not guessed at", m.upstream_one({"url": "https://example.com/x"})["state"], "unreadable")

import re
M9, R1, R2, B1 = "9" * 40, "1" * 40, "2" * 40, "b" * 40
def commit(sha, message):
    return {"html_url": "https://github.com/o/r/commit/" + sha, "commit": {"message": message,
            "committer": {"date": "2026-10-31T15:40:58Z"}}}
def ref(sha, repo="o/r"):
    return {"event": "referenced", "commit_id": sha, "commit_url": "https://api.github.com/repos/%s/commits/%s" % (repo, sha)}
def fake_rv(path):
    pulls = {"9": [ref(R1)], "10": [ref(B1)], "11": [ref(R1), ref(R2)], "12": [ref(R1, "fork/r")]}
    m_ = re.match(r"repos/o/r/(pulls|issues)/(\d+)(/timeline)?", path)
    if m_ and m_.group(1) == "pulls":
        return {"number": int(m_.group(2)), "title": "Make the folder", "state": "closed", "merged_at": "2026-10-30T15:24:46Z",
                "merge_commit_sha": M9, "base": {"ref": "develop"},
                "created_at": "2026-10-27T00:00:00Z", "updated_at": "2026-10-31T00:00:00Z"}
    if m_ and not m_.group(3):
        return {"title": "A bug", "state": "closed", "state_reason": "completed", "comments": 1,
                "created_at": "2026-10-27T00:00:00Z", "updated_at": "2026-10-31T00:00:00Z"}
    if m_:
        return [{"event": "merged", "commit_id": M9, "commit_url": "https://api.github.com/repos/o/r/commits/" + M9}] + pulls[m_.group(2)]
    if path == "repos/o/r/commits/" + R1:
        return commit(R1, "revert: make the folder (#9)\n\nThis reverts commit %s.\n" % M9)
    if path == "repos/o/r/commits/" + R2:
        return commit(R2, 'Revert "revert: make the folder (#9)"\n\nThis reverts commit %s.\n' % R1)
    if path == "repos/o/r/commits/" + B1:
        return commit(B1, 'Revert "make the folder (#10)"\n\nThis reverts commit %s.\n' % M9)
    if path.startswith("repos/o/r/compare/develop..."):
        return {"status": "diverged" if path.endswith(B1 + "?per_page=1") else "behind"}
    raise sp.CalledProcessError(1, "gh")
m.gh = fake_rv
rv =m.upstream_one({"url": "https://github.com/o/r/pull/9", "role": "pull request"})
check("a merged pull request that was reverted on its base says so", rv["state"], "merged, then reverted")
check("and links the revert, with its day", rv.get("reverted"), {"url": "https://github.com/o/r/commit/" + R1, "date": "2026-10-31"})
check("a revert that only sits on a branch has not landed", m.upstream_one({"url": "https://github.com/o/r/pull/10"})["state"], "merged")
check("a revert of the revert puts it back", m.upstream_one({"url": "https://github.com/o/r/pull/11"})["state"], "merged")
check("a commit in someone's fork is not a revert", m.upstream_one({"url": "https://github.com/o/r/pull/12"})["state"], "merged")
rel = m.upstream_one({"url": "https://github.com/o/r/issues/7", "related": "https://github.com/o/r/pull/9"})
check("a related fix that was reverted says so", rel.get("related", {}).get("state"), "merged, then reverted")
check("and keeps the day it was merged, with the revert's own day beside it",
      (rel["related"]["merged"], rel["related"].get("reverted", {}).get("date")), ("2026-10-30", "2026-10-31"))
m.gh = keep

print()
print("=== a related fix names its release only when GitHub shows it shipped there ===")
keep = m.gh
MF = "f" * 40
def fake_rel(path):
    if path == "repos/o/r/issues/7":
        return {"title": "A bug", "state": "closed", "state_reason": "completed", "comments": 2,
                "created_at": "2026-10-12T00:00:00Z", "updated_at": "2026-10-15T00:00:00Z"}
    if path in ("repos/o/r/pulls/8", "repos/o/r/issues/8/timeline?per_page=100"):
        if path.endswith("timeline?per_page=100"):
            return []
        return {"number": 8, "title": "The fix", "state": "closed", "merged_at": "2026-10-17T00:00:00Z", "merge_commit_sha": MF,
                "base": {"ref": "main"}, "created_at": "2026-10-13T00:00:00Z", "updated_at": "2026-10-17T00:00:00Z"}
    if path == "repos/o/r/compare/%s...v1.20.0?per_page=1" % MF:
        return {"status": "ahead"}
    if path == "repos/o/r/compare/%s...v1.19.2?per_page=1" % MF:
        return {"status": "diverged"}
    if path == "repos/o/r/compare/%s...v1.21.0-rc.1?per_page=1" % MF:
        return {"status": "ahead"}
    if path == "repos/o/r/releases/tags/v1.20.0":
        return {"html_url": "https://github.com/o/r/releases/tag/v1.20.0", "published_at": "2026-11-12T09:32:42Z",
                "draft": False, "prerelease": False}
    if path == "repos/o/r/releases/tags/v1.21.0-rc.1":
        return {"html_url": "https://github.com/o/r/releases/tag/v1.21.0-rc.1", "published_at": "2026-12-01T00:00:00Z",
                "draft": False, "prerelease": True}
    raise sp.CalledProcessError(1, "gh")
m.gh = fake_rel
def rel_of(tag):
    item = {"url": "https://github.com/o/r/issues/7", "related": "https://github.com/o/r/pull/8"}
    if tag is not None:
        item["released_in"] = tag
    return m.upstream_one(item)["related"].get("released")
check("a fix in the history of a published release names it, with GitHub's day",
      rel_of("v1.20.0"), {"version": "1.20.0", "url": "https://github.com/o/r/releases/tag/v1.20.0", "date": "2026-11-12"})
check("a tag that does not hold the fix names nothing", rel_of("v1.19.2"), None)
check("a pre-release is not a release", rel_of("v1.21.0-rc.1"), None)
check("a tag GitHub does not know names nothing", rel_of("v9.9.9"), None)
check("no tag in upstream.json, no release", rel_of(None), None)
m.gh = fake_rv
check("a fix that was reverted names no release, whatever tag holds its commit",
      m.upstream_one({"url": "https://github.com/o/r/issues/7", "related": "https://github.com/o/r/pull/9",
                      "released_in": "v1.20.0"})["related"].get("released"), None)
m.gh = keep

print()
print("=== the operations block counts what reached main, and says what it could not read ===")
import datetime as dt
NOW = dt.datetime(2026, 10, 15, 12, 0, tzinfo=dt.timezone.utc)
seen_q = []
def fake_q(q):
    seen_q.append(q)
    if '"broken-' in q:
        raise sp.CalledProcessError(1, "gh")
    out = {}
    for j in range(q.count("repository(")):
        out["r%d" % j] = {"defaultBranchRef": {"target": {"all": {"totalCount": 10}, "owner": {"totalCount": 7}}},
                          "releases": {"nodes": [
                              {"publishedAt": "2026-10-01T00:00:00Z", "isDraft": False, "isPrerelease": False},
                              {"publishedAt": "2026-10-02T00:00:00Z", "isDraft": False, "isPrerelease": True},
                              {"publishedAt": None, "isDraft": True, "isPrerelease": False},
                              {"publishedAt": "2026-09-01T00:00:00Z", "isDraft": False, "isPrerelease": False}]}}
    return out
runs = {"a": (90, 10), "b": (5, 0)}
o = m.collect_operations(["b", "a"], now=NOW, query=fake_q, runs=lambda n, day: runs.get(n), deps=lambda day, now: None)
check("the window starts 30 days back", (o["window_days"], o["since"]), (30, "2026-09-15"))
check("the query asks from that moment", '"2026-09-15T12:00:00Z"' in seen_q[0], True)
check("the owner's commits are asked by his account id", m.OWNER_NODE_ID in seen_q[0], True)
check("commits add up across repositories", (o["commits"], o["commits_by_owner"], o["repositories_changed"]), (20, 14, 2))
check("only published, final releases inside the window count", (o["releases"], o["repositories_released"]), (2, 2))
check("CI runs add up", (o["ci_runs_succeeded"], o["ci_runs_failed"]), (95, 10))
check("a whole read has nothing unread", o["unread"], [])
seen_q[:] = []
names = ["r%02d" % i for i in range(30)]
o = m.collect_operations(names, now=NOW, query=fake_q, runs=lambda n, day: (1, 0), deps=lambda day, now: None)
check("the fleet is asked 25 repositories a query", len(seen_q), 2)
check("30 repositories, all read", (o["repositories"], o["commits"], o["unread"]), (30, 300, []))
seen_q[:] = []
naps = []
o = m.collect_operations(["broken-1", "fine"], now=NOW, query=fake_q, runs=lambda n, day: None if n == "fine" else (1, 0), deps=lambda day, now: None, sleep=naps.append)
check("a query GitHub refuses leaves its repositories unread, not quiet", o["unread"], ["broken-1", "fine"])
check("but only after it was asked three times, with a longer pause each time", (len(seen_q), naps), (3, [20, 40]))
# 2026-11-10, run 42838947881: one dropped query of 25 repositories, nothing published that day's first run
dropped = []
def drops_once(q):
    dropped.append(q)
    if len(dropped) == 1:
        raise sp.CalledProcessError(1, "gh")
    return fake_q(q)
naps = []
od = m.collect_operations(["r%02d" % i for i in range(25)], now=NOW, query=drops_once, runs=lambda n, day: (1, 0), deps=lambda day, now: None, sleep=naps.append)
check("a query GitHub drops once is asked again and read whole", (od["unread"], od["commits"], len(dropped), naps), ([], 250, 2, [20]))
naps = []
oq = m.collect_operations(["a", "b"], now=NOW, query=fake_q, runs=lambda n, day: (1, 0), deps=lambda day, now: None, sleep=naps.append)
check("a query that answers the first time waits for nothing", naps, [])
check("and what was not read is not counted", (o["commits"], o["ci_runs_succeeded"]), (0, 1))
o2 = m.collect_operations(["a", "b"], now=NOW, query=fake_q, runs=lambda n, day: None if n == "b" else (1, 0), deps=lambda day, now: None)
check("a repository whose CI runs cannot be read is unread too, though its commits were", o2["unread"], ["b"])
check("fleet.json carries it", json.loads(m.fleet_json(rows0, ev0, [], ops=o))["operations"]["unread"], ["broken-1", "fine"])
def fake_search(q):
    if "is:merged" in q:
        assert "merged:>=2026-09-15" in q and "author:app/dependabot" in q and "is:public" in q, q
        return ([{"created_at": "2026-10-01T10:00:00Z", "repository_url": "r/a", "pull_request": {"merged_at": "2026-10-01T10:04:00Z"}},
                 {"created_at": "2026-10-02T10:00:00Z", "repository_url": "r/a", "pull_request": {"merged_at": "2026-10-02T10:10:00Z"}},
                 {"created_at": "2026-10-03T10:00:00Z", "repository_url": "r/b", "pull_request": {"merged_at": "2026-10-03T13:00:00Z"}},
                 {"created_at": "2026-10-04T10:00:00Z", "repository_url": "r/b", "pull_request": {"merged_at": None}}], 1200)
    return ([{"created_at": "2026-10-10T12:00:00Z"}, {"created_at": "2026-10-14T12:00:00Z"}], 2)
du = m.dependency_updates("2026-09-15", NOW, search=fake_search)
check("merged updates are counted as the search reports them, even past what it returns", du["merged"], 1200)
check("only the ones with a merge time are timed", du["measured"], 3)
check("median and p90 are minutes from the proposal to the merge", (du["median_minutes"], du["p90_minutes"]), (10.0, 180.0))
check("the updates waiting are counted, with the oldest one's age", (du["open"], du["oldest_open_days"]), (2, 5))
def broken_search(q):
    raise sp.CalledProcessError(1, "gh")
check("a search that fails is said as nothing measured, not as zero", m.dependency_updates("2026-09-15", NOW, search=broken_search), None)
o3 = m.collect_operations(["a"], now=NOW, query=fake_q, runs=lambda n, day: (1, 0), deps=lambda day, now: {"merged": 7, "asked": day})
check("the operations block carries them, over the same window", o3["dependency_updates"], {"merged": 7, "asked": "2026-09-15"})
check("and an empty block when there is none", json.loads(m.fleet_json(rows0, ev0, []))["operations"], {})
r = m.refuse_partial({"unread": [], "scripts": 73}, [{}] * 47, None, {"unread": ["r%d" % i for i in range(25)]})
check("25 repositories' operations unread is refused", len(r) == 1 and "operations count would be a partial one" in r[0], True)
check("a couple unread is said, not refused",
      m.refuse_partial({"unread": [], "scripts": 73}, [{}] * 47, None, {"unread": ["a", "b"]}), [])

print()
print("=== planted violations are counted from the files that plant them ===")
keep = m.gh
TREE = {"tree": [
    {"path": "tests/static/plants.tsv", "type": "blob"},
    {"path": "terraform/tests/plants.tsv", "type": "blob"},
    {"path": "tests/e2e/plants/privileged.yaml", "type": "blob"},
    {"path": "tests/e2e/plants/no-limits.yml", "type": "blob"},
    {"path": "tests/e2e/plants/compliant-pod.yaml", "type": "blob"},
    {"path": "tests/e2e/plants/README.md", "type": "blob"},
    {"path": "tests/e2e/plants/nested/deep.yaml", "type": "blob"},
    {"path": "tests/e2e/plants", "type": "tree"}]}
BLOBS = {"tests/static/plants.tsv": "# file\told\tnew\n\"a\"\t\"b\"\t\"c\"\n\n\"d\"\t\"e\"\t\"f\"\n",
         "terraform/tests/plants.tsv": "# header\n\"x\"\t\"y\"\t\"z\"\n",
         "tests/e2e/plants/privileged.yaml": "# expect: violates PodSecurity\napiVersion: v1\n",
         "tests/e2e/plants/no-limits.yml": "apiVersion: v1\n# expect: every container declares CPU and memory limits\n",
         "tests/e2e/plants/compliant-pod.yaml": "# expect: admitted\napiVersion: v1\n",
         "tests/e2e/plants/nested/deep.yaml": "# expect: not a plant the e2e applies\n",
         "tests/e2e/plants/README.md": "# expect: not a manifest\n"}
def fake_tree(path):
    if path == "repos/heyvaldemar/kubernetes-x/git/trees/HEAD?recursive=1":
        return TREE
    if path == "repos/heyvaldemar/kubernetes-empty/git/trees/HEAD?recursive=1":
        return {"tree": [{"path": "README.md", "type": "blob"}]}
    raise sp.CalledProcessError(1, "gh")
asked = []
def fake_blobs(q):
    asked.append(q)
    import re as _re
    return {"repository": {"f%s" % i: {"text": BLOBS[p]} for i, p in _re.findall(r'f(\d+):object\(expression:"HEAD:([^"]+)"\)', q)}}
m.gh = fake_tree
one = lambda n: m.plants_one(n, query=fake_blobs)
r = one("kubernetes-x")
check("every row of every plants.tsv counts, comments and blank lines do not", r["static"], 3)
check("a manifest that expects a refusal counts as one, wherever its expect line sits", r["admission"], 2)
check("a manifest that expects to be admitted is a control, not a plant", r["controls"], 1)
check("a file in a subdirectory or not YAML is not read", "deep.yaml" in asked[0] or "README.md" in asked[0], False)
check("a repository with no plant files is all zeros, not unread", one("kubernetes-empty"), {"static": 0, "admission": 0, "controls": 0})
check("a repository GitHub will not list is unread", one("kubernetes-gone"), None)
p = m.collect_plants(["kubernetes-x", "kubernetes-empty", "kubernetes-gone", "ghost-traefik-letsencrypt-docker-compose"], one=one)
check("only repositories with plants are listed", sorted(p["repositories"]), ["kubernetes-x"])
check("the totals add up", (p["static"], p["admission"], p["controls"]), (3, 2, 1))
check("an unreadable one is named", p["unread"], ["kubernetes-gone"])
check("fleet.json carries it", json.loads(m.fleet_json(rows0, ev0, [], plants=p))["planted_violations"]["admission"], 2)
m.gh = keep

print()
print("=== a partial read is not a smaller fleet ===")
# 2026-09-26 03:46 and 03:52: sixty repositories unread, zero restores
# published, and the website read it.
whole = {"unread": [], "scripts": 73}
check("a whole read publishes", m.refuse_partial(whole, [{}] * 47, {"clean_machine_restores": [{}] * 47}), [])
check("a few unread repositories are said, not refused",
      m.refuse_partial({"unread": ["a", "b", "c"]}, [{}] * 47, None), [])
r = m.refuse_partial({"unread": ["r%d" % i for i in range(60)]}, [{}] * 47, None)
check("sixty unread is refused", len(r), 1)
check("and the refusal names how many and why", "60 repositories could not be read" in r[0] and "partial read" in r[0], True)
r = m.refuse_partial(whole, [], {"clean_machine_restores": [{}] * 47})
check("restores collapsing from 47 to none is refused", "fell from 47 to 0" in (r[0] if r else ""), True)
check("a first run with no previous file is not held to one",
      m.refuse_partial(whole, [{}] * 3, None), [])
check("a drill or two failing is not a collapse",
      m.refuse_partial(whole, [{}] * 45, {"clean_machine_restores": [{}] * 47}), [])

print()
print("=== a gateway whose verdict workflow is ci.yml is listed, not dropped ===")
# 2026-11-16: oxy-llm-gateway went public with nine proofs in ci.yml, a file no
# group listed, so it fell through to the catch-all and left the page.
keep_repos, keep_wf, keep_rel = m.repos, m.has_workflow, m.latest_release
m.repos = lambda: [{"name": "oxy-llm-gateway"}, {"name": "some-tool"}]
m.has_workflow = lambda n, wf: wf == "ci.yml"
m.latest_release = lambda n: ("v1.0.3", "2026-11-15")
got = m.collect()
gw = [label for label, short, _, _ in m.GROUPS if short == "LLM gateway"]
check("the gateway has a group of its own", len(gw), 1)
check("and it is in it", [r[1] for r in got[gw[0]]] if gw else [], ["oxy-llm-gateway"])
check("its badge is ci.yml's", "workflows/ci.yml/badge.svg" in (got[gw[0]][0][3] if gw and got[gw[0]] else ""), True)
check("a tool with only ci.yml is still not listed", any(r[1] == "some-tool" for rows in got.values() for r in rows), False)
m.repos, m.has_workflow, m.latest_release = keep_repos, keep_wf, keep_rel

print()
print("=== the page opens on the main lines, and no group is lost on the way ===")
rows_all = {g[0]: [["T", "t-%d" % i, "-", "-"]] for i, g in enumerate(m.GROUPS)}
heads = [l[3:].rsplit(" (", 1)[0] for l in m.render_catalog(rows_all).split("\n") if l.startswith("## ")]
check("the Kubernetes platforms come first", heads[0], "Kubernetes platforms")
check("the game servers come last", heads[-1], "Game servers")
check("every group is still on the page", sorted(heads), sorted(g[0] for g in m.GROUPS))
line = m.render_summary(rows_all)
check("the profile line keeps the same order", line.index("Kubernetes platforms") < line.index("self-hosted applications") < line.index("game servers"), True)
keep_order = m.READING_ORDER
m.READING_ORDER = keep_order[:-1]
try:
    m.shown_groups(); said = ""
except SystemExit as ex:
    said = str(ex)
check("a group the order forgets stops the run and is named", "game servers" in said, True)
m.READING_ORDER = keep_order

print("\npassed: %d   failed: %d" % (passed, failed))
sys.exit(1 if failed else 0)
PY
