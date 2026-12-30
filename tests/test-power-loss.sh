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
import importlib.util, io, json, os, shutil, sqlite3, sys, time

here, tmp = sys.argv[1], sys.argv[2]
sys.path.insert(0, here)  # guest.py imports apps.py from beside itself


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(here, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pl, guest, apps = load("pl"), load("guest"), load("apps")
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
    report.setdefault("files", {"settled": "held", "synced": "held", "last": "held"})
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
absent = {"settled": "absent", "synced": "held", "last": "held"}
check("control: a removed marker is flagged", pl.verdict("control-lost", ARMED, seen(True, markers=gone, files=absent))["control_ok"], True)
check("control: intact data is not flagged as lost", pl.verdict("control-lost", ARMED, seen(True))["control_ok"], False)
check("control: a loss nobody caused is not the control", pl.verdict("control-lost", ARMED, seen(False, markers=gone, files=absent))["control_ok"], False)
check("control: a removed marker that is not named absent is not flagged",
      pl.verdict("control-lost", ARMED, seen(True, markers=gone, files=dict(absent, settled="empty")))["control_ok"], False)

# --- the three things a file can be, and the database ------------------------
v = pl.verdict("template", ARMED, seen(files={"settled": "empty", "synced": "held", "last": "junk", "x": "held"}))
check("what the guest says of the files, and nothing else it says", v["files"], {"settled": "empty", "synced": "held"})
check("a server's database is named so", (pl.verdict("template", ARMED, seen())["database"], v["integrity"]), ("server", None))
LITE = {"db": False, "marker_file": True, "sqlite": {"path": "/d", "find": "q"}, "app_url": "https://x/"}


def lite(integrity="ok", **changed):
    v = pl.verdict("template", LITE, seen(integrity=integrity, markers=marks(**changed)))
    return v["database"], v["integrity"], v["data"]


check("a sound SQLite file with the settled row", lite(), ("sqlite", "ok", "intact"))
check("its last row is recorded and not judged", lite(db_last=False), ("sqlite", "ok", "intact"))
check("a settled row that is gone is lost data", lite(db_settled=False), ("sqlite", "ok", "lost"))
check("a damaged file is lost data, whatever it still answers", lite("damaged"), ("sqlite", "damaged", "lost"))
check("so is a file that is not there", lite("absent", db_settled=False, db_last=False), ("sqlite", "absent", "lost"))
check("a file that could not be asked is unknown", lite("unknown", db_settled=None, db_last=None), ("sqlite", "unknown", "unknown"))
check("a word the guest made up is unknown", lite("fine"), ("sqlite", "unknown", "unknown"))
alone = pl.verdict("template", {"marker_file": True, "app_url": ""}, seen(integrity="ok", markers=marks()))
check("with no database looked at, the record says so and keeps no row",
      (alone["database"], alone["integrity"], alone["markers"]["db_settled"]), ("not_checked", None, None))


def sqlite_control(tampered=True, **changed):
    report = seen(tampered, integrity="ok", markers=marks(**changed))
    return pl.verdict("control-sqlite", LITE, report)["control_ok"]


check("control: a row taken out of a SQLite file is flagged", sqlite_control(db_settled=False), True)
check("control: a row that is there is not", sqlite_control(), False)
check("control: a row nobody took is not the control", sqlite_control(False, db_settled=False), False)
check("control: a lost file beside it is not what it proves", sqlite_control(db_settled=False, file_settled=False), False)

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


flagged = [rec("control-norestart", control_ok=True), rec("control-lost", control_ok=True), rec("control-sqlite", control_ok=True),
           rec("control-fsync", control_ok=True)]
two = [("wordpress", 45), ("gitea", 30)]


def pick(recs, pulls=lambda t, r: 0, left=60):
    return pl.pick(two, recs, H, lambda t: "v1.0.0", pulls, left)


check("the first control goes first", pick([])[1], "control-norestart")
check("then the second", pick(flagged[:1])[1], "control-lost")
check("then the third, with a template that has a SQLite file", pick(flagged[:2])[1:3], ("control-sqlite", "vaultwarden"))
check("then the fourth, with a template on PostgreSQL", pick(flagged[:3])[1:3], ("control-fsync", "gitea"))
check("templates only after all four", pick(flagged)[:3], ("unit", "template", "wordpress"))
both = flagged + [rec("template", database="server"), rec("template", template="gitea", markers={"db_settled": True})]
check("after every template, the cut while writing, in the queue's order",
      (pick(both)[1:3], pick(both + [rec("writing")])[1:3]), (("writing", "wordpress"), ("writing", "gitea")))
check("and then nothing", pick(both + [rec("writing"), rec("writing", template="gitea")]), ("empty",))
check("a template unit that waits for pulls does not hold the writing back",
      pl.pick(two + [("ghost", 45)], both, H, lambda t: "v1.0.0", lambda t, r: 5 if t == "ghost" else 0, 0)[1:3],
      ("writing", "wordpress"))
check("a new release is written into only once a unit has read its database",
      pl.pick(two, both, H, lambda t: "v2.0.0", lambda t, r: 0, 60)[1], "template")
check("a template whose database no unit has read is not written into",
      pick(flagged + [rec("template", markers={"db_settled": None}), rec("template", template="gitea", markers={})]), ("empty",))
check("an application's own file is not a server's database",
      pl.served([rec("template", template="homebox", markers={"db_settled": True})], "homebox"), False)
for name, text, want in (("named", 'jobs:\n  before:\n    env:\n      DB_ENGINE: "postgres"\n', "postgres"),
                         ("bare", "      DB_ENGINE: mariadb\n", "mariadb"), ("empty", '      DB_ENGINE: ""  # none\n', ""),
                         ("absent", "      DB_HOST: x\n", "")):
    put("engine-%s/.github/workflows/dr-drill.yml" % name, text)
    check("the engine a release's drill names: " + name, pl.engine(os.path.join(tmp, "engine-" + name)), want)
check("a release with no drill workflow names none", pl.engine(os.path.join(tmp, "nowhere")), "")
check("host and guest write into the same, in the same kinds", (pl.ENGINES, pl.WRITES), (guest.ENGINES, guest.WRITES))
kuma = dict(rec("template", template="vaultwarden"), level=pl.LEVEL)
check("a unit of a SQLite template made before its database was looked at is made again",
      (pl.template_done([rec("template", template="vaultwarden")], "vaultwarden", "v1.0.0"),
       pl.template_done([kuma], "vaultwarden", "v1.0.0"),
       pl.template_done([rec("template", template="gitea")], "gitea", "v1.0.0")), (False, True, True))
check("a settled file is given longer than a page is held, written back and committed by",
      pl.SETTLE_SECONDS > 30 + 5 + 30, True)
gone = {"db_settled": True, "file_settled": False}
check("a settled file lost after a shorter wait is asked again, and one kept or lost after this one is not",
      [pl.template_done([rec("template", template="gitea", markers=m, settle_seconds=s)], "gitea", "v1.0.0")
       for m, s in ((gone, 60), ({"file_settled": True}, 60), (gone, pl.SETTLE_SECONDS))], [False, True, True])
check("the root's mount options are read where there are any", guest.root_mount().count("\n"), 0)
check("and its tries are counted from there",
      (pl.template_done([rec("template", "not_measured", template="forgejo")] * 3, "forgejo", "v1.0.0"),
       pl.template_done([rec("template", "not_measured", template="forgejo", level=2)] * 3, "forgejo", "v1.0.0")), (False, True))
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
      ["measured: 1 of 3 templates on the queue", "database checked: 0, file only: 0", "  neither a file nor a database: a",
       "not measured: 1", "  b: why", "not tried yet: 1"])
units = [rec("template", template="a", markers={"db_settled": True, "file_settled": True}),
         rec("template", template="b", integrity="damaged", markers={"db_settled": None, "file_settled": True}),
         rec("template", template="c", markers={"db_settled": None, "file_settled": False})]
check("a database that was checked and a file alone are counted apart", pl.totals([("a", 35), ("b", 35), ("c", 35)], units)[1:],
      ["database checked: 2, file only: 1", "  file only, database not looked at: c"])
check("the drill asks a row of the applications it knows how to ask", sorted(apps.APPS), sorted(pl.SQLITE))
check("each of them is on the queue", set(pl.SQLITE) - set(names), set())
check("each names its file, its query and its port",
      [n for n, a in apps.APPS.items() if not (a.file.startswith("/") and "?" in a.find and "?" in a.delete and a.port)], [])

# --- reading a SQLite file ------------------------------------------------------
FIND = "SELECT count(*) FROM users WHERE name = ?"
ASKED = {"settled": "one", "last": "two"}


def database(name, rows, wal=True):
    path = os.path.join(tmp, name)
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE users (name TEXT, pad TEXT)")
    con.execute("CREATE INDEX by_name ON users (name)")
    con.executemany("INSERT INTO users VALUES (?, ?)", [(n, "p" * 200) for n in rows])
    con.commit()
    con.close()
    return path


def looked(path, **more):
    got = apps.look(path, FIND, ASKED, **more)
    return got["integrity"], got["settled"], got["last"]


sound = database("sound.db", ["one"])
check("a sound file, one row there and one not", looked(sound), ("ok", True, False))
check("asked read only too", looked(sound, modes=("ro",)), ("ok", True, False))
check("a file that is not there", looked(os.path.join(tmp, "none.db")), ("absent", False, False))
check("a file that is not a database", looked(put("junk.db", "x" * 4096)), ("damaged", None, None))
torn = database("torn.db", ["one"] + ["n%d" % i for i in range(400)], wal=False)
with open(torn, "r+b") as f:
    f.seek(os.path.getsize(torn) // 2)
    f.write(b"\x00" * 8192)
check("a database with pages overwritten is damaged", looked(torn)[0], "damaged")
check("an empty file is a database with no row of ours", looked(put("empty.db", "")), ("ok", False, False))
apps.time.sleep = lambda s: None
for name, path in (("no such row", database("other.db", ["else"])), ("damaged", torn)):
    try:
        apps.wait_for(path, FIND, "one", 0)
        check("the cut waits for a row in a sound file: " + name, "ran", "stopped")
    except apps.Refused:
        check("the cut waits for a row in a sound file: " + name, "stopped", "stopped")
apps.wait_for(sound, FIND, "one", 0)

# Homebox with its API played: it registers, logs in, and sends the row as that
# account, whether or not the token it is given already says "Bearer".
asked, real_web = [], apps.web
for given in ("abc", "Bearer abc"):
    def played(url, body=None, headers=None, form=False, given=given):
        asked.append((url.split("7745")[1], body, headers))
        return (200, '{"token": "%s"}' % given) if url.endswith("/login") else (204, "")
    del asked[:]
    apps.web = played
    box = apps.Homebox()
    box.at("cid", "10.0.0.2")
    box.prepare()
    box.write("pl-x-settled")
    check("homebox is asked for a tag as its new account: " + given,
          [(path, headers) for path, _, headers in asked],
          [("/api/v1/users/register", None), ("/api/v1/users/login", None),
           ("/api/v1/tags", {"Authorization": "Bearer abc"})])
    check("the tag is the mark: " + given, asked[-1][1], {"name": "pl-x-settled"})
apps.web = real_web

# --- what the guest reads -------------------------------------------------------
check("a marker file that is not there", guest.state_of(os.path.join(tmp, "no-marker"), "m"), "absent")
check("a marker file of no bytes", guest.state_of(put("m/empty", ""), "m"), "empty")
check("a marker file of zeros", guest.state_of(put("m/zeros", "\0" * 16), "m"), "other")
check("a marker file that holds its mark", guest.state_of(put("m/held", "m\n"), "m"), "held")
check("a folder where the marker was", guest.state_of(tmp, "m"), "unreadable")
guest.write_synced(os.path.join(tmp, "m", "synced"), "m")
check("the flushed twin holds the mark", guest.state_of(os.path.join(tmp, "m", "synced"), "m"), "held")

# Both boots of the unit that loses a row, with the machine played: what arm
# does in which order, what tamper takes, and that the report the guest makes is
# one the host reads.
done_, said = [], []
disk = database("app.db", [])


class Played(apps.App):
    service, port, file = "app", 1, "/data/app.db"
    find, delete = FIND, "DELETE FROM users WHERE name = ?"

    def prepare(self):
        done_.append("prepare")

    def ready(self):
        done_.append("ready")

    def write(self, mark):
        done_.append("row " + mark.rsplit("-", 1)[1])
        con = sqlite3.connect(disk)
        with con:
            con.execute("INSERT INTO users VALUES (?, '')", (mark,))
        con.close()


class NoRun:
    """os, but nothing is made under /run."""
    def __getattr__(self, name):
        return getattr(os, name)

    def makedirs(self, path, *a, **k):
        if not path.startswith("/run/"):
            os.makedirs(path, *a, **k)


class NoDisk:
    def open(self, path):
        return self

    def extractall(self, to):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def played_mark_settled(stack, marks):
    return put("m/file", marks["settled"])


def played_mark_last(stack, marks):
    done_.append("file last")
    put("m/file-last", marks["last"])


play = load("guest")  # its own copy, so that nothing played here stays behind
play.apps = type("", (), {"APPS": {"t": Played}, "look": staticmethod(apps.look), "wait_for": staticmethod(apps.wait_for)})
play.STATE = os.path.join(tmp, "pl-state")
ENV = {"COMPOSE_PROJECT_NAME": "p", "DOCKER_COMPOSE_FILE": "c.yml", "DATA_PATH_ENV": "=/data"}
CONF = {"kind": "control-sqlite", "template": "t", "token": "x", "probes": [], "ports": [1, 2], "mirror": "",
        "settle": 0, "recovery": 1}
put("unit/harness/env.json", json.dumps(CONF))
play.install_units = play.install_docker = lambda *a: None
play.run = lambda *a, **k: (0, "")
play.must = lambda command, *a, **k: '[{"dev": "eth0"}]' if command[0] == "ip" else ""
play.open = lambda path, *a, **k: io.StringIO("0") if str(path).startswith("/sys/") else open(path, *a, **k)
play.uptime = lambda: 1.0
play.probe = lambda *a: []
play.emit = lambda event, **facts: said.append((event, json.loads(json.dumps(facts))))
play.workflow = lambda tree: (ENV, [])
play.run_steps = lambda tree, env, steps: env
play.by_digest = lambda refs: 0
play.watch = lambda *a, **k: {"healthy": 1.0, "http": None, "bad": [], "code": "", "waited": 1}
play.containers = lambda project: [{"id": "c1", "service": "app", "state": "running", "exit": 0, "health": ""}]
play.functions = lambda tree, to: to
play.address = lambda cid: "10.0.0.2"
play.host_path = lambda cid, inside: disk
play.mark_settled, play.mark_last = played_mark_settled, played_mark_last
play.arm(os.path.join(tmp, "unit", "harness"))
armed = dict(said)["armed"]
check("the settled row is read back, and the last one is written after the slow work",
      done_, ["prepare", "ready", "row settled", "ready", "row last", "file last"])
check("the host is told where the application's file is", armed["sqlite"], {"path": disk, "find": FIND})
play.tamper()
taken = play.read_json(play.STATE + "/tampered.json")
check("the control takes the settled row and no other",
      (taken, apps.look(disk, FIND, armed["marks"])["settled"], apps.look(disk, FIND, armed["marks"])["last"]),
      ({"removed": True}, False, True))

real_read = play.read_json
play.read_json = lambda path: ({"armed": armed, "tamper": True} if path == "/run/pl/order.json"
                               else CONF if path == "/run/pl/harness/env.json" else real_read(path))
play.os, play.tarfile, play.INPUT = NoRun(), NoDisk(), put("unit/input", "")
del said[:]
play.after()
events = dict(said)
found = pl.verdict("control-sqlite", armed, {"booted": (5.0, {}), "tampered": (6.0, events["tampered"]),
                                             "report": (9.0, events["report"])})
check("what the guest reports is what the host reads",
      (found["control_ok"], found["database"], found["integrity"], found["data"], found["files"]),
      (True, "sqlite", "ok", "lost", {"settled": "held", "synced": "held", "last": "held"}))

# a row that is not there is not one taken away, and no database is made where
# there was none; the other control still takes the file
for name, order, removed in (
        ("twice", {"database": disk, "delete": Played.delete, "mark": armed["marks"]["settled"]}, False),
        ("no database", {"database": os.path.join(tmp, "gone.db"), "delete": Played.delete, "mark": "m"}, False),
        ("a file", {"path": put("m/take", "x")}, True)):
    os.unlink(play.STATE + "/tampered.json")
    put("pl-state/tamper.json", json.dumps(order))
    play.tamper()
    check("tamper: " + name, real_read(play.STATE + "/tampered.json"), {"removed": removed})
check("tamper left nothing behind", [os.path.exists(os.path.join(tmp, p)) for p in ("gone.db", "m/take")], [False, False])

# The writer itself, in bash, with a client that takes four rows and then fails:
# a number is told only for a statement that came back.
pen = load("guest")
pen.STATE = os.path.join(tmp, "writer")
os.makedirs(pen.STATE)
told = []
pen.emit = lambda event, **facts: told.append((event, facts))
funcs = put("writer/funcs.sh", "set -Eeuo pipefail\nBACKUPS_SVC=backups\ncid() { echo c1; }\nval() { echo \"of-$1\"; }\n"
            # as the templates have it: db and user are its own locals, filled by val
            'sql() { local db user; db="$(val "$DB_NAME_ENV")"; user="$(val "${DB_USER_ENV:-=}")"\n'
            '  [ "$db $user" = "of-N of-=" ] || { echo "asked as $db $user"; return 3; }\n'
            '  echo "$1" >> "$DR_OUT.sql"; [ "$(wc -l < "$DR_OUT.sql")" -lt 5 ]; }\n')
pen.write_rows({"functions": funcs, "tree": tmp, "env": {"DB_NAME_ENV": "N"}})
check("the writer tells each committed number and no other", told, [("ack", {"n": n}) for n in (1, 2, 3, 4)])
with open(pen.STATE + "/dr-out.sql", encoding="utf-8") as f:
    check("one row at a time, numbered", f.read().splitlines(),
          ["INSERT INTO pl_seq VALUES (%d);" % n for n in (1, 2, 3, 4, 5)])

for name, answers, want in (("counted", lambda text: (0, "pl=7\n"), 7),
                            ("table gone", lambda text: (1, "") if "count" in text else (0, "1\n"), 0),
                            ("silent", lambda text: (1, "could not connect\n"), None)):
    pen.drill = lambda stack, text, mark="", answers=answers: answers(text)
    check("the rows after the cut: " + name, pen.present_rows({}, 9), want)
for said_of, stops in (("off\n", False), ("on\n", True)):
    pen.drill = lambda stack, text, mark="", said_of=said_of: (0, said_of)
    try:
        pen.fsync_off({})
        check("the control's fsync reads " + said_of.strip(), False, stops)
    except pen.Failed:
        check("the control's fsync reads " + said_of.strip(), True, stops)

# Both boots of a unit that writes: the table before the settle, fsync off only
# once the markers are in, the writer only after the host was told it may cut.
ENV2 = dict(ENV, DB_ENGINE="postgres")
CONF2 = dict(CONF, kind="control-fsync", template="gitea")
put("unit/harness/env.json", json.dumps(CONF2))
del done_[:], said[:]
play.read_json, play.os = real_read, os
play.workflow = lambda tree: (ENV2, [])
play.run_steps = lambda tree, env, steps: env
play.sequence_table = lambda stack: done_.append("table")
play.fsync_off = lambda stack: done_.append("fsync off")
play.write_rows = lambda stack: done_.append("write after " + said[-1][0])
play.arm(os.path.join(tmp, "unit", "harness"))
check("the order of a unit that writes", done_, ["table", "file last", "fsync off", "write after armed"])
armed = dict(dict(said)["armed"], acked=50)
play.read_json = lambda path: ({"armed": armed, "tamper": False} if path == "/run/pl/order.json"
                               else CONF2 if path == "/run/pl/harness/env.json" else real_read(path))
play.os, play.rows, play.present_rows = NoRun(), lambda stack, marks: (True, True), lambda stack, upto: upto - 3
del said[:]
play.after()
found = pl.verdict("control-fsync", armed, {"booted": (5.0, {}), "report": (9.0, dict(said)["report"])})
check("the second boot counts up to what was acknowledged", (found["control_ok"], found["data"], found["writing"]),
      (True, "lost", {"acked": 50, "present": 47, "lost": 3}))
for kind, engine in (("writing", ""), ("control-fsync", "mariadb")):
    put("unit/harness/env.json", json.dumps(dict(CONF, kind=kind, template="gitea")))
    play.read_json, play.os = real_read, os
    play.workflow = lambda tree, engine=engine: (dict(ENV, DB_ENGINE=engine), [])
    try:
        play.arm(os.path.join(tmp, "unit", "harness"))
        check("arm refuses %s on %r" % (kind, engine), "ran", "stopped")
    except play.Failed as e:
        check("arm refuses %s on %r" % (kind, engine), "does not write into" in str(e), True)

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


# a unit that cuts the power while the guest's writer is writing
class Writing(Guestless):
    said, up = [], True

    def alive(self):
        return self.up

    def trouble(self):
        return ""

    def power_cut(self):
        self.up = False

    def end(self, seconds=30):
        self.up = False
        Guestless.end(self, seconds)

    def events(self):
        told, Writing.said = Writing.said, []
        return told


put("drilled/.github/workflows/dr-drill.yml", '      DB_ENGINE: "postgres"\n')
pl.Guest, writing_for = Writing, pl.WRITING_SECONDS
pl.WRITING_SECONDS = 0.2


def written(kind, numbers, present):
    lives[:] = [({"armed": (1.0, {"baseline": {}, "marks": {}, "db": True})}, ["a"]),
                ({"report": (2.0, {"healthy": True, "writing": {"present": present}, "markers": {"db_settled": True,
                                                                                              "db_last": True}})}, ["a"])]
    Writing.said = [(1.0, {"event": "ack", "n": n}) for n in numbers]
    broken.clear()
    shutil.rmtree(os.path.join(pl.STATE, "logs"), ignore_errors=True)
    return pl.one_unit(kind, "x", "v1.0.0", 35)


rec = written("writing", range(1, 101), 100)
check("every acknowledged row there", (rec["result"], rec["data"], rec["writing"], "last_ack_to_cut_seconds" in rec),
      ("measured", "intact", {"acked": 100, "present": 100, "lost": 0}, True))
rec = written("writing", range(1, 101), 90)
check("an acknowledged row missing is lost data", (rec["data"], rec["writing"]["lost"]), ("lost", 10))
check("more rows than were acknowledged is not an answer", written("writing", range(1, 101), 101)["data"], "unknown")
check("the control is flagged by the rows it lost", [written("control-fsync", range(1, 101), n).get("control_ok") for n in (90, 100)],
      [True, False])
rec = written("control-fsync", range(1, 101), None)
check("a control whose rows cannot be counted measured nothing", (rec["result"], "control_ok" in rec), ("not_measured", False))
rec = written("writing", list(range(1, 5)) + [True, 10 ** 9], 4)
check("a writer that hardly wrote says nothing of the database",
      (rec["result"], "4 commits acknowledged" in rec["reason"]), ("not_measured", True))
stall, pl.STALL_SECONDS = pl.STALL_SECONDS, -1
check("nor does one that had stopped before the cut", written("writing", range(1, 101), 100)["result"], "not_measured")
pl.STALL_SECONDS = stall
put("drilled/.github/workflows/dr-drill.yml", '      DB_ENGINE: ""\n')
rec = written("writing", range(1, 101), 100)
check("a template with no engine is not written into, and not tried again", (rec["result"], rec.get("final")), ("not_measured", True))
pl.WRITING_SECONDS = writing_for
told = pl.totals([("x", 35)], [dict(kind="writing", template="x", result="measured", writing={"present": 9, "lost": 1})])
check("the summary names what lost acknowledged rows", "cut while writing: 1 template(s), acknowledged rows missing in: x" in told, True)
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
