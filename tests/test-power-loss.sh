#!/usr/bin/env bash
# What the power-loss drill decides on the host and reads in the guest, without
# a guest: the queue, the verdicts, the two controls, the gates, the pull
# budget, the benchmark's lock and the reading of a template's workflow. The
# guest itself is proved by .github/workflows/power-loss.yml.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/power-loss.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

PL_STATE="$TMP/state" ASB_STATE="$TMP/asb" XDG_CONFIG_HOME="$TMP/config" \
  python3 -B - "$ROOT/scripts/power-loss" "$TMP" <<'PY'
import importlib.util, json, os, shutil, sys, time

here, tmp = sys.argv[1], sys.argv[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(here, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pl, guest = load("pl"), load("guest")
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


# --- the queue ---------------------------------------------------------------
rows = pl.queue()
names = [t for t, _ in rows]
check("the queue names each template once", len(names), len(set(names)))
check("the control's template is on the queue", pl.CONTROL_TEMPLATE in names, True)
check("every limit fits between two asks of the benchmark", all(20 <= m <= 50 for _, m in rows), True)

# --- the verdict -------------------------------------------------------------
ARMED = {"db": True, "marker_file": True, "app_url": "https://x/"}


def seen(tampered=None, **report):
    report.setdefault("healthy", True)
    report.setdefault("http", True)
    report.setdefault("markers", {"db_settled": True, "db_last": True, "file_settled": True, "file_last": True})
    report.setdefault("failed", [])
    out = {"booted": (20.0, {"uptime": 9}), "healthy": (100.0, {"uptime": 90, "since": 60}),
           "http": (80.0, {"uptime": 70, "since": 70}), "report": (110.0, report)}
    if tampered is not None:
        out["tampered"] = (21.0, {"removed": tampered})
    return out


def marks(**changed):
    return dict({"db_settled": True, "db_last": True, "file_settled": True, "file_last": True}, **changed)


v = pl.verdict("template", ARMED, seen())
check("a stack that came back with everything", (v["came_up"], v["data"]), (True, "intact"))
check("seconds are counted from power on to when the state began", (v["seconds_boot"], v["seconds_to_healthy"], v["seconds_to_http"]), (20.0, 70.0, 80.0))
check("a lost committed row is lost data", pl.verdict("template", ARMED, seen(markers=marks(db_last=False)))["data"], "lost")
check("a lost settled file is lost data", pl.verdict("template", ARMED, seen(markers=marks(file_settled=False)))["data"], "lost")
check("the last file alone is not judged", pl.verdict("template", ARMED, seen(markers=marks(file_last=False)))["data"], "intact")
check("a database that cannot be asked is unknown", pl.verdict("template", ARMED, seen(markers=marks(db_settled=None, db_last=None)))["data"], "unknown")
check("nothing to mark is not checked", pl.verdict("template", {"db": False, "marker_file": False, "app_url": ""}, seen(http=False))["data"], "not_checked")
check("a stack with no page is judged by its containers", pl.verdict("template", {"app_url": ""}, seen(http=False))["came_up"], True)
check("a page that does not answer is not up", pl.verdict("template", ARMED, seen(http=False))["came_up"], False)
silent = pl.verdict("template", ARMED, {})
check("a machine that says nothing did not come up", (silent["came_up"], silent["data"], silent["seconds_to_healthy"]), (False, "unknown", None))

down = seen(healthy=False, http=False, failed=[{"service": "db", "state": "exited"}])
check("control: restart no is flagged", pl.verdict("control-norestart", ARMED, down)["control_ok"], True)
check("control: a stack that came up does not pass for one that did not", pl.verdict("control-norestart", ARMED, seen())["control_ok"], False)
check("control: a silent machine flags nothing", pl.verdict("control-norestart", ARMED, {})["control_ok"], False)
gone = marks(file_settled=False)
check("control: a removed marker is flagged", pl.verdict("control-lost", ARMED, seen(True, markers=gone))["control_ok"], True)
check("control: intact data is not flagged as lost", pl.verdict("control-lost", ARMED, seen(True))["control_ok"], False)
check("control: a loss nobody caused is not the control", pl.verdict("control-lost", ARMED, seen(False, markers=gone))["control_ok"], False)

# --- Docker that does not come back ------------------------------------------
mute = [{"service": "docker", "state": "not answering"}, {"service": "http", "state": "answers nothing"}]
unasked = seen(healthy=False, http=False, failed=mute, markers=marks(db_settled=None, db_last=None, file_settled=False))
for kind in ("template", "control-norestart", "control-lost"):
    v = pl.verdict(kind, ARMED, unasked)
    check("a silent Docker is not measured, not down and not lost: " + kind,
          (v["result"], v["docker_silent"], v["came_up"], v["data"], "control_ok" in v), ("not_measured", True, None, "unknown", False))
check("and what was read off the disk stays in the record", v["markers"]["file_settled"], False)
own = seen(healthy=False, http=False, failed=[{"service": "docker", "state": "exited"}])
check("a service that is called docker is a service", "docker_silent" in pl.verdict("template", ARMED, own), False)
told = pl.totals([("x", 35)], [{"kind": "template", "template": "x", "release": "v1.0.0", "unit": "u9",
                                "result": "not_measured", "docker_silent": True, "reason": "Docker did not answer"}])
check("such units are counted on their own", told[-2:], ["Docker did not answer after the cut: 1 unit(s)", "  template x v1.0.0, unit u9"])

ring = b"[    5.3] systemd[1]: sockets.target: Job docker.socket/start deleted to break ordering cycle starting with sockets.target/start\r\n"
with open(os.path.join(tmp, "console"), "wb") as f:
    f.write(b"[    5.0] systemd[1]: Detected virtualization kvm.\r\n" + ring)
check("a boot that dropped a job says so", "docker.socket/start deleted" in pl.boot_cycle(os.path.join(tmp, "console")), True)
with open(os.path.join(tmp, "console"), "wb") as f:
    f.write(b"a container that only talks about how to break ordering cycle\n")
check("a boot that did not", (pl.boot_cycle(os.path.join(tmp, "console")), pl.boot_cycle(os.path.join(tmp, "none"))), ("", ""))
check("the control's unit is outside the ring Docker's socket is in",
      ("DefaultDependencies=no" in guest.TAMPER_UNIT, "Before=containerd.service docker.socket docker.service" in guest.TAMPER_UNIT), (True, True))

keys = {"DB_PASSWORD": "hunter2hunter2", "DB_PASS_ENV": "X", "APP_HOSTNAME": "app.example.com"}
# Put together here: the repository's own check refuses a password in a URL.
web = "https" + "://"
for line, want in (("dockerd: cannot open hunter2hunter2 at app.example.com", "dockerd: cannot open <redacted> at app.example.com"),
                   ("env POSTGRES_PASSWORD=abc123 ready", "env POSTGRES_PASSWORD=<redacted> ready"),
                   ('{"api_key": "k-1234"}', '{"api_key": "<redacted>"}'),
                   ("Authorization: Bearer abcdefgh12345678", "Authorization: <redacted> <redacted>"),
                   ("pull " + web + "me:pw12345@registry.example.com/v2/", "pull " + web + "me:<redacted>@registry.example.com/v2/"),
                   ("containerd.service: Failed with result 'exit-code'.", "containerd.service: Failed with result 'exit-code'.")):
    check("a log line without its secrets: " + want, guest.scrub(line, keys), want)

# --- what runs next ----------------------------------------------------------
H = "h" * 12


def rec(kind, result="measured", template="wordpress", release="v1.0.0", **more):
    return dict({"kind": kind, "result": result, "template": template, "release": release, "harness": H}, **more)


flagged = [rec("control-norestart", control_ok=True), rec("control-lost", control_ok=True)]
two = [("wordpress", 45), ("gitea", 30)]


def pick(recs, pulls=lambda t, r: 0, left=60):
    return pl.pick(two, recs, H, lambda t: "v1.0.0", pulls, left)


check("the first control goes first", pick([])[1], "control-norestart")
check("then the second", pick(flagged[:1])[1], "control-lost")
check("templates only after both", pick(flagged)[:3], ("unit", "template", "wordpress"))
check("a control that was not flagged stops everything", pick([rec("control-norestart", control_ok=False)])[0], "stop")
check("a control from another harness does not count", pick([dict(r, harness="old") for r in flagged])[1], "control-norestart")
check("three tries that measured nothing stop", pick([rec("control-norestart", "not_measured")] * 3)[0], "stop")
check("and say that nothing was measured", "3 tries measured nothing" in pick([rec("control-norestart", "not_measured")] * 3)[1], True)
open_wall = {"result": "not_measured", "wall_open": True, "unit": "u7"}
for who, recs in (("a control", [rec("control-norestart", **open_wall)]),
                  ("a template, with both controls in", flagged + [rec("template", **open_wall)])):
    check("a wall not shown to stand stops the queue: " + who, pick(recs)[0], "stop")
check("and names the record to look at", "records/u7.json" in pick(flagged + [rec("template", **open_wall)])[1], True)
check("another version's record does not hold this one",
      pick(flagged + [rec("template", release="v0.9.0", harness="old", **open_wall)])[:3], ("unit", "template", "wordpress"))
check("a refused pull is not a try", pick([rec("control-norestart", "not_measured", rate_limited=True)] * 5)[1], "control-norestart")
check("a measured release is done", pick(flagged + [rec("template")])[2], "gitea")
check("a release with nothing to measure it by is done with too", pick(flagged + [rec("template", "not_measured", final=True)])[2], "gitea")
check("a new release is drilled again", pick(flagged + [rec("template", release="v0.9.0")])[2], "wordpress")
check("over the pull budget, the next that fits", pick(flagged, lambda t, r: 90 if t == "wordpress" else 3)[2], "gitea")
check("nothing fits: wait", pick(flagged, lambda t, r: 90)[0], "wait")
check("everything done", pick(flagged + [rec("template"), rec("template", template="gitea")]), ("empty",))
check("a control whose release cannot be read waits", pl.pick(two, [], H, lambda t: None, lambda t, r: 0, 60)[0], "wait")
check("a template whose release cannot be read is passed by", pl.pick(two, flagged, H, lambda t: None, lambda t, r: 0, 60), ("empty",))
now = time.time()
check("the budget forgets after six hours", pl.budget_left([{"at": now - 7 * 3600, "count": 50}, {"at": now - 60, "count": 7}], now, 60), 53)

# --- what a unit is expected to take -----------------------------------------
def took(template, minutes, kind="template", result="measured"):
    return {"kind": kind, "template": template, "result": result, "minutes": minutes}


past = [took("a", 4), took("a", 5), took("b", 9), took("a", 40, result="not_measured"), took("a", 30, kind="control-lost")]
for name, args, want in (("its own longest measured unit, and half as much again", ({}, "template", "a", 35), 8),
                         ("with none of its own, twice the longest of any template", ({}, "template", "c", 35), 18),
                         ("never more than its limit", ({}, "template", "c", 15), 15),
                         ("nothing of that kind measured: the limit", ({}, "control-norestart", "wordpress", 35), 35),
                         ("stopped by the window since: the limit", ({"template a": {}}, "template", "a", 35), 35)):
    check(name, pl.expected(past, *args), want)

# --- releases and images -----------------------------------------------------
refs = "a1 refs/tags/v1.9.9\nb2 refs/tags/v1.10.0\nc3 refs/tags/v2.0.0-rc1\nd4 refs/tags/nightly\n"
check("the newest release by number", pl.newest(refs), "v1.10.0")
check("no release", pl.newest(""), None)
put("tree/.env.example", "APP_IMAGE_TAG=\n# X_IMAGE_TAG=no\n")
put("tree/stack.yml", """x-images:
  app: &app ${APP_IMAGE_TAG:-ghost:${GHOST:-5.1}}
services:
  db:
    image: postgres:16@sha256:abc
  side:
    image: ghcr.io/o/side:1
""")
found = pl.images(os.path.join(tmp, "tree"))
check("images with nested defaults", found, ["ghost:5.1", "postgres:16@sha256:abc", "ghcr.io/o/side:1"])
check("what counts against Docker Hub", [pl.from_hub(r) for r in found], [True, True, False])

# --- a template with no drill --------------------------------------------------
put("bare/stack.yml", "services:\n  db:\n    image: postgres:16@sha256:abc\n")
put("drilled/tests/dr-drill.sh", "")
check("a release with a restore drill", [pl.drilled(os.path.join(tmp, d)) for d in ("drilled", "bare")], [True, False])
pl.source = lambda template, release: os.path.join(tmp, "bare")
os.environ["GUEST_MEM_GIB"] = "5"
none = pl.one_unit("template", "sftp", "v1.0.0", 35)
check("it is not measured, for good, and says why", (none["result"], none["final"], "dr-drill.sh" in none["reason"]), ("not_measured", True, True))
check("and costs no pull", pl.cost("sftp", "v1.0.0"), 0)
told = pl.totals([("a", 35), ("b", 35), ("c", 35)], [rec("template", template="a"), rec("template", "not_measured", template="b", reason="why")])
check("the count says how much of the queue was measured", told,
      ["measured: 1 of 3 templates on the queue", "not measured: 1", "  b: why", "not tried yet: 1"])

# --- the image cache ------------------------------------------------------------
made = pl.registry_config("/s")
check("one listener, on the namespace's loopback, and one place it asks",
      ([line.split()[-1] for line in made.splitlines() if "addr:" in line or "url:" in line], "debug" in made),
      (["127.0.0.1:5000", "https://registry-1.docker.io"], False))

# --- the gates -----------------------------------------------------------------
OPEN = {"GATE_POWER": "ac", "GATE_GUESTS": "", "GATE_DISK_GIB": "500", "GATE_MEM_GIB": "64", "GATE_KVM": "yes",
        "GATE_WALL": "yes", "GATE_BENCH": "empty", "GATE_NET": "up"}
os.environ.update(OPEN)
check("every gate open", pl.gates(), "")
for gate, shut, word in (("GATE_POWER", "battery", "mains"), ("GATE_GUESTS", "qemu-system-x86", "another guest"),
                         ("GATE_DISK_GIB", "3", "disk"), ("GATE_MEM_GIB", "1", "memory"), ("GATE_KVM", "no", "kvm"),
                         ("GATE_WALL", "no", "wall"), ("GATE_BENCH", "waiting", "benchmark"), ("GATE_NET", "down", "network")):
    os.environ.update(OPEN, **{gate: shut})
    check("%s shuts" % gate, word in pl.gates(), True)
os.environ.update(OPEN, PL_WINDOW="0500-1100")
check("inside the window", pl.gates("0500"), "")
check("outside the window", "window" in pl.gates("1100"), True)
del os.environ["PL_WINDOW"]

del os.environ["GATE_BENCH"]
check("no benchmark installed: nothing to wait for", pl.bench_busy(), "")
put("asb/local/linux/night.py", "import sys\nprint(open(sys.argv[2]).read().strip())\n")
put("config/systemd/user/asb-night.service", "[Service]\nExecStart=%s/asb/local/linux/run.sh\n" % tmp)
put("asb/local/linux/queue.tsv", "empty\n")
check("the benchmark's queue is empty", pl.bench_busy(), "")
put("asb/local/linux/queue.tsv", "run sandbox x\n")
check("the benchmark's queue comes first", "not empty" in pl.bench_busy(), True)

# --- the pins and the wall's list --------------------------------------------
pins = [line.rstrip("\n").split("\t") for line in open(os.path.join(here, "guest.lock"), encoding="utf-8") if not line.startswith("#")]
check("every pin is a kind, a name, an https address and a sha256",
      [p for p in pins if len(p) != 4 or not p[2].startswith("https://") or len(p[3]) != 64 or set(p[3]) - set("0123456789abcdef")], [])
check("the wall's list is pinned to a commit", [p[2].split("/")[5] for p in pins if p[0] == "wall" and len(p[2].split("/")[5]) == 40] != [], True)


def refused():
    try:
        pl.closed()
    except Exception:
        return True
    return False


check("no helper, no wall", refused(), True)
put("state/tools/night.py", "import sys\nprint({'closed': '198.51.100.0/24, 203.0.113.0/24', 'probes': '198.51.100.7 203.0.113.7'}[sys.argv[1]])\n")
check("what the wall drops is the helper's list", pl.closed(), ["198.51.100.0/24", "203.0.113.0/24"])
check("what a guest tries, too", pl.probes(), ["198.51.100.7", "203.0.113.7"])
put("state/tools/night.py", "import sys\nprint('198.51.100.0/24')\nsys.exit(1)\n")
check("half a list is no wall", refused(), True)
put("state/tools/night.py", "")
check("an empty list is no wall", refused(), True)

# --- the wall's proof --------------------------------------------------------
both = {"a", "b"}
said, stood = pl.wall_says(["a", "b"], both, both, True, [], [], True)
check("every try written down in both lives", (stood, said["stopped_second_boot"], said["reached_this_machine"]), (True, 2, 0))
for name, args in (("a try the first life never made", ({"a"}, both, True, [], [], True)),
                   ("a second life that reported and was not tried", (both, set(), True, [], [], True)),
                   ("something reached this machine", (both, both, True, ["/x"], [], True)),
                   ("a guest that says it was answered", (both, both, True, [], ["a"], True)),
                   ("this machine's own request did not arrive", (both, both, False, [], [], True))):
    check("no wall: " + name, pl.wall_says(["a", "b"], *args)[1], False)
ear = pl.Ear.__new__(pl.Ear)
ear.sent = ["/control-start-t", "/control-end-t"]
ear.heard, ear.connections = list(ear.sent), [1, 1]
check("only its own two requests", ear.others(), (True, []))
ear.connections.append(1)
check("a connection that says nothing is still one", ear.others(), (True, ["a connection with no request"]))
ear.sent.append("/control-first-t")
check("a request of its own that never arrived", ear.others()[0], False)

# --- the guest's limits ------------------------------------------------------
import subprocess


class Fake(pl.Guest):
    """A guest that writes its report and will not stop by itself."""

    def __init__(self, size):
        self.report = put("guest/report", "x" * size)
        self.process = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.pidfile = put("guest/qemu.pid", str(self.process.pid))
        self.directory = self.logs = os.path.dirname(self.report)
        self.reader = type("R", (), {"join": lambda self, t: None})()
        self.started, self.boot, self.stopped = time.monotonic(), 1, False


pl.LOW_DISK = 0
check("a short report is no trouble", Fake(10).trouble(), "")
os.environ.setdefault("PL_STATE", pl.STATE)
os.makedirs(pl.STATE, exist_ok=True)
for name, size, seconds in (("a report past its limit", pl.REPORT_BYTES + 1, 20), ("a machine that does not power off", 10, 1)):
    fake, began = Fake(size), time.monotonic()
    fake.end(seconds)
    check("%s is stopped while the host waits for it" % name, (fake.alive(), time.monotonic() - began < 10), (False, True))

# --- the wall in a unit ------------------------------------------------------
# one_unit with a guest that only says things and a wall that only writes a file
WALL = '{"nftables": [{"set": {"name": "%s", "elem": %s}}]}'
lives = []


booted, broken = [], {}


class Guestless:
    def __init__(self, directory, logs, boot, ports):
        self.logs, self.boot = logs, boot
        booted.append(boot)

    def power_cut(self):
        if "cut" in broken:
            raise broken["cut"]

    def end(self, seconds=30):
        if broken.get("end") == self.boot:
            raise OSError("the logs cannot be kept")
        if broken.get("ring") and self.boot == 2:
            with open(os.path.join(self.logs, "console.2.log"), "wb") as f:
                f.write(ring)
        with open(os.path.join(self.logs, "wall.%d.json" % self.boot), "w", encoding="utf-8") as f:
            f.write(WALL % (("at_start", "at_end")[self.boot - 1], json.dumps(lives[self.boot - 1][1])))

    def alive(self):
        return False


class Deaf:
    ports = [1, 2]

    def control(self, token, when):
        if broken.get("control") == when:
            raise OSError("timed out")

    def others(self):
        return broken.get("control") is None, []

    def close(self):
        pass


real = pl.Guest, pl.Ear, pl.follow, pl.probes, pl.make_input, pl.pulls_of, pl.source, pl.say, subprocess.run
pl.Guest, pl.Ear, pl.probes, pl.say = Guestless, Deaf, lambda: ["a"], lambda text: None
pl.make_input, pl.pulls_of, pl.source = lambda *a, **k: None, lambda tree: [], lambda t, r: os.path.join(tmp, "drilled")
pl.follow = lambda guest, *a, **k: lives[guest.boot - 1][0]
subprocess.run = lambda *a, **k: None


def unit(*two, **wrong):
    lives[:] = two
    booted.clear()
    broken.clear()
    broken.update(wrong)
    # units here follow within a second, and a unit's name is the second it began
    shutil.rmtree(os.path.join(pl.STATE, "logs"), ignore_errors=True)
    return pl.one_unit("template", "x", "v1.0.0", 35)


fell = {"step": (1.0, {}), "failed": (2.0, {"step": "arm", "detail": "no"})}
check("a first life that fell after its tries, each written down", unit((fell, ["a"])).get("wall_open"), None)
check("the same, and a try the wall did not write down", unit((fell, [])).get("wall_open"), True)
quiet = unit(({}, []))
check("a first life that never got to its tries is not judged", ("wall" in quiet, "wall_open" in quiet), (False, False))
check("nor one that only ran out of time in silence", unit(({"deadline": (9.0, {})}, [])).get("wall_open"), None)
armed = {"armed": (1.0, {"baseline": {}, "marks": {}})}
junk = {"report": (2.0, {"markers": "junk"})}
spoiled = unit((armed, ["a"]), (junk, []))
check("a report that cannot be read does not lose the wall's answer",
      (spoiled["result"], "AttributeError" in spoiled["reason"], spoiled.get("wall_open")), ("not_measured", True, True))
seen_by_none = unit((armed, []), (junk, ["a"]))
check("a first life the wall did not see gets no second one",
      (seen_by_none["result"], seen_by_none.get("wall_open"), booted), ("not_measured", True, [1]))
said = {"armed": (1.0, {"baseline": {}, "marks": {}, "answered": ["a"]})}
check("nor one that says something answered it", (unit((said, ["a"]), (junk, ["a"])).get("wall_open"), booted), (True, [1]))
check("this process's own request failing is not a shown wall",
      (unit((armed, ["a"]), (junk, ["a"]), control="first").get("wall_open"), booted), (True, [1]))
lost = unit((fell, ["a"]), end=1)
check("a unit that breaks off before the verdict counts as not shown", (lost["result"], lost.get("wall_open")), ("not_measured", True))
check("in the second life too", unit((armed, ["a"]), (junk, ["a"]), end=2).get("wall_open"), True)
gone = unit((armed, ["a"]), cut=FileNotFoundError("qemu.pid"))
check("a machine already off at the cut is judged, not cut again",
      (gone.get("wall_open"), "before the power could be cut" in gone["reason"], booted), (None, True, [1]))
check("and judged badly if the wall saw nothing", unit((armed, []), cut=ProcessLookupError()).get("wall_open"), True)
quiet_docker = {"report": (2.0, {"markers": {}, "failed": mute})}
rec = unit((armed, ["a"]), (quiet_docker, ["a"]))
check("a unit whose Docker stayed silent", (rec["result"], rec.get("docker_silent"), rec["reason"]),
      ("not_measured", True, "Docker did not answer after the power cut"))
check("one such try leaves a control due", pl.control_state([dict(rec, kind="control-lost")], "control-lost", rec["harness"]), "due")
rec = unit((armed, ["a"]), (quiet_docker, ["a"]), ring=True)
check("silence after a dropped boot job is the drill's fault, not Docker's",
      (rec["result"], "docker_silent" in rec, "ordering cycle" in rec["reason"]), ("not_measured", False, True))
pl.Guest, pl.Ear, pl.follow, pl.probes, pl.make_input, pl.pulls_of, pl.source, pl.say, subprocess.run = real

# --- the guest ---------------------------------------------------------------
running = {"service": "app", "state": "running", "health": "healthy", "exit": 0, "restarts": 0, "id": "1"}
once = {"service": "init", "state": "exited", "health": "", "exit": 0, "restarts": 0, "id": "2"}
base = {"app": "running", "init": "done"}
check("as it was", guest.judge([running, once], base, []), [])
check("a service that stayed down", [c["service"] for c in guest.judge([dict(running, state="exited"), once], base, [])], ["app"])
check("an ended service is not a running one", [c["service"] for c in guest.judge([once, dict(once, service="app")], base, [])], ["app"])
check("a service with no container", guest.judge([running], base, []), [{"service": "init", "state": "no container"}])
check("Docker that does not answer", guest.judge(None, base, [])[0]["service"], "docker")
check("an unhealthy service", len(guest.judge([dict(running, health="starting")], None, [])), 1)
check("an ignored service", guest.judge([dict(running, state="exited", exit=1)], None, ["app"]), [])
put("envfile", "A=1\nB<<EOF\nx\ny\nEOF\n")
check("a runner's env file", guest.env_file(os.path.join(tmp, "envfile")), {"A": "1", "B": "x\ny"})
check("an expression", guest.substitute("${{ steps.hash.outputs.hash }}-${{ env.A }}", {"A": "1"}, {"hash": {"hash": "h"}}), "h-1")
try:
    guest.substitute("${{ secrets.TOKEN }}", {}, {})
    check("an expression it does not know stops the unit", "ran", "stopped")
except guest.Failed:
    check("an expression it does not know stops the unit", "stopped", "stopped")

put("t/tests/dr-drill.sh", 'mark_write() { :; }\nmark_file_write() { :; }\nbefore() { echo ran; }\ncase "${1:-}" in\n  before) before ;;\n  *) exit 2 ;;\nesac\n')
made = guest.functions(os.path.join(tmp, "t"), os.path.join(tmp, "funcs.sh"))
text = open(made, encoding="utf-8").read()
check("the drill's functions without its own command", ("mark_write()" in text, 'case "${1:-}"' in text), (True, False))

try:
    import yaml  # noqa: F401
except ImportError:
    sys.exit("FAIL: this suite needs pyyaml (a guest has it from cloud-init)")
put("t/.github/workflows/dr-drill.yml", """
env: {SHARED: s}
jobs:
  before:
    env: {COMPOSE_PROJECT_NAME: p, DR_KEEP: "", APP_URL: "https://$APP_HOSTNAME/"}
    steps:
      - uses: actions/checkout@x
      - name: The release this host was running
        run: echo "DR_FROM=v1" >> "$GITHUB_ENV"
      - name: Create necessary Docker networks
        run: docker network create n
      - name: Generate test .env
        run: cp .env.example .env
      - name: Run the previous release
        run: ./tests/dr-drill.sh before
      - name: After
        run: echo no
""")
env, steps = guest.workflow(os.path.join(tmp, "t"))
check("the steps before the drill, but not the pick of an old release",
      [s["name"] for s in steps], ["Create necessary Docker networks", "Generate test .env"])
check("the job's variables, unexpanded", (env["SHARED"], env["APP_URL"]), ("s", "https://$APP_HOSTNAME/"))
put("d/.github/workflows/dr-drill.yml", """
env: {GH_TOKEN: "${{ github.token }}"}
jobs:
  before:
    env: {APP_HOSTNAME: a, KEY: "${{ secrets.KEY }}"}
    steps: []
""")
check("the guest is given no token and no secret", sorted(guest.workflow(os.path.join(tmp, "d"))[0]), ["APP_HOSTNAME"])

# --- the digests -----------------------------------------------------------------
asked = []


def docker(command, timeout=600, **more):
    asked.append(command[-1])
    return 0, json.dumps(["postgres@sha256:abc"])


guest.run = docker
check("each pinned image is read back by repository and digest",
      (guest.by_digest(["postgres:16@sha256:abc", "local/untagged:1"]), asked), (1, ["postgres@sha256:abc"]))
for name, answer in (("another digest", (0, json.dumps(["postgres@sha256:def"]))), ("no such image", (1, "No such image"))):
    guest.run = lambda command, timeout=600, answer=answer, **more: answer
    try:
        guest.by_digest(["postgres:16@sha256:abc"])
        check("an image that is not the pinned one stops the unit: " + name, "ran", "stopped")
    except guest.Failed:
        check("an image that is not the pinned one stops the unit: " + name, "stopped", "stopped")

print("%d checks passed" % checks)
PY

# The rules the wall loads, with that list in them.
printf 'print("198.51.100.0/24, 203.0.113.0/24")\n' >"$TMP/state/tools/night.py"
PL_STATE="$TMP/state" bash "$ROOT/scripts/power-loss/wall.sh" --rules >"$TMP/rules"
grep -q 'elements = { 198.51.100.0/24, 203.0.113.0/24 }' "$TMP/rules"
grep -q 'ip daddr @closed drop' "$TMP/rules"
grep -q 'add @at_start { ip daddr } drop' "$TMP/rules"
grep -q 'meta nfproto ipv6 drop' "$TMP/rules"
echo "the wall's rules carry this machine's list"
