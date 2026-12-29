#!/usr/bin/env bash
# Whose turn the machine is. The benchmark's runner asks its queue at :05 of
# every hour and skips the hour when its lock is held. So the power-loss drill
# holds that lock for one unit at a time, asks the benchmark's queue before each
# one, and starts none that could still be running at :05. Real locks, a clock
# the test moves, and a unit that only takes time.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/power-loss-turns.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

PL_STATE="$TMP/state" ASB_STATE="$TMP/asb" XDG_CONFIG_HOME="$TMP/config" PL_QUEUE="$TMP/queue.tsv" \
  GATE_POWER=ac GATE_GUESTS="" GATE_DISK_GIB=500 GATE_MEM_GIB=64 GATE_KVM=yes GATE_WALL=yes GATE_NET=up GUEST_MEM_GIB=5 \
  python3 -B - "$ROOT/scripts/power-loss" "$TMP" <<'PY'
import importlib.util, itertools, json, os, shutil, sys, time

here, tmp = sys.argv[1], sys.argv[2]
spec = importlib.util.spec_from_file_location("pl", os.path.join(here, "pl.py"))
pl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pl)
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

    def sleep(self, seconds):
        self.pauses.append(free())


clock, started, during, number = Clock(), [], [], itertools.count(1)
takes = 9


def one_unit(kind, template, release, minutes):
    started.append((kind if kind != "template" else template, int(clock.now - HOUR) // 60))
    during.append(free())
    clock.now += takes * 60
    return {"unit": "u%03d" % next(number), "kind": kind, "template": template, "release": release,
            "harness": pl.harness(), "result": "measured", "control_ok": True}


real_records = pl.records
pl.time, pl.one_unit, pl.release_of, pl.cost, pl.say = clock, one_unit, lambda t: "v1.0.0", lambda t, r: 0, lambda text: None
put("queue.tsv", "wordpress\t35\ngitea\t35\nnextcloud\t50\nghost\t35\n")
put("bench/local/linux/night.py", "import sys\nprint(open(sys.argv[2]).read().strip())\n")
theirs = put("bench/local/linux/queue.tsv", "empty\n")


def turn(minute, hour=0):
    del started[:], during[:], clock.pauses[:]
    clock.now = at(minute, hour)
    code = pl.run()
    return code, list(started)


check("units follow each other while each is over before :05",
      turn(7), (0, [("control-norestart", 7), ("control-lost", 16), ("wordpress", 25)]))
check("the benchmark's lock is held during every unit", during, [False, False, False])
check("and is free between any two", clock.pauses, [True, True, True])
check("and after the run", free(), True)
check("near the hour nothing starts", turn(40), (0, []))
check("a unit of 50 minutes is passed over once it cannot end in time", turn(13, 1), (0, [("gitea", 73), ("ghost", 82)]))
check("and starts when the hour is young", turn(7, 2), (0, [("nextcloud", 127)]))

pl.records = lambda directory=None: []  # everything is to be done again
turn_one = one_unit


def filling(kind, template, release, minutes):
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


def leaking(kind, template, release, minutes):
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
check("looked at and renamed, the queue goes on", (code, len(units)), (0, 6))

print("%d checks passed" % checks)
PY
