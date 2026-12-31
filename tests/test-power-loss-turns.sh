#!/usr/bin/env bash
# Whose turn the machine is. The benchmark's runner asks its queue at :05 of
# every hour and skips the hour when its lock is held. So the power-loss drill
# holds that lock for one unit at a time, asks the benchmark's queue before each
# one, starts none that is not expected to be over before :05, and stops one
# that is about to outlive that. Real locks and processes, a clock the test
# moves, and a unit or a guest that only takes time.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/power-loss-turns.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

PL_STATE="$TMP/state" ASB_STATE="$TMP/asb" XDG_CONFIG_HOME="$TMP/config" PL_QUEUE="$TMP/queue.tsv" PL_RESTORE=0 \
  GATE_POWER=ac GATE_GUESTS="" GATE_DISK_GIB=500 GATE_MEM_GIB=64 GATE_KVM=yes GATE_WALL=yes GATE_NET=up GUEST_MEM_GIB=5 \
  python3 -B - "$ROOT/scripts/power-loss" "$TMP" <<'PY'
import importlib.util, itertools, json, os, shutil, subprocess, sys, time

here, tmp = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location("pl", os.path.join(here, "pl.py"))
pl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pl)
pl.HOME = os.path.join(tmp, "home")  # nobody's own settings, so nothing brings a checkout forward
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


def free():
    f = pl.lock(pl.bench_lock())
    if f:
        f.close()
    return f is not None


HOUR = 1_800_000_000 // 3600 * 3600


def at(minute, hour=0):
    return HOUR + hour * 3600 + minute * 60


# --- the rule ----------------------------------------------------------------
check("no benchmark here: nothing to keep free for", pl.fits(600, at(4)), True)
UNIT = "[Service]\nExecStart=%s/bench/local/linux/run.sh\n" % tmp
put("config/systemd/user/asb-night.service", UNIT)
for minute, limit, fit in ((7, 50, True), (12, 50, True), (13, 50, False), (27, 35, True), (28, 35, False),
                           (4, 1, False), (5, 1, False), (6, 35, True), (59, 1, True), (59, 35, False)):
    check("at :%02d a unit of up to %d minutes" % (minute, limit), pl.fits(limit, at(minute)), fit)
check("every limit on the queue is over in time when started at :09",
      [t for t, m in pl.queue(os.path.join(here, "queue.tsv")) if not pl.fits(m, at(9))], [])
with open(os.path.join(here, "fleet-power-loss.timer"), encoding="utf-8") as f:
    check("the timer looks after the benchmark has", "OnCalendar=*-*-* *:07/10:00 UTC" in f.read(), True)


# --- the turns ---------------------------------------------------------------
class Clock:
    """The time module, with a wall clock the test moves."""

    def __init__(self):
        self.now, self.pauses = at(7), []

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def gmtime(self, at=None):  # a unit is named by the second it began
        return time.gmtime(self.now if at is None else at)

    def sleep(self, seconds):
        self.pauses.append(free())


clock, started, during, number = Clock(), [], [], itertools.count(1)
takes = 9


def one_unit(kind, template, release, minutes, *window):
    started.append((kind if kind != "template" else template, int(clock.now - HOUR) // 60))
    during.append(free())
    clock.now += takes * 60
    return {"unit": "u%03d" % next(number), "kind": kind, "template": template, "release": release,
            "harness": pl.harness(), "result": "measured", "control_ok": True}


real_records, real_one_unit, real_expected = pl.records, pl.one_unit, getattr(pl, "expected", None)
# Up to the last part, every unit is one nothing is known of: it needs its whole limit.
pl.expected = lambda recs, cut, kind, template, limit: limit
pl.time, pl.one_unit, pl.release_of, pl.cost, pl.say = clock, one_unit, lambda t: "v1.0.0", lambda t, r: 0, lambda text: None
put("queue.tsv", "wordpress\t35\nnextcloud\t50\ngitea\t35\nghost\t35\n")
put("bench/local/linux/night.py", "import sys\nprint(open(sys.argv[2]).read().strip())\n")
theirs = put("bench/local/linux/queue.tsv", "empty\n")


def turn(minute, hour=0):
    del started[:], during[:], clock.pauses[:]
    clock.now = at(minute, hour)
    code = pl.run()
    return code, list(started)


check("units follow each other while each is over before :05",
      turn(7), (0, [("control-norestart", 7), ("control-lost", 16), ("control-sqlite", 25)]))
check("the benchmark's lock is held during every unit", during, [False, False, False])
check("and is free between any two", clock.pauses, [True, True, True])
check("and after the run", free(), True)
check("near the hour nothing starts", turn(40), (0, []))
check("a unit of 50 minutes is passed over once it cannot end in time", turn(13, 1), (0, [("control-fsync", 73), ("wordpress", 82)]))
check("and starts when the hour is young", turn(7, 2), (0, [("nextcloud", 127), ("gitea", 136), ("ghost", 145)]))

pl.records = lambda directory=None: []  # everything is to be done again
turn_one = one_unit


def filling(kind, template, release, minutes, *window):
    put("bench/local/linux/queue.tsv", "run sandbox model lock 30 1\n")
    return turn_one(kind, template, release, minutes)


pl.one_unit = filling
check("the benchmark gets a line while a unit runs: no next one", turn(7, 3), (0, [("control-norestart", 187)]))
check("and none while it has one", turn(7, 4), (0, []))
put("bench/local/linux/queue.tsv", "empty\n")
pl.one_unit = turn_one

import fcntl

with open(pl.bench_lock(), "a", encoding="utf-8") as held:
    fcntl.flock(held, fcntl.LOCK_EX)
    check("the benchmark is running: nothing starts", turn(7, 5), (0, []))


def slow_download(template, release):
    check("the benchmark's lock is free while this decides what is next", free(), True)
    clock.now += 30 * 60
    return 0


pl.cost = slow_download
check("deciding took the time the unit had: it does not start", turn(7, 6), (0, []))
check("and the lock is let go", free(), True)
pl.cost = lambda t, r: 0

mine = pl.lock(pl.own_lock())
check("one start of this drill at a time", turn(7, 7), (0, []))
mine.close()

os.unlink(os.path.join(tmp, "config", "systemd", "user", "asb-night.service"))
pl.records = lambda directory=None: [
    {"kind": k, "harness": pl.harness(), "result": "measured", "control_ok": True} for k in pl.CONTROLS]
os.environ["PL_ONLY"] = "template nextcloud"
check("with no benchmark installed the hour does not matter", turn(58, 8), (0, [("nextcloud", 538)]))

# --- a wall not shown to stand -----------------------------------------------
del os.environ["PL_ONLY"]
kept = os.path.join(pl.STATE, "records")
shutil.rmtree(kept)
pl.records = real_records


def leaking(kind, template, release, minutes, *window):
    return dict(turn_one(kind, template, release, minutes), result="not_measured", wall_open=True)


pl.one_unit = leaking
check("a unit that did not show the wall ends the run", turn(7, 9), (1, [("control-norestart", 547)]))
pl.one_unit = turn_one
check("and the next start begins nothing", turn(17, 9), (1, []))
with open(os.path.join(pl.STATE, "status.json"), encoding="utf-8") as f:
    said = json.load(f)["said"]
check("status.json says why", (said.startswith("stop: unit "), "wall" in said), (True, True))
os.environ["PL_ONLY"] = "template nextcloud"
check("nor does a start asked for one unit begin it", turn(27, 9), (1, []))
del os.environ["PL_ONLY"]
(record,) = os.listdir(kept)
os.rename(os.path.join(kept, record), os.path.join(kept, record[:-len(".json")] + ".looked-at"))
code, units = turn(7, 10)
check("looked at and renamed, the queue goes on", (code, len(units)), (0, 8))

# --- what a unit is let in on ------------------------------------------------
# The benchmark is installed again, and units have records behind them.
if real_expected:
    pl.expected = real_expected
else:
    del pl.expected
put("config/systemd/user/asb-night.service", UNIT)
put("queue.tsv", "nextcloud\t50\n")
release = "v1.0.0"
pl.release_of = lambda t: release
takes = 4


def history(*templates):
    """Start over: both controls in, and these measured units of an earlier release."""
    shutil.rmtree(kept, ignore_errors=True)
    if os.path.exists(os.path.join(pl.STATE, "cut.json")):
        os.unlink(os.path.join(pl.STATE, "cut.json"))
    docs = [{"kind": k, "template": "wordpress", "release": "v1.0.0", "control_ok": True, "minutes": 7} for k in pl.CONTROLS]
    docs += [{"kind": "template", "template": t, "release": "v0.9.0", "minutes": m} for t, m in templates]
    for n, doc in enumerate(docs):
        put(os.path.join(kept, "h%d.json" % n), json.dumps(dict(doc, result="measured", harness=pl.harness(), unit="h%d" % n)))


history(("nextcloud", 4))
check("measured at 4 minutes, it starts a quarter of an hour before the benchmark asks", turn(50, 11), (0, [("nextcloud", 710)]))
history()
check("nothing measured of any template: it needs its whole limit", turn(50, 12), (0, []))

# --- a unit the window cuts --------------------------------------------------
# The drill's own one_unit, with a guest that says what it is given and then
# only runs: a real process group, as the wall and QEMU inside it are.
WALL = '{"nftables": [{"set": {"name": "%s", "elem": %s}}]}'
lives, tried, guests, journal = [], [], [], []
real_sleep = time.sleep


class Stuck(pl.Guest):
    def __init__(self, directory, logs, boot, ports):
        self.directory, self.logs, self.boot = directory, logs, boot
        self.report = os.path.join(directory, "report.%d" % boot)
        self.pidfile = os.path.join(directory, "qemu.pid")
        if os.path.exists(self.pidfile):
            os.unlink(self.pidfile)
        with open(self.report, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(event) + "\n" for event in lives[boot - 1]))
        with open(os.path.join(directory, "wall.json"), "w", encoding="utf-8") as f:
            f.write(WALL % (("at_start", "at_end")[boot - 1], json.dumps(tried)))
        self.process = subprocess.Popen(["bash", "-c", "sleep 600 & echo $! >pid && mv pid qemu.pid; wait"],
                                        cwd=directory, start_new_session=True, stderr=subprocess.DEVNULL)
        while not os.path.exists(self.pidfile):
            real_sleep(0.01)
        self.reader = type("R", (), {"join": lambda self, t: None})()
        self.started, self.stopped, self._offset, self._partial = clock.now, False, 0, b""
        guests.append(self.process)

    def events(self):
        clock.now += 60  # a minute passes each time the host looks
        return super().events()


class Ears:
    ports = [1, 2]

    def control(self, token, when):
        pass

    def others(self):
        return True, []

    def close(self):
        pass


class Shell:
    """subprocess, without the one program this machine may not have."""

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def run(self, command, *args, **more):
        return None if command[0] == "qemu-img" else subprocess.run(command, *args, **more)


def sleep(seconds):
    real_sleep(0.01)
    clock.now += seconds


def gone(process):
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return True
    return False


def records_dir():
    return sorted(os.listdir(kept))


def status_json():
    with open(os.path.join(pl.STATE, "status.json"), encoding="utf-8") as f:
        return json.load(f)


put("drilled/tests/dr-drill.sh", "")
pl.source = lambda template, release: os.path.join(tmp, "drilled")
pl.make_input, pl.pulls_of, pl.probes, pl.say = lambda *a, **k: None, lambda tree: [], lambda: ["a"], journal.append
pl.Guest, pl.Ear, pl.subprocess, pl.one_unit, pl.LOW_DISK = Stuck, Ears, Shell(), real_one_unit, 0
clock.sleep = sleep
os.environ["PL_CACHE"] = "0"
BOOTED = {"event": "booted"}
ARMED = {"event": "armed", "baseline": {}, "marks": {}}

history(("nextcloud", 4))
lives[:], tried[:], before = [[BOOTED], []], ["a"], records_dir()
code, _ = turn(50, 13)
check("a unit that outlives what it was let in on is stopped at :02", (code, len(guests), at(2, 14) <= clock.now <= at(4, 14)), (0, 1, True))
check("it leaves no record and no half-written one", records_dir(), before)
check("no process of its machine", [gone(p) for p in guests], [True])
check("and none of its machine's files", os.path.exists(os.path.join(pl.STATE, "guest")), False)
said = status_json()["said"]
check("status.json says which, for how long and why",
      (said.startswith("cut: template nextcloud v1.0.0 was stopped after "), 700 <= int(said.split(" after ")[1].split()[0]) <= 900,
       "benchmark" in said and ":05" in said, status_json().get("cut") == said), (True, True, True, True))
check("and so does the journal", [line for line in journal if line.startswith("cut: ")], [said])
check("the benchmark's lock is free", free(), True)

del guests[:]
check("the next start does not let it in on the estimate again", (turn(50, 14), guests), ((0, []), []))
code, _ = turn(12, 15)  # 53 minutes before the ask: the latest a whole limit of 50 is let in
new = [n for n in records_dir() if n not in before]
with open(os.path.join(kept, new[0]), encoding="utf-8") as f:
    rec = json.load(f)
check("with its whole limit the window does not stop it: its own limit does, and that is recorded",
      (code, len(new), rec["reason"], "cut" in rec, len([line for line in journal if line.startswith("cut: ")])),
      (0, 1, "before the power cut: stopped at its limit", False, 1))
check("nothing of it runs either", [gone(p) for p in guests], [True])

pl.one_unit = turn_one
turn(7, 16)
release = "v1.1.0"
check("once it has been measured again, the estimate counts again", turn(50, 17), (0, [("nextcloud", 1070)]))

pl.one_unit, release = real_one_unit, "v1.0.0"
history(("nextcloud", 4))
del guests[:]
lives[:], before = [[BOOTED, ARMED], [BOOTED]], records_dir()
code, _ = turn(50, 18)
check("stopped after the power cut, it leaves no record either",
      (code, records_dir() == before, [gone(p) for p in guests], status_json()["said"].startswith("cut: ")), (0, True, [True, True], True))

history(("nextcloud", 4))
del guests[:]
lives[:], tried[:], before = [[BOOTED], []], [], records_dir()
code, _ = turn(50, 19)
new = [n for n in records_dir() if n not in before]
with open(os.path.join(kept, new[0]), encoding="utf-8") as f:
    rec = json.load(f)
check("one stopped without having shown the wall keeps its record, and the queue stops",
      (code, len(new), rec.get("wall_open"), status_json()["said"].startswith("stop: ")), (1, 1, True, True))

print("%d checks passed" % checks)
PY
