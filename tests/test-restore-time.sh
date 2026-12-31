#!/usr/bin/env bash
# The restore-time measurement (docs/restore-time.md), without a guest: the
# queue and its order, resumption, each outcome, the proof, the noise rules, what
# the summary prints, and the order a unit's two boots do things in. Docker, the
# database and the application are played. The guest itself is not proved here.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/restore-time.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

cat >"$TMP/cases.py" <<'PY'
import contextlib, importlib.util, io, json, os, shutil, signal, subprocess, sys

here, tmp = sys.argv[1], sys.argv[2]
os.makedirs(tmp, exist_ok=True)
os.environ.update(PL_STATE=os.path.join(tmp, "state"), ASB_STATE=os.path.join(tmp, "asb"),
                  XDG_CONFIG_HOME=os.path.join(tmp, "config"), GUEST_MEM_GIB="5", PL_CACHE="0")
sys.path.insert(0, here)  # guest.py imports apps.py and restore.py from beside itself


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(here, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pl, guest, restore = load("pl"), load("guest"), load("restore")
checks = 0


def check(name, got, want):
    global checks
    checks += 1
    if got != want:
        sys.exit("FAIL %s: got %r, want %r" % (name, got, want))


def put(path, text):
    path = os.path.join(tmp, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


H, SHA = "h" * 12, "c" * 40
SUMS = {"pl_rows": ["750", "123"], "pl_blobs": ["1", "456"]}

# --- the queue ---------------------------------------------------------------
lines = restore.queue(os.path.join(here, "restore-queue.tsv"))
check("probes, negative controls, difference controls, then the rounds",
      [p for p, _, _, _ in lines], ["probe"] * 2 + ["negative"] * 2 + ["slow"] * 2 + ["restore"] * 18)
check("the probes are at the large size and are two engines", lines[:2], [("probe", "keycloak", 10, 1), ("probe", "wordpress", 10, 1)])
check("three rounds, each both engines at 1, 3 and the large size", [(t, g, n) for _, t, g, n in lines[6:]],
      [(t, g, n) for n in (1, 2, 3) for g in (1, 3, "large") for t in ("keycloak", "wordpress")])
check("each template is on the power-loss queue too", set(restore.APPS) - {t for t, _ in pl.queue()}, set())


# --- records -----------------------------------------------------------------
def rec(phase="restore", template="keycloak", gib=1, repeat=1, outcome="restored", seconds=100.0, **more):
    r = {"kind": "restore", "harness": H, "phase": phase, "template": template, "size_gib": gib, "repeat": repeat,
         "outcome": outcome, "release": "v1.0.0", "commit": SHA, "minutes": 10, "size_bytes": gib << 30,
         "archive_bytes": 1000, "before": SUMS, "after": SUMS, "script_sha256": "s" * 64, "guest_size": {"cpus": 4}}
    r.update({k: seconds for k in restore.TIMES})
    r.update(more)
    return r


def done(line, large=10, **more):
    phase, template, size, repeat = line
    extra = {"control_ok": True, "outcome": "restore_failed"} if phase == "negative" else {}
    seconds = {"seconds": 200.0} if phase == "slow" else {}
    return rec(phase, template, large if size == "large" else size, repeat, **dict(extra, **seconds, **more))


def pick(recs, **more):
    args = dict(release_of=lambda t: "v1.0.0", commit_of=lambda t, r: SHA, new_pulls=lambda t, r: 0, left=60, lines=lines)
    args.update(more)
    release_of, commit_of, new_pulls, left = (args.pop(k) for k in ("release_of", "commit_of", "new_pulls", "left"))
    return restore.pick(recs, H, release_of, commit_of, new_pulls, left, **args)


def chosen(recs, **more):
    choice, job = pick(recs, **more)
    return (job["phase"], job["template"], job["gib"], job["repeat"]) if job else choice[0]


# --- the order, and resumption -----------------------------------------------
order, recs = [], []
for line in lines:
    order.append(chosen(recs))
    recs.append(done(line))
check("unit after unit in the file's order", order, [(p, t, 10 if g == "large" else g, n) for p, t, g, n in lines])
check("and then nothing", chosen(recs), "empty")
check("after an interruption the next unfinished one, no finished one again", chosen(recs[:9]), order[9])
check("a record out of order is not repeated", chosen([recs[0], recs[2]]), order[1])
check("another version's records do not count", chosen([dict(r, harness="old") for r in recs]), order[0])
check("a repeat that failed is not replaced", chosen(recs[:6] + [done(lines[6], outcome="restore_failed")]), order[7])
check("nor one that measured nothing", chosen(recs[:6] + [done(lines[6], outcome="not_measured")]), order[7])
check("a refused pull is not a try", chosen(recs[:6] + [done(lines[6], outcome="not_measured", rate_limited=True)]), order[6])
lost = done(lines[2], outcome="not_measured", control_ok=None)
check("a control that measured nothing is tried again", chosen(recs[:2] + [lost] * 2), order[2])
check("three times in all, then the queue stops", pick(recs[:2] + [lost] * 3)[0][0], "stop")
check("a negative control the script accepted stops the queue", pick(recs[:2] + [done(lines[2], control_ok=False)])[0][0], "stop")
check("a release and its commit are the first unit's for the whole queue",
      (pick(recs[:1] + recs[2:3], release_of=lambda t: "v2.0.0")[1]["commit"],
       pick(recs[:1], release_of=lambda t: "v2.0.0")[0][3]), (SHA, "v2.0.0"))
check("and a template's own", pick(recs[:2] + [recs[2]], release_of=lambda t: "v2.0.0")[0][3], "v1.0.0")
check("a commit that cannot be read waits, and writes nothing", pick([], commit_of=lambda t, r: None)[0][0], "wait")
check("over the pull budget: wait", pick([], new_pulls=lambda t, r: 61)[0][0], "wait")
check("a unit that would meet the benchmark waits", pick([], in_time=lambda m: m < 50)[0][0], "wait")
check("a unit nothing is known of needs its whole limit", pick([])[1]["need"], restore.LIMIT_MINUTES)
check("a measured size needs half as much again as it took", pick(recs[:12])[1]["need"], 15)
check("unless the window has stopped it since", pick(recs[:12], cut={"restore keycloak": {}})[1]["need"], 50)

# --- the large size ----------------------------------------------------------
probes = recs[:2]
check("both probes finished: 10 GiB", restore.large_size(probes), 10)
check("one probe so far: not decided", restore.large_size(probes[:1]), None)
slow_probe = done(lines[0], outcome="not_measured", limit_hit=True)
check("a probe that ran out of time or disk: 6 GiB for both", restore.large_size([slow_probe, probes[1]]), 6)
check("and it is not tried again", chosen([slow_probe]), order[1])
check("the rounds then ask for 6", chosen([slow_probe, probes[1]] + recs[2:10])[2], 6)
check("a probe that failed for another reason says nothing", restore.large_size([done(lines[0], outcome="not_measured"), probes[1]]), None)
check("and is tried again", chosen([done(lines[0], outcome="not_measured")]), order[0])

# --- the outcomes ------------------------------------------------------------
JOB = {"phase": "restore", "template": "keycloak", "gib": 1, "repeat": 1, "commit": SHA}
ARMED = {"before": SUMS, "indexes": ["a", "b"], "size_bytes": 1 << 30, "archive_bytes": 500, "backup_seconds": 12.34}
GOOD = {"exit": 0, "restore_seconds": 50.0, "load_seconds": 30.0, "healthy_seconds": 70.0, "answer_seconds": 80.0,
        "after": SUMS, "indexes": ["a", "b"], "second_mark_gone": True, "answer_holds": True}


def outcome(job=JOB, armed=ARMED, **changed):
    v = restore.verdict(job, armed, dict(GOOD, **changed))
    return v["outcome"], v.get("reason", "")


check("everything holds", outcome(), ("restored", ""))
check("the times are the ones reported, in tenths", restore.verdict(JOB, ARMED, GOOD)["backup_seconds"], 12.3)
check("the script failed", outcome(exit=1), ("restore_failed", "the script exited 1"))
check("a wrong checksum", outcome(after=dict(SUMS, pl_rows=["750", "124"])), ("restore_failed", "the rows or their checksum differ"))
check("a row fewer", outcome(after=dict(SUMS, pl_blobs=["0", "456"]))[0], "restore_failed")
check("rows that could not be read", outcome(after=None)[0], "restore_failed")
check("the second mark still there", outcome(second_mark_gone=False), ("restore_failed", "the second mark is still there"))
check("nobody could say it is gone", outcome(second_mark_gone=None)[0], "restore_failed")
check("a missing index", outcome(indexes=["a"]), ("restore_failed", "the indexes differ"))
check("no correct answer", outcome(answer_holds=False), ("restore_failed", "no correct answer"))
check("never healthy again", outcome(healthy_seconds=None), ("restore_failed", "not every service came back healthy"))
check("the script's lines not found is not measured, not failed", outcome(load_seconds=None)[0], "not_measured")
check("a guest that could not begin", outcome(reason="the stack did not come up again after the reboot")[0], "not_measured")
check("an exit nobody reported", outcome(exit=None)[0], "not_measured")
check("a time that is not a number is no time", outcome(answer_seconds="80")[0], "restore_failed")
NEG = dict(JOB, phase="negative")
v = restore.verdict(NEG, ARMED, dict(GOOD, exit=1, second_mark_gone=False, after=None))
check("the negative control: refused and nothing touched", (v["control_ok"], v["outcome"]), (True, "restore_failed"))
for name, changed in (("the script accepted it", {"exit": 0, "second_mark_gone": True}),
                      ("it failed after replacing the database", {"exit": 1, "second_mark_gone": True}),
                      ("nothing says the database was left alone", {"exit": 1, "second_mark_gone": None})):
    v = restore.verdict(NEG, ARMED, dict(GOOD, **changed))
    check("the negative control is not flagged: " + name, (v["control_ok"], v["outcome"]), (False, "restore_failed"))


for name, report in (("only a reason", {"reason": "the stack did not come up again after the reboot"}),
                     ("no exit", dict(GOOD, exit=None)),
                     ("a reason beside an exit", {"reason": "the empty database is not there", "exit": 1})):
    v = restore.verdict(NEG, ARMED, report)
    check("a negative control with %s is not measured, and judges no script" % name,
          (v["outcome"], v["result"], "control_ok" in v), ("not_measured", "not_measured", False))
    kept = restore.seal(NEG, dict(v, kind="restore", harness=H, template="keycloak", release="v1.0.0", phase="negative",
                                  size_gib=1, repeat=1), ())
    check("and is tried again: " + name, chosen(recs[:2] + [kept]), order[2])

# --- the record as it is kept ------------------------------------------------
def sealed(**rec_):
    return restore.seal(JOB, rec_, ((os.path.join(tmp, "state"), "<state>"), (tmp, "<home>")))


s = sealed(result="not_measured", reason="before the power cut: stopped at its limit")
check("a unit out of time", (s["outcome"], s["limit_hit"], s["reason"]), ("not_measured", True, "in the first boot: stopped at its limit"))
for reason in ("this machine's disk ran low", "after the power cut: the unit's limit of 50 minutes ran out",
               "write failed: No space left on device"):
    check("a probe's answer too: " + reason, sealed(result="not_measured", reason=reason)["limit_hit"], True)
check("another reason is not a limit", sealed(result="not_measured", reason="the guest ended without a word")["limit_hit"], False)
s = sealed(result="not_measured", reason="OSError: %s/guest and %s/x" % (os.path.join(tmp, "state"), tmp))
check("no path of this machine", s["reason"], "OSError: <state>/guest and <home>/x")
s = sealed(result="measured", outcome="restore_failed", restore_seconds=5.0, backup_seconds=1.0)
check("only restored has times", [k for k in restore.TIMES if k in s], [])
s = sealed(result="not_measured", outcome="restored", restore_seconds=5.0, control_ok=True)
check("a wall not shown takes the outcome and the control with it",
      (s["outcome"], "restore_seconds" in s, "control_ok" in s), ("not_measured", False, False))
check("the line of the queue is in every record", (s["phase"], s["size_gib"], s["repeat"], s["commit"]), ("restore", 1, 1, SHA))


# --- the noise rules ---------------------------------------------------------
check("a range of exactly 20% of the median is steady", restore.unsteady([90.0, 100.0, 110.0]), False)
check("in tenths too, where floats would say otherwise", restore.unsteady([0.9, 1.0, 1.1]), False)
check("one tenth over is unsteady", restore.unsteady([90.0, 100.0, 110.1]), True)
check("cells apart by more than 20% of the larger", restore.differ([70.0, 70.0, 70.0], [100.0, 100.0, 100.0]), True)
check("exactly 20% is not told apart", restore.differ([80.0, 80.0, 80.0], [100.0, 100.0, 100.0]), False)
check("ranges that overlap are not told apart", restore.differ([50.0, 60.0, 100.0], [100.0, 130.0, 140.0]), False)
check("the slowed load over the slowest by more than 20% of the median", restore.slow_shows(130.1, [90.0, 100.0, 110.0]), True)
check("exactly 20% over is not", restore.slow_shows(130.0, [90.0, 100.0, 110.0]), False)


# --- the summary -------------------------------------------------------------
def told(recs_):
    return restore.summary(recs_, H)


def line_of(recs_, start):
    return next(l.strip() for l in told(recs_) if l.strip().startswith(start))


full = [done(line) for line in lines]
check("a whole cell says median, lowest and highest",
      "restore 100.0 (100.0-100.0) s" in line_of(full, "keycloak 1 GiB:"), True)
varied = [dict(r, restore_seconds=90.0 + 10 * r["repeat"] * 2) if r["phase"] == "restore" else r for r in full]
check("an unsteady time gets no single figure", "restore unsteady 110.0-150.0 s" in line_of(varied, "keycloak 1 GiB:"), True)
check("a cell short of a repeat is incomplete", line_of(full[:-1], "wordpress 10 GiB:"), "wordpress 10 GiB: incomplete: 2 of 3 restored")
failed = full[:-1] + [done(lines[-1], outcome="restore_failed")]
check("and says why", line_of(failed, "wordpress 10 GiB:"), "wordpress 10 GiB: incomplete: 2 of 3 restored (restore_failed)")
for field in restore.FIELDS:
    holed = full[:-1] + [{k: v for k, v in full[-1].items() if k != field}]
    if field == "harness":
        continue  # without it the record is another version's
    check("a record without %s does not fill a cell" % field, line_of(holed, "wordpress 10 GiB:"),
          "wordpress 10 GiB: incomplete: 2 of 3 restored (a record with a field missing)")
check("no time before the negative control is refused",
      line_of([r for r in full if r["phase"] != "negative"], "keycloak 1 GiB:"),
      "keycloak 1 GiB: no time is used: the negative control has not been refused")
weak = [dict(r, load_seconds=110.0) if r["phase"] == "slow" else r for r in full]
check("no time of an engine whose difference control showed none", line_of(weak, "keycloak 3 GiB:").split(": ", 1)[1].startswith("no time is used: half the CPU"), True)
check("no time while it cannot be judged", "cannot be judged yet" in line_of([r for r in full if r["phase"] != "slow"], "wordpress 1 GiB:"), True)
marked = [dict(r, restore_seconds=7777.0) if r["phase"] == "probe" else r for r in full]
check("a probe's times are never printed", any("7777" in l for l in told(marked)), False)
check("cells are compared where both stand", any(l.strip().startswith("keycloak 1 GiB against keycloak 3 GiB: differ in nothing") for l in told(full)), True)
check("no restore record, no line", restore.summary([{"kind": "template"}], H), [])

# --- the guest: the first boot -----------------------------------------------
did, events = [], []


class Failed(Exception):
    pass


def emit(event, **facts):
    events.append((event, json.loads(json.dumps(facts))))


class Box:
    """guest.py's namespace, with Docker played."""
    Failed = Failed
    emit = staticmethod(emit)

    def __init__(self, healthy=True):
        self.healthy, self.ran = healthy, []

    def env_file(self, path):
        return {}

    def compose(self, files, project):
        return ["docker", "compose", "-p", project]

    def containers(self, project):
        return [{"id": s, "service": s, "state": "running", "health": "healthy"} for s in ("keycloak", "postgres", "backups")]

    def must(self, command, timeout=600, **more):
        self.ran.append(command)
        did.append((" ".join(command[:5]), more.get("env", {}).get("KEYCLOAK_BACKUP_INIT_SLEEP")))
        return ""

    def run(self, command, timeout=600, **more):
        self.ran.append(command)
        if command[:2] == ["systemctl", "poweroff"]:
            did.append(("poweroff " + " ".join(command[2:]), None))
        return 0, ""

    def watch(self, *a, **k):
        return {"healthy": 1.0 if self.healthy else None}


real = {k: getattr(restore, k) for k in ("make_mark", "load", "checksums", "take_backup", "query", "holds_mark",
                                         "second_mark_there", "time_script", "time")}


class Still:
    """The time module, with no waiting."""

    def __getattr__(self, name):
        return getattr(real["time"], name)

    def sleep(self, seconds):
        did.append(("sleep", seconds))


restore.time = Still()
restore.make_mark = lambda g, *a: did.append(("first mark", None))
restore.load = lambda g, c, e, target: did.append(("rows", target)) or target + 5
restore.take_backup = lambda g, *a: did.append(("backup", None)) or (9.5, "/srv/b/k-1.gz", 1 << 30)
restore.query = lambda g, c, e, text, timeout=3600: did.append(("second mark", None)) or []
restore.holds_mark = lambda *a: False
restore.second_mark_there = lambda *a: True
answers = []
restore.checksums = lambda g, c, e: answers.pop(0)
synced = os.sync
os.sync = lambda: did.append(("sync", None))

ENV = {"APP_HOSTNAME": "app.test", "COMPOSE_PROJECT_NAME": "keycloak", "KEYCLOAK_BACKUP_INIT_SLEEP": "24h",
       "KEYCLOAK_BACKUP_INTERVAL": "24h"}
STACK = {"project": "keycloak", "ignore": [], "url": "u", "ok": "200", "env": {}, "tree": tmp}
CONF = {"template": "keycloak", "token": "t", "restore": {"phase": "restore", "gib": 3}}


def arm(conf=CONF, after_reset=(None, None)):
    del did[:], events[:]
    answers[:] = [(SUMS, ["a"]), after_reset]
    box = Box()
    restore.arm(box, conf, dict(STACK), ENV, ["c.yml"], {"keycloak": "running"}, {"docker": "1"})
    return box


box = arm()
steps = [d[0] for d in did if d[0] not in ("sleep",)]
check("mark, rows, backup, empty database, second mark, clean shutdown", steps,
      ["first mark", "rows", "backup", "docker compose -p keycloak down", "docker volume rm keycloak_keycloak-postgres",
       "docker compose -p keycloak up", "second mark", "sync", "poweroff "])
check("the rows are made to the size asked for, in bytes", dict(did)["rows"], 3 << 30)
check("the loop sleeps again on the empty database, so no backup runs in the second boot",
      dict(did)["docker compose -p keycloak up"], "24h")
armed = dict(events)["armed"]
check("what the host is told", (armed["size_bytes"], armed["archive"], armed["archive_bytes"], armed["backup_seconds"], armed["before"]),
      ((3 << 30) + 5, "k-1.gz", 1 << 30, 9.5, SUMS))
try:
    arm(after_reset=(SUMS, ["a"]))
    check("rows still there after the reset void the unit", "ran", "stopped")
except Failed:
    check("rows still there after the reset void the unit", "stopped", "stopped")
restore.holds_mark = lambda *a: True
try:
    arm()
    check("so does a mark that still answers", "ran", "stopped")
except Failed:
    check("so does a mark that still answers", "stopped", "stopped")
restore.holds_mark = lambda *a: False
restore.take_backup = lambda g, *a: (1.0, "/srv/b/k-1.gz", 1000)
try:
    arm()
    check("an archive under a quarter of the database is not used", "ran", "stopped")
except Failed as e:
    check("an archive under a quarter of the database is not used", "compressible" in str(e), True)
check("the loop is asleep while rows are made", restore.asleep("wordpress"), {"BACKUP_INIT_SLEEP": "24h", "BACKUP_INTERVAL": "24h"})
for template, app in restore.APPS.items():
    slowed = {}
    box = Box()
    box.must = lambda command, timeout=600, **more: slowed.update(more.get("env") or {}) or ""
    restore.empty_database(box, {"phase": "slow", "template": template}, tmp, ENV, [], {}, STACK)
    check("the difference control halves the CPU of database and backups: " + template,
          sorted(slowed.get(k, "") for k in app["slow"]), ["0.25", "0.5"])

# --- the guest: the second boot ----------------------------------------------
ran = []


def second(phase="restore", healthy=True, mark=True, code=0):
    del did[:], ran[:]
    states = [mark, False]
    restore.second_mark_there = lambda *a: states.pop(0)
    restore.holds_mark = lambda *a: True
    restore.checksums = lambda *a: (SUMS, ["a"])
    restore.time_script = lambda g, template, stack, baseline, command, stdin, origin, m: (
        ran.append((command, stdin, stack["tree"])) or {"exit": code, "restore_seconds": 1.0})
    box = Box(healthy)
    armed_ = {"stack": STACK, "baseline": {}, "archive": "k-1.gz", "archive_bytes": 1000, "archive_path": "/srv/b/k-1.gz",
              "origin": "https://app.test", "first_mark": "m"}
    return restore.after(box, dict(CONF, restore={"phase": phase, "gib": 1}), armed_), box


said, box = second()
check("keycloak's script is answered as its CI answers it, from the tree with its .env",
      ran, [(["./keycloak-restore-database.sh"], "k-1.gz\nDESTROY\n", "/opt/pl/template")])
check("the stack is left 90 s before the script", ("sleep", 90) in did, True)
check("the proof is taken after", (said["after"], said["indexes"], said["second_mark_gone"], said["answer_holds"]), (SUMS, ["a"], True, True))
check("an ordinary restore does not touch the archive", [c for c in box.ran if "truncate" in c], [])
_, box = second("negative", code=1)
check("the negative control cuts the archive to half", [c[3:] for c in box.ran if "truncate" in c], [["truncate", "-s", "500", "/srv/b/k-1.gz"]])
check("a stack that did not come back runs no script", (second(healthy=False)[0].get("reason") is not None, ran), (True, []))
check("nor does a database that is not the empty one", (second(mark=None)[0].get("reason") is not None, ran), (True, []))
for k, v in real.items():
    setattr(restore, k, v)
os.sync = synced

# --- the script and its clocks -----------------------------------------------
script = put("s/x.sh", "#!/bin/sh\nread name\necho \"--> Restoring database from $name...\"\necho '    Restore completed.'\necho 'login only-in-the-env-file'\n")
os.chmod(script, 0o755)


put("s/.env", "KEYCLOAK_ADMIN_PASSWORD=only-in-the-env-file\n")
said_lines = []


class Clocked(Box):
    """The application stops and comes back."""
    look = 0
    env_file = staticmethod(guest.env_file)
    scrub = staticmethod(guest.scrub)

    def emit(self, event, **facts):
        said_lines.append(facts.get("line", ""))

    def containers(self, project):
        self.look += 1
        state = "exited" if self.look == 1 else "running"
        return [{"id": "1", "service": "keycloak", "state": state, "health": ""}]

    def judge(self, found, baseline, ignore):
        return [c for c in found if c["state"] != "running"]


now = [0.0]


class Fast(Still):
    def sleep(self, seconds):
        now[0] += 10
        real["time"].sleep(0.02)


restore.time, restore.holds_mark = Fast(), lambda *a: True
out = restore.time_script(Clocked(), "keycloak", dict(STACK, tree=os.path.dirname(script)), {}, ["./x.sh"], "a.gz\n",
                          "https://app.test", "m", clock=lambda: now[0])
check("the exit, and the load between the script's own two lines", (out["exit"], out["load_seconds"] is not None), (0, True))
check("healthy is stamped where the 30 s began, after the restart", out["healthy_seconds"], 10.0)
check("a value only the template's .env holds does not reach a log event",
      ([l for l in said_lines if "only-in-the-env-file" in l], "login <redacted>" in said_lines), ([], True))
restore.time, restore.holds_mark = real["time"], real["holds_mark"]


class Loop(Box):
    def __init__(self, text):
        Box.__init__(self)
        self.text = text

    def run(self, command, timeout=600, **more):
        return 0, self.text


for name, start, end in (("wordpress", "Starting database backup to", "Database backup OK:"), ("keycloak", "Starting backup to", "Backup OK:")):
    log = ("2026-01-01T00:00:00.000000000Z [x] %s /srv/a.gz\n2026-01-01T00:01:30.500000000Z [x] %s /srv/a.gz (42 bytes)\n"
           "2026-01-01T00:01:31.000000000Z [x] Starting data backup to /srv/d.tar.gz\n"
           "2026-01-01T00:02:00.000000000Z [x] Data backup OK: /srv/d.tar.gz (9 bytes)\n") % (start, end)
    check("the database backup's time, path and bytes from the loop's lines: " + name, restore.backup_lines(log), (90.5, "/srv/a.gz", 42))
check("a backup still running has none", restore.backup_lines("2026-01-01T00:00:00Z [x] Starting backup to /srv/a.gz\n"), None)

# --- HTTPS only to this machine ----------------------------------------------
check("only a loopback name is sent anything", [restore.own(u) for u in ("https://127.0.0.1/x", "https://192.0.2.1/x", "https:///x")],
      [True, False, False])
asked = []
opened, restore.urllib.request.urlopen = restore.urllib.request.urlopen, lambda *a, **k: asked.append(1)
check("so no password leaves for another address", (restore.https("https://192.0.2.1/", {"password": "p"}), asked), ((0, ""), []))
restore.urllib.request.urlopen = opened

# --- the generator -----------------------------------------------------------
check("64 phrases of 64 characters, the same every time",
      (len(restore.phrases()), {len(p) for p in restore.phrases()}, restore.phrases() == restore.phrases()), (64, {64}, True))
for engine in ("postgres", "mariadb"):
    first, again = restore.inserts(engine, 1, 2), restore.inserts(engine, 3, 2)
    check("no random function, and the next part begins where the first ended: " + engine,
          (any(w in s.lower() for s in first for w in ("random(", "rand(", "gen_random", "uuid")),
           "1500" in first[0], "1501" in again[0]), (False, True, True))

# --- the host: one unit ------------------------------------------------------
WALL = '{"nftables": [{"set": {"name": "%s", "elem": ["a"]}}]}'
lives, life, dropped = [], [], []


class Guestless:
    def __init__(self, directory, logs, boot, ports):
        self.logs, self.boot, self.stopped = logs, boot, False
        life.append(("boot", boot))

    def power_cut(self):
        life.append(("power cut", self.boot))

    def alive(self):
        return False

    def end(self, seconds=30):
        life.append(("end", self.boot, seconds))
        self.stopped = bool(lives[2]) and self.boot == 1
        with open(os.path.join(self.logs, "wall.%d.json" % self.boot), "w", encoding="utf-8") as f:
            f.write(WALL % ("at_start", "at_end")[self.boot - 1])


class Ears:
    ports = [1, 2]

    def control(self, *a):
        pass

    def others(self):
        return True, []

    def close(self):
        pass


put("tree/tests/dr-drill.sh", "")
put("tree/keycloak-restore-database.sh", "x\n")


class NoImage:
    """subprocess, without the one program this machine may not have."""

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def run(self, *a, **k):
        return None


pl.Guest, pl.Ear, pl.probes, pl.say, pl.subprocess = Guestless, Ears, lambda: ["a"], lambda text: None, NoImage()
pl.make_input, pl.pulls_of, pl.source = lambda *a, **k: None, lambda tree: [], lambda t, r: os.path.join(tmp, "tree")
limits = []


def follow(g, deadline, *a, **k):
    limits.append(deadline - real["time"].monotonic())
    return lives[g.boot - 1]


pl.follow = follow
mod = load("restore")
mod.drop_cache = lambda paths: dropped.append([os.path.basename(p) for p in paths]) or lives[3]
pl.restore = lambda: mod
job = dict(JOB, need=50)


def unit(kind="restore", stuck=False, cold=True, **more):
    armed_ = {"baseline": {}, "marks": {}, "answered": [], **(ARMED if kind == "restore" else {})}
    lives[:] = [{"armed": (1.0, armed_)}, {"report": (2.0, dict(GOOD, answered=[], healthy=True, http=True, markers={}))},
                stuck, cold]
    del life[:], limits[:], dropped[:]
    shutil.rmtree(os.path.join(pl.STATE, "logs"), ignore_errors=True)
    return pl.one_unit(kind, "keycloak", "v1.0.0", 50 if kind == "restore" else 35, None, **more)


r = unit(job=job)
check("a restore unit is never cut, and shuts down in its own time",
      life, [("boot", 1), ("end", 1, 600), ("boot", 2), ("end", 2, 120)])
check("the disk and the image under it are dropped between the boots", dropped, [["disk.qcow2", "guest.img"]])
check("its second boot may take what the limit leaves", limits[1] > 2400, True)
check("it is measured and restored", (r["result"], r["outcome"], r["script_sha256"] != "", r["phase"], r["commit"]),
      ("measured", "restored", True, "restore", SHA))
check("a record names no place of this machine", [w for w in (tmp, os.path.expanduser("~")) if w in json.dumps(r)], [])
check("and has every field of the table", [k for k in restore.FIELDS if r.get(k) in (None, "")], [])
r = unit("template")
check("the power-loss unit is what it was: cut, and its usual wait",
      (life, dropped, limits[1] <= 1500, "outcome" in r), ([("boot", 1), ("power cut", 1), ("end", 1, 30), ("boot", 2), ("end", 2, 120)], [], True, False))
r = unit(job=job, stuck=True)
check("a guest that did not shut down cleanly is not measured", (r["result"], "cleanly" in r["reason"], len(dropped)), ("not_measured", True, 0))
r = unit(job=job, cold=False)
check("nor is one whose cache could not be dropped", (r["result"], "page cache" in r["reason"], ("boot", 2) in life), ("not_measured", True, False))
shutil.copytree(here, os.path.join(tmp, "drill"), ignore=shutil.ignore_patterns("__pycache__"))
pl.HERE, was = os.path.join(tmp, "drill"), pl.HERE
hashes = [pl.harness()]
for name in ("restore.py", "restore-queue.tsv"):
    with open(os.path.join(tmp, "drill", name), "a", encoding="utf-8") as f:
        f.write("# x\n")
    hashes.append(pl.harness())
pl.HERE = was
check("the drill's version covers the measurement and its queue", len(set(hashes)), 3)

# --- the host: when a restore unit is chosen ---------------------------------
picked = []
pl.release_of, pl.cost, pl.bring_forward, pl.gates = lambda t: "v1.0.0", lambda t, r: 0, lambda: False, lambda: ""
pl.bench_busy = lambda: ""
mod.pick = lambda *a, **k: picked.append(1) or (("empty",), None)
mod.commit_of = lambda t, r: SHA


def turn(left, asked):
    del picked[:]
    pl.pick = lambda *a, **k: left
    if asked is None:
        os.environ.pop("PL_RESTORE", None)
    else:
        os.environ["PL_RESTORE"] = asked
    pl.units()
    return len(picked)


check("on unless it is set to 0", [turn(("empty",), v) for v in (None, "0", "1")], [1, 0, 1])
check("and only when no power-loss unit is left", [turn(c, None) for c in (("wait", "pulls"), ("stop", "why"))], [0, 0])
os.environ.pop("PL_RESTORE", None)
ran_, was = [], pl.run
pl.run = lambda: ran_.append(1) or 0
for name, value, want in (("a restore unit cannot be named", "restore keycloak", (2, 0, 1)),
                          ("another unit still can", "template keycloak", (0, 1, 0))):
    del ran_[:]
    os.environ["PL_ONLY"] = value
    handler = signal.getsignal(signal.SIGTERM)
    with contextlib.redirect_stderr(io.StringIO()) as err:
        code = pl.main(["run"])
    signal.signal(signal.SIGTERM, handler)
    check(name, (code, len(ran_), err.getvalue().count("\n")), want)
del os.environ["PL_ONLY"]
pl.run = was

# the summary of the whole drill keeps the two apart
pl.records = lambda directory=None: [dict(full[0], harness=pl.harness(), result="measured", unit="u1")]
with contextlib.redirect_stdout(io.StringIO()) as out_:
    pl.summary()
check("pl.py summary prints restore units on their own lines",
      ("u1 " in out_.getvalue(), "restore time (docs/restore-time.md)" in out_.getvalue()), (False, True))

print("%d checks passed" % checks)
PY

python3 -B "$TMP/cases.py" "$ROOT/scripts/power-loss" "$TMP/real"

# Each of these breaks one rule in a copy of the drill, and the cases have to
# fail on it.
cat >"$TMP/plants.py" <<'PY'
import concurrent.futures, os, shutil, subprocess, sys

ROOT, TMP = sys.argv[1], sys.argv[2]
R, P, G, Q = "restore.py", "pl.py", "guest.py", "restore-queue.tsv"
PLANTS = [
    (P, ', "restore.py", "restore-queue.tsv"):', "):", "a changed measurement that keeps the drill's version"),
    (Q, "negative\tkeycloak\t1\t1\n", "", "a queue with a negative control left out"),
    (R, "        if finished(here, phase):\n", "        if False:\n", "a finished unit run again"),
    (R, "        return bool(real)\n", '        return any(r.get("outcome") == "restored" for r in real)\n', "a failed repeat replaced"),
    (R, "or len(real) >= TRIES", "or len(real) >= 99", "a control tried for ever"),
    (R, 'r.get("kind") == "restore" and r.get("harness") == made_with', 'r.get("kind") == "restore"',
     "another version's records counted"),
    (R, 'any(r.get("control_ok") is False for r in here)', "False", "a queue that goes on after a control was accepted"),
    (R, 'if any(r.get("limit_hit") for r in probes):', "if False:", "a probe out of time ignored"),
    (R, "return LARGE if done >= set(APPS) else None", "return LARGE", "a size decided before the probes"),
    (R, "        return dict(out, outcome=\"not_measured\", result=\"not_measured\", reason=str(report",
     "        return dict(out, outcome=\"restore_failed\", result=\"not_measured\", reason=str(report",
     "a guest that could not begin taken for a failed restore"),
    (R, 'wrong = ["the script exited %d" % code]', "wrong = []", "a failed script taken for a restore"),
    (R, "if before is None or after != before:", "if before is None:", "a wrong checksum passed"),
    (R, 'or report.get("indexes") != armed.get("indexes")', "", "a missing index passed"),
    (R, 'if report.get("second_mark_gone") is not True:', "if False:", "a second mark still there passed"),
    (R, 'if report.get("answer_holds") is not True or out["answer_seconds"] is None:', 'if out["answer_seconds"] is None:',
     "a wrong answer passed"),
    (R, 'if out["healthy_seconds"] is None:\n            wrong', 'if False:\n            wrong', "a stack that never came back passed"),
    (R, ' and report.get("second_mark_gone") is False\n', "\n", "a control that replaced the database flagged"),
    (R, 'if rec["outcome"] != "restored":', "if False:", "times kept of a restore that failed"),
    (R, "        reason = reason.replace(path, word)\n", "        pass\n", "a home path in a record"),
    (R, 'return rec.get("outcome") == "restored" and all(', 'return rec.get("outcome") == "restored" or all(',
     "a record with a field missing counted"),
    (R, "return 5 * (high - low) > median", "return 5 * (high - low) >= median", "the unsteady edge moved"),
    (R, "tenths = sorted(int(round(v * 10)) for v in values)", "tenths = sorted(values)", "the edge left to floats"),
    (R, "return apart and 5 * abs(a[0] - b[0]) > max(a[0], b[0])", "return 5 * abs(a[0] - b[0]) > max(a[0], b[0])",
     "overlapping cells told apart"),
    (R, "return 5 * (spread([slow])[0] - high) > median", "return spread([slow])[0] > high", "noise taken for the difference"),
    (R, '    if not any(r.get("control_ok") is True for r in of(ours, "negative", template)):\n', "    if False:\n",
     "times used with no negative control"),
    (R, '    if len(good) == REPEATS and sorted(r["repeat"] for r in good) == list(range(1, REPEATS + 1)):\n', "    if good:\n",
     "a cell of fewer than three printed"),
    (R, "    if unsteady(values):\n", "    if False:\n", "a single figure for an unsteady cell"),
    (R, '    g.run(["systemctl", "poweroff"])\n', '    g.run(["systemctl", "poweroff", "--force", "--force"])\n',
     "a disk not shut down cleanly"),
    (R, "if checksums(g, container, app[\"engine\"])[0] == before or ", "if ",
     "a proof that need not fail on the empty database"),
    (R, "if bytes_ < COMPRESSIBLE * reached:", "if False:", "compressible data used"),
    (R, '    env = dict(env, **(app["slow"] if job["phase"] == "slow" else {}))\n', "    env = dict(env)\n",
     "a difference control that changes nothing"),
    (R, "    time.sleep(IDLE_SECONDS)\n", "", "a restore timed while the stack is still starting"),
    (R, "                healthy = since\n", "                healthy = now\n", "healthy stamped 30 s late"),
    (R, '    if not own(url):\n        return 0, ""\n', "", "a password sent to another machine"),
    (P, "            if job:\n                cut = True", "            if False:\n                cut = True",
     "a restore unit cut like a power-loss one"),
    (P, "        if job and first.stopped:\n", "        if False:\n", "a killed guest measured"),
    (P, "        if job and not restore().drop_cache(", "        if job and False and restore().drop_cache(", "a warm restore measured"),
    (P, "limit = deadline if job else min(", "limit = min(", "the power-loss wait cutting a long restore"),
    (P, 'choice[0] == "empty" and os.environ.get("PL_RESTORE") != "0"', 'os.environ.get("PL_RESTORE") != "0"',
     "restore units ahead of the drill's"),
    (P, 'os.environ.get("PL_RESTORE") != "0"', "True", "PL_RESTORE=0 ignored"),
    (P, 'os.environ.get("PL_RESTORE") != "0"', 'os.environ.get("PL_RESTORE") == "1"', "a queue that waits for a hand on the machine"),
    (P, '.split()[:1] == ["restore"]:', '.split()[:1] == ["never"]:', "a restore unit named by PL_ONLY and cut"),
    (R, '    if report.get("reason"):\n        return', '    if report.get("reason") and job["phase"] != "negative":\n        return',
     "a control judged on a stack that did not come back"),
    (R, '    if type(code) is not int:\n        return', '    if type(code) is not int and job["phase"] != "negative":\n        return',
     "a control judged with no exit"),
    (R, '    code = report.get("exit")\n', '    code = report.get("exit")\n    if job["phase"] == "negative":\n'
     '        return dict(out, outcome="restore_failed", result="measured",\n'
     '                    control_ok=type(code) is int and code != 0 and report.get("second_mark_gone") is False)\n',
     "the old order: the control judged before what was not measured"),
    (R, 'g.scrub(line, hide)','g.scrub(line, stack["env"])', "a secret of the .env in a log event"),
    (P, '        if r.get("kind") == "restore":\n            continue', '        if False:\n            continue',
     "restore records in the drill's table"),
]


def plant(n, name, old, new, what):
    where = os.path.join(TMP, "plant%d" % n)
    source = os.path.join(where, "source")
    shutil.copytree(os.path.join(ROOT, "scripts", "power-loss"), source, ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(source, name), encoding="utf-8") as f:
        text = f.read()
    if text.count(old) != 1:
        return "%s: what it breaks is in %s %d times, not once" % (what, name, text.count(old))
    with open(os.path.join(source, name), "w", encoding="utf-8") as f:
        f.write(text.replace(old, new))
    done = subprocess.run([sys.executable, "-B", os.path.join(TMP, "cases.py"), source, os.path.join(where, "run")],
                          capture_output=True, text=True, timeout=300)
    shutil.rmtree(where, ignore_errors=True)
    if done.returncode == 0 or "FAIL " not in done.stderr:
        return "%s: not caught (%s)" % (what, done.stderr.strip()[-300:] or "the cases passed")
    return ""


with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, os.cpu_count() or 2)) as pool:
    missed = list(pool.map(lambda p: plant(p[0], *p[1]), enumerate(PLANTS)))
for (_, _, _, what), why in zip(PLANTS, missed):
    print("  %s: %s" % ("MISSED" if why else "caught", what))
if any(missed):
    sys.exit("FAIL\n  " + "\n  ".join(m for m in missed if m))
print("%d planted violations caught" % len(PLANTS))
PY
python3 -B "$TMP/plants.py" "$ROOT" "$TMP"
