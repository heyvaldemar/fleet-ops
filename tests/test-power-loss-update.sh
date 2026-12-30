#!/usr/bin/env bash
# The power-loss drill bringing its own checkout forward (PL_AUTO_UPDATE): a
# bare repository stands for the public main, checkouts are cloned from it, and
# a curl of the test's own answers with the runs and the files a case gives it.
# git, install.sh, update.py and pl.py are real. Then each rule is broken in a
# copy, and the cases have to catch it.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/power-loss-update.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

cat >"$TMP/cases.py" <<'PY'
import fcntl, gzip, hashlib, importlib.util, io, json, os, shutil, subprocess, sys, tarfile, time

ROOT, TMP = sys.argv[1], os.path.realpath(sys.argv[2])
SOURCE = sys.argv[3] if len(sys.argv) > 3 else os.path.join(ROOT, "scripts", "power-loss")
GROUPS = sys.argv[4:] or ["green", "files", "drill", "install"]
PY3 = sys.executable
checks = 0


def check(name, got, want):
    global checks
    checks += 1
    if got != want:
        sys.exit("FAIL %s: got %r, want %r" % (name, got, want))


def has(name, text, part):
    check(name + (" (said %r)" % text[-300:] if part not in text else ""), part in text, True)


def put(path, data, mode=None):
    path = os.path.join(TMP, path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    if mode:
        os.chmod(path, mode)
    return path


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


# --- the stand-ins -----------------------------------------------------------
ANSWERS = os.path.join(TMP, "answers")
os.makedirs(ANSWERS)
put("stub/curl", """#!%s
import os, shutil, sys, time
a, answers = sys.argv[1:], %r
with open(os.path.join(answers, "asked"), "a") as f:
    f.write(" ".join(a) + "\\n")
if os.path.exists(os.path.join(answers, "slow")):
    time.sleep(60)
url = a[-1]
name = "runs" if url.startswith("https://api.github.com/") else url.rsplit("/", 1)[-1]
if not os.path.exists(os.path.join(answers, name)):
    sys.exit(22)
if "-o" in a:
    shutil.copy(os.path.join(answers, name), a[a.index("-o") + 1])
else:
    print(open(os.path.join(answers, name)).read())
""" % (PY3, ANSWERS), 0o700)
for tool in ("qemu-system-x86_64", "qemu-img", "slirp4netns", "nft", "unshare", "setpriv", "ip", "systemctl", "loginctl"):
    put("stub/" + tool, "#!/bin/sh\nexit 0\n", 0o700)
if not shutil.which("flock"):
    # not on every machine this runs on: the same system call, the same file
    put("stub/flock", "#!%s\nimport fcntl, os, sys\nfd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\nos.set_inheritable(fd, True)\nos.execvp(sys.argv[2], sys.argv[2:])\n" % PY3, 0o700)

BARE, SRC = os.path.join(TMP, "main.git"), os.path.join(TMP, "src")
ENV = {
    "PATH": os.path.join(TMP, "stub") + os.pathsep + os.environ["PATH"], "HOME": os.path.join(TMP, "nobody"), "TMPDIR": TMP,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@invalid",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "url.%s.insteadOf" % BARE, "GIT_CONFIG_VALUE_0": "https://github.com/heyvaldemar/fleet-ops.git",
}


def git(where, *args):
    return subprocess.run(["git", "-C", where, *args], env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def archive(word):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as t:
        info = tarfile.TarInfo("registry")
        info.size, info.mode = len(word), 0o755
        t.addfile(info, io.BytesIO(word))
    return gzip.compress(out.getvalue(), mtime=0)  # the same bytes every time: it is pinned


def lock(version, **replaced):
    """A guest.lock of one file of each kind, and the files curl gives for it."""
    files = {"night.py": b"# wall " + version, "guest.img": b"image " + version, "docker-ce.deb": b"deb " + version,
             "jq": b"jq " + version, "registry.tar.gz": archive(b"registry " + version)}
    lines = []
    for kind, name, file in (("wall", "night.py", "night.py"), ("image", "ubuntu-24.04", "guest.img"),
                             ("deb", "docker-ce", "docker-ce.deb"), ("bin", "jq", "jq"), ("cache", "registry", "registry.tar.gz")):
        url_name = "%s-%s" % (version.decode(), file)
        put("answers/" + url_name, replaced.get(kind, files[file]))
        lines.append("\t".join((kind, name, "https://files.invalid/" + url_name, digest(files[file]))))
    return "# pins\n" + "\n".join(lines) + "\n"


# The first commit of the stand-in main: the drill as it is in SOURCE, with pins
# of the test's own.
shutil.copytree(SOURCE, os.path.join(SRC, "scripts", "power-loss"), ignore=shutil.ignore_patterns("__pycache__"))
put("src/scripts/power-loss/guest.lock", lock(b"one"))
subprocess.run(["git", "init", "-q", "--bare", "-b", "main", BARE], env=ENV, check=True)
subprocess.run(["git", "init", "-q", "-b", "main", SRC], env=ENV, check=True)
git(SRC, "add", "-A")
git(SRC, "add", "-A")
# the checkout's own commit is an old one
subprocess.run(["git", "-C", SRC, "commit", "-q", "-m", "first"], check=True,
               env=dict(ENV, GIT_COMMITTER_DATE="2020-01-01T00:00:00Z"))
FIRST = git(SRC, "rev-parse", "HEAD")


def commit(name, **files):
    """A new commit on main: a line in a file of words, or the files given."""
    for path, text in (files or {"words": name}).items():
        path = {"words": "words.md", "unit": "scripts/power-loss/fleet-power-loss.service",
                "timer": "scripts/power-loss/fleet-power-loss.timer", "installer": "scripts/power-loss/install.sh",
                "guest": "scripts/power-loss/guest.py", "guest_lock": "scripts/power-loss/guest.lock"}.get(path, path)
        full = os.path.join(SRC, path)
        put(os.path.join("src", path), text if path.endswith("guest.lock") else (read(full) or "") + text + "\n")
    git(SRC, "add", "-A")
    git(SRC, "commit", "-q", "-m", name)
    git(SRC, "push", "-q", BARE, "main")
    return git(SRC, "rev-parse", "HEAD")


class Machine:
    """A checkout at the first commit of a main that has nothing newer yet, with
    that commit's pinned files in place."""
    count = 0

    def __init__(self, main=FIRST):
        Machine.count += 1
        for name in os.listdir(ANSWERS):
            os.unlink(os.path.join(ANSWERS, name))
        lock(b"one")
        git(SRC, "reset", "-q", "--hard", main)
        git(SRC, "clean", "-qfd")
        git(SRC, "push", "-qf", BARE, "main")
        self.dir = os.path.join(TMP, "m%d" % Machine.count)
        self.root, self.state = os.path.join(self.dir, "checkout"), os.path.join(self.dir, "state")
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.home)
        subprocess.run(["git", "clone", "-q", BARE, self.root], env=ENV, check=True)
        self.env = dict(ENV, HOME=self.home, PL_STATE=self.state, ASB_STATE=os.path.join(self.dir, "asb"),
                        XDG_CONFIG_HOME=os.path.join(self.home, ".config"))
        self.install("--settle")

    def script(self, name):
        return os.path.join(self.root, "scripts", "power-loss", name)

    def install(self, *args, env=None, want=0):
        done = subprocess.run(["bash", self.script("install.sh"), *args], env=dict(self.env, **(env or {})),
                              capture_output=True, text=True, timeout=120)
        if want is not None:
            check("install.sh %s ends with %s: %s" % (" ".join(args), want, done.stderr[-200:]), done.returncode, want)
        return done.stdout

    def head(self):
        return git(self.root, "rev-parse", "HEAD")

    def update(self, *more, seconds="900"):
        done = subprocess.run([PY3, "-I", "-B", self.script("update.py"), self.root, self.state, seconds, *more],
                              env=self.env, capture_output=True, text=True, timeout=120)
        check("update.py ends well: " + done.stderr[-300:], done.returncode, 0)
        return done.stdout.strip()

    def leftovers(self):
        return sorted(f for _, _, files in os.walk(self.state) for f in files
                      if f.endswith((".next", ".part", ".pending", ".lock")) and f != "lock")

    def file(self, name):
        return read(os.path.join(self.state, name))


def ran(sha, workflow="verify", conclusion="success", status="completed", number=10, event="push", by="someone",
        at="2099-01-01T00:00:00Z"):
    return {"id": number, "event": event, "created_at": at, "head_sha": sha, "path": ".github/workflows/%s.yml" % workflow,
            "status": status, "conclusion": conclusion, "actor": {"login": by}}


def pushed(sha, **other):
    """The three required push runs of a commit, one of them as `other` says."""
    return [ran(sha, w, other.get(w.replace("-", "_"), "success"), number=n)
            for n, w in enumerate(("verify", "codeql", "secret-scan"), 10)]


def sent(sha, conclusion="success", number=20, by="github-actions[bot]", workflow="verify"):
    return ran(sha, workflow, conclusion, number=number, event="workflow_dispatch", by=by)


def answers(runs):
    put("answers/runs", runs if isinstance(runs, str) else json.dumps({"workflow_runs": runs}))


def case(name, build, want, moves=True):
    """build(machine) adds commits and returns (the runs, the commit expected)."""
    m = Machine()
    runs, to = build(m)
    answers(runs)
    said = m.update()
    has(name, said, want)
    check(name + ": where the checkout is", m.head(), to if moves else FIRST)
    check(name + ": nothing half done is left", m.leftovers(), [])
    return m


def one(runs, name, want, moves=False):
    """One commit on main, with these runs."""
    def build(m):
        sha = commit("second")
        return runs(sha), sha
    return case(name, build, want, moves)


# --- what green is -----------------------------------------------------------
def green():
    one(pushed, "a green commit", "updated " + FIRST, True)
    m = Machine()
    os.unlink(os.path.join(ANSWERS, "asked"))  # what putting the pins in place asked for
    check("nothing new is current, and nobody is asked",
          (m.update(), os.path.exists(os.path.join(ANSWERS, "asked"))), ("current " + FIRST, False))
    for name, runs, want in (
            ("a red verify", lambda s: pushed(s, verify="failure"), "verify.yml is failure"),
            ("a red CodeQL", lambda s: pushed(s, codeql="failure"), "codeql.yml is failure"),
            ("a red secret scan", lambda s: pushed(s, secret_scan="failure"), "secret-scan.yml is failure"),
            ("a cancelled CodeQL", lambda s: pushed(s, codeql="cancelled"), "codeql.yml is cancelled"),
            ("a skipped verify", lambda s: pushed(s, verify="skipped"), "verify.yml is skipped"),
            ("a run still going", lambda s: pushed(s)[:2] + [ran(s, "secret-scan", None, "in_progress")], "secret-scan.yml has not ended"),
            ("a required run that is not there", lambda s: pushed(s)[:2], "secret-scan.yml has not run"),
            ("another push workflow that failed", lambda s: pushed(s) + [ran(s, "scorecard", "failure")], "scorecard.yml is failure"),
            ("another push workflow still queued", lambda s: pushed(s) + [ran(s, "fleet-conformance", None, "queued")], "has not ended"),
            ("nothing ran at all", lambda s: [], "no push newer than"),
            ("only a success a person dispatched", lambda s: [sent(s, by="someone")], "no push newer than"),
            ("a merge by Dependabot: only the verify its workflow dispatched", lambda s: [sent(s)], "no push newer than"),
            ("all three dispatched", lambda s: [sent(s, workflow=w) for w in ("verify", "codeql", "secret-scan")], "no push newer than"),
            ("only a scheduled run", lambda s: [ran(s, "codeql", event="schedule")], "no push newer than"),
            ("only a pull request's run", lambda s: [ran(s, event="pull_request")], "no push newer than"),
            ("a dispatched failure", lambda s: pushed(s) + [sent(s, "failure", by="someone")], "verify.yml is failure"),
            ("a dispatched run still going", lambda s: pushed(s) + [ran(s, "codeql", None, "in_progress", 20, "workflow_dispatch")],
             "codeql.yml has not ended"),
            ("a dispatched success does not clear a dispatched failure",
             lambda s: pushed(s) + [sent(s, "failure", 20, "someone"), sent(s, "success", 30)], "verify.yml is failure"),
            ("a dispatched success does not hide a push that failed", lambda s: pushed(s, verify="failure") + [sent(s)], "verify.yml is failure"),
            ("the newest run of a workflow is the one that counts",
             lambda s: pushed(s) + [ran(s, "codeql", "failure", number=50)], "codeql.yml is failure"),
            ("no answer about the checks", lambda s: "rate limit", "the checks cannot be read"),
            ("an answer that is not runs", lambda s: json.dumps({"message": "Not Found"}), "the checks cannot be read")):
        one(runs, name, "stays " if want is None else want)
    one(lambda s: pushed(s) + [ran(s, "fleet-catalog", "skipped")], "a skipped workflow that is not required", "updated", True)
    one(lambda s: pushed(s) + [ran(s, "fleet-heartbeat", "failure", event="schedule")], "a scheduled failure", "updated", True)

    def pushed_after(m):
        second = commit("second")
        third = commit("third")
        return pushed(second) + [sent(second, "failure", 20, "someone")] + [dict(r, id=r["id"] + 100) for r in pushed(third)], third
    case("a push after it that succeeds clears a dispatched failure", pushed_after, "updated")

    def unchecked_below(m):
        commit("second, whose push started nothing")
        return [sent(commit("third, by the bot"))], None
    case("a merge by Dependabot does not vouch for the unchecked commit under it", unchecked_below, "no push newer than", False)

    def bot_above(m):
        second = commit("second")
        return pushed(second) + [sent(commit("third, by the bot"), "failure")], second
    case("a merge by Dependabot that failed is not the commit that comes in", bot_above, "updated")
    m = Machine()
    commit("second")
    os.unlink(os.path.join(ANSWERS, "runs")) if os.path.exists(os.path.join(ANSWERS, "runs")) else None
    check("an API that does not answer", (m.update(), m.head()), ("stays the checks cannot be read", FIRST))

    def ledger(m):
        second = commit("second")
        third = commit("the ledger, pushed with the workflow's token")
        return pushed(second) + [sent(third, "success", 30, "someone")], second
    case("a commit on which nothing ran is not moved to, the one below it is", ledger, "updated")

    def red_above(m):
        second = commit("second")
        third = commit("third")
        return pushed(second) + pushed(third, verify="failure"), second
    case("a red newest commit is not passed over for the green one below", red_above, "verify.yml is failure", False)

    def red_below(m):
        second = commit("second")
        third = commit("third")
        return pushed(third) + [ran(second, "fleet-conformance", "failure")], third
    case("a push workflow that failed below and has not run since", red_below, "fleet-conformance.yml is failure", False)

    def righted(m):
        second = commit("second")
        third = commit("third")
        return [dict(r, id=r["id"] + 100) for r in pushed(third)] + pushed(second, codeql="cancelled"), third
    case("a cancelled run that a later one set right", righted, "updated")

    def bot_after_red(m):
        second = commit("second")
        third = commit("third, by the bot")
        return pushed(second, codeql="failure") + [sent(third)], third
    case("a merge by Dependabot on a red commit", bot_after_red, "codeql.yml is failure", False)

    def far(m):
        for n in range(31):
            sha = commit("n%d" % n)
        return pushed(sha), sha
    case("too far behind", far, "more than 30 commits behind", False)

    def old_runs(m):
        sha = commit("second")
        return pushed(sha) + [ran("0" * 40, number=n, at="2000-01-01T00:00:00Z") for n in range(100)], sha
    case("a full page that reaches back past the checkout", old_runs, "updated")

    def endless(m):
        sha = commit("second")
        return pushed(sha) + [ran("0" * 40, number=n) for n in range(100)], sha
    case("three full pages that do not reach it", endless, "too far behind for the checks", False)

    def quiet(m):
        sha = commit("second")
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(git(SRC, "show", "-s", "--format=%ct", sha)) - 60))
        return pushed(sha) + [ran("0" * 40, number=n, at=now) for n in range(100)], sha
    # the checkout's commit is years older than the runs on the page, the new one is not
    git(SRC, "reset", "-q", "--hard", FIRST)
    case("runs older than the new commit end the paging, however old the checkout is", quiet, "updated")

    def unmoved(name, spoil, want):
        m = Machine()
        sha = commit("second")
        answers(pushed(sha))
        spoil(m)
        before = m.head()
        said = m.update()
        has(name, said, want)
        check(name + ": not moved", (m.head(), m.leftovers()), (before, []))

    unmoved("changes of its own", lambda m: put(os.path.join(m.root, "scripts/power-loss/queue.tsv"), "x\t35\n"), "changes of its own")
    unmoved("another branch", lambda m: git(m.root, "checkout", "-q", "-b", "other"), "not on main")
    unmoved("a detached head", lambda m: git(m.root, "checkout", "-q", "--detach"), "not on main")
    unmoved("a commit of its own", lambda m: git(m.root, "commit", "-q", "--allow-empty", "-m", "here"), "not a fast-forward")
    unmoved("main cannot be fetched", lambda m: os.rename(BARE, BARE + ".away"), "git fetch failed")
    os.rename(BARE + ".away", BARE)
    unmoved("a file of the owner's in the way", lambda m: put(os.path.join(m.root, "words.md"), "mine\n"), "git merge failed")

    m = Machine()
    sha = commit("second")
    answers(pushed(sha))
    mark = os.path.join(m.dir, "hooked")
    for hook in ("post-merge", "post-checkout", "reference-transaction", "post-index-change"):
        put(os.path.join(m.root, ".git", "hooks", hook), "#!/bin/sh\n: >>%s\n" % mark, 0o700)
    has("moved, with hooks in the checkout", m.update(), "updated")
    check("and no hook ran", os.path.exists(mark), False)
    check("the checks are asked without a credential and without a .curlrc",
          [line.split()[0] for line in read(os.path.join(ANSWERS, "asked")).splitlines() if "api.github.com" in line], ["-q"])
    check("and no header of the owner's goes with them", "Authorization" in read(os.path.join(ANSWERS, "asked")), False)


# --- the pinned files, and what waits for the owner --------------------------
def placed(m):
    return [m.file(os.path.join(*p)) for p in (("image", "guest.img"), ("tools", "night.py"), ("tools", "debs", "docker-ce.deb"),
                                               ("tools", "jq"), ("tools", "registry"))]


def tooled(m):
    with tarfile.open(os.path.join(m.state, "tools", "tools.tar")) as t:
        return t.extractfile("jq").read().decode(), t.extractfile("debs/docker-ce.deb").read().decode()


OLD = ["image one", "# wall one", "deb one", "jq one", "registry one"]
NEW = ["image two", "# wall two", "deb two", "jq two", "registry two"]


def files():
    def newer(**replaced):
        def build(m):
            sha = commit("new pins", guest_lock=lock(b"two", **replaced))
            return pushed(sha), sha
        return build

    m = case("new pins are fetched and put in place", newer(), "updated")
    check("each where its kind goes", placed(m), NEW)
    check("and the guest's tools are built again", tooled(m), ("jq two", "deb two"))
    for kind in ("image", "cache", "bin"):
        m = case("a %s that is not the pinned one" % kind, newer(**{kind: b"something else"}), "guest.lock pins", False)
        check("everything in use stays: " + kind, (placed(m), tooled(m)), (OLD, ("jq one", "deb one")))

    def missing(m):
        sha = commit("new pins", guest_lock=lock(b"two"))
        os.unlink(os.path.join(ANSWERS, "two-jq"))
        return pushed(sha), sha
    m = case("a file that cannot be downloaded", missing, "a pinned file is not in place", False)
    check("everything in use stays", placed(m), OLD)

    def unknown(m):
        sha = commit("new kind", guest_lock=lock(b"two") + "firmware\tx\thttps://files.invalid/x\t%s\n" % ("0" * 64))
        return pushed(sha), sha
    case("a kind install.sh does not know", unknown, "unknown kind firmware", False)

    for what in ("unit", "timer", "installer"):
        def changed(m, what=what):
            sha = commit("changed " + what, **{what: "# changed"})
            return pushed(sha), sha
        case("a change to the %s waits for the owner" % what, changed, "the owner's hand is needed", False)

    def buried(m):
        commit("a unit changed", unit="# changed")
        sha = commit("words over it")
        return pushed(sha), sha
    case("also under a newer commit", buried, "the owner's hand is needed", False)

    # a slow download ends with the time it was given
    m = Machine()
    sha = commit("second")
    answers(pushed(sha))
    put("answers/slow", "")
    began = time.monotonic()
    check("an update that takes too long stays", (m.update(seconds="3"), m.head()),
          ("stays the update took longer than it may", FIRST))
    check("and ends near its limit", time.monotonic() - began < 30, True)

    # switched off between the move and the files being put in place: made here
    # by something in the way of the last step
    m = Machine()
    sha = commit("new pins", guest_lock=lock(b"two"))
    answers(pushed(sha))
    blocked = os.path.join(m.state, "tools", "tools.tar.part")
    os.makedirs(os.path.join(blocked, "x"))
    has("moved, and the last step did not happen", m.update(), "updated")
    check("the mark is left", (m.head(), m.file("update.pending") is not None), (sha, True))
    has("while it cannot be done, it says so", m.update("--settle"), "stays a pinned file is not in place")
    shutil.rmtree(blocked)
    check("the next start puts them in place", (m.update("--settle"), m.leftovers()), ("settled " + sha, []))
    check("and the guest's tools are the new ones", (placed(m), tooled(m)), (NEW, ("jq two", "deb two")))

    # and switched off before anything was renamed, with a download lost as well
    m = Machine()
    sha = commit("new pins", guest_lock=lock(b"two"))
    git(m.root, "pull", "-q", "--ff-only")
    put(os.path.join(m.state, "update.pending"), "x\n")
    check("what is missing is fetched by the checkout's own guest.lock", (m.update("--settle"), placed(m)), ("settled " + sha, NEW))
    check("nothing is left", m.leftovers(), [])


# --- the drill ---------------------------------------------------------------
HOUR = 1_800_000_000 // 3600 * 3600


class Clock:
    def __init__(self):
        self.now = HOUR + 600

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self):
        return self.now

    def monotonic(self):
        return self.now


def load(m):
    saved = dict(os.environ)
    os.environ.update(m.env)
    try:
        spec = importlib.util.spec_from_file_location("pl%d" % Machine.count, m.script("pl.py"))
        pl = importlib.util.module_from_spec(spec)
        sys.dont_write_bytecode = True
        spec.loader.exec_module(pl)
    finally:
        os.environ.clear()
        os.environ.update(saved)
    pl.HOME = m.home
    return pl


def drill():
    m = Machine()
    pl = load(m)
    clock, asked, gated, word = Clock(), [], [], ["current x"]
    pl.time, pl.say = clock, lambda text: None
    pl.updater = lambda *more: asked.append(more) or word[0]
    pl.gates = lambda: gated.append(1) or "a shut gate"
    conf = os.path.join(m.home, ".config", "fleet-power-loss", "conf")

    def start():
        del asked[:], gated[:]
        return pl.run(), list(asked), bool(gated)

    def settings(text):
        put(conf, text)

    def later():
        clock.now += 3600

    check("off by default", start(), (0, [], True))
    os.environ["PL_AUTO_UPDATE"] = "1"
    check("the environment alone does not turn it on", start(), (0, [], True))
    del os.environ["PL_AUTO_UPDATE"]
    for text in ("PL_AUTO_UPDATE=0\n", "#PL_AUTO_UPDATE=1\n", "PL_AUTO_UPDATE=1\nPL_AUTO_UPDATE=0\n", "AUTO_UPDATE=1\n"):
        settings(text)
        check("off: %r" % text, start(), (0, [], True))
    settings("PL_WINDOW=0000-0001\nPL_AUTO_UPDATE=1\n")
    check("on: asked before the gates, and the start goes on", start(), (0, [()], True))
    clock.now += 3599
    check("at most once an hour", start(), (0, [], True))
    clock.now += 1
    check("and again after it", start(), (0, [()], True))
    later()
    word[0] = "stays the checks cannot be read"
    check("a failed update does not stop the drill", start(), (0, [()], True))
    with open(os.path.join(m.state, "status.json"), encoding="utf-8") as f:
        said = json.load(f)
    check("status.json has both", (said["update"], said["said"]), ("stays the checks cannot be read", "skipped: a shut gate"))
    later()
    word[0] = "updated a b"
    check("after a move the start ends before any gate or unit", start(), (0, [()], False))
    word[0] = "current x"

    # the benchmark's runner asks at :05
    put(os.path.join(m.home, ".config", "systemd", "user", "asb-night.service"), "[Service]\n")
    base = (clock.now // 3600 + 2) * 3600
    for minute, tried in ((48, False), (59, False), (4, False), (47, True)):
        base += 7200
        clock.now = base + minute * 60
        check("at :%02d it is %stried" % (minute, "" if tried else "not "), start()[1], [()] if tried else [])
    clock.now = base + 7200 + 600
    held = pl.lock(pl.bench_lock())
    check("not while the benchmark holds its lock", start(), (0, [], True))
    held.close()
    check("and the hour was not used up by that", start()[1], [()])
    later()
    mine = pl.lock(pl.own_lock())
    check("not while another start of the drill runs", start(), (0, [], False))
    mine.close()
    free = []

    def watched(*more):
        for path in (pl.own_lock(), pl.bench_lock()):
            f = pl.lock(path)
            free.append(f is not None)
            if f:
                f.close()
        return "current x"
    pl.updater = watched
    start()
    check("both locks a unit holds are held meanwhile", free, [False, False])
    pl.updater = lambda *more: asked.append(more) or word[0]

    # a unit that did not show its wall standing holds this version of the drill,
    # and a move would make another version that does not count its record
    later()
    record = os.path.join(m.state, "records", "u1.json")
    for kind, wall, tried in (("template", True, False), ("control-lost", True, False), ("control-lost", False, True)):
        put(record, json.dumps({"unit": "u1", "kind": kind, "template": "t", "harness": pl.harness(), "wall_open": wall,
                                "result": "measured", "control_ok": False}))
        check("a %s with the wall %s: %s" % (kind, "open" if wall else "standing", "tried" if tried else "it stays"),
              start(), (0, [()] if tried else [], True))
        if wall:
            with open(os.path.join(m.state, "status.json"), encoding="utf-8") as f:
                check("and says why", json.load(f)["update"], "stays the drill has stopped until the owner has looked")
    later()
    put(record, json.dumps({"unit": "u1", "kind": "template", "template": "t", "harness": pl.harness(), "wall_open": True}))
    check("held again", start()[1], [])
    os.rename(record, record[:-5] + ".looked-at")
    check("once it is looked at, it is tried at the next start", start()[1], [()])
    later()

    # the files of an earlier move are owed
    mark = put(os.path.join(m.state, "update.pending"), "a b\n")
    settings("")
    word[0] = "settled b"
    check("put in place at the next start, switch or no switch, and the drill goes on", start(), (0, [("--settle",)], True))
    word[0] = "stays a pinned file is not in place: x"
    check("no unit while they cannot be", start(), (0, [("--settle",)], False))
    clock.now = base + 7200 * 3 + 55 * 60
    check("nor near :05, where nothing is fetched either", start(), (0, [], False))
    os.unlink(mark)

    # the real updater: whatever goes wrong with it is a word
    pl = load(Machine())
    for name, script, want in (("it dies", "raise SystemExit(1)", "stays update.py ended with 1"),
                               ("it says nothing", "pass", "stays update.py ended with 0"),
                               ("it cannot be read", "def (", "stays update.py ended with 1")):
        fake = os.path.join(TMP, "fake")
        put("fake/update.py", script + "\n")
        real, pl.HERE = pl.HERE, fake
        check(name, pl.updater(), want)
        pl.HERE = real

    def start_real(m, **env):
        return subprocess.run([PY3, "-I", "-B", m.script("pl.py"), "run"], env=dict(m.env, GATE_POWER="battery", **env),
                              capture_output=True, text=True, timeout=120).stdout

    m = Machine()
    put(os.path.join(m.home, ".config", "fleet-power-loss", "conf"), "PL_AUTO_UPDATE=1\n")
    pl = load(m)
    made_with = pl.harness()
    controls = [{"kind": k, "harness": made_with, "result": "measured", "control_ok": True} for k in pl.CONTROLS]
    check("the controls are in before the move", [pl.control_state(controls, k, made_with) for k in pl.CONTROLS], ["ok"] * 4)
    sha = commit("the guest changed", guest="# changed")
    answers("rate limit")
    said = start_real(m)
    has("pl.py run: an update that cannot read the checks", said, "update: stays the checks cannot be read")
    has("and the drill goes on to its gates", said, "skipped: not on mains power")
    os.unlink(os.path.join(m.state, "update.json"))
    answers(pushed(sha))
    said = start_real(m)
    has("pl.py run: the start that moves", said, "update: updated %s %s" % (FIRST, sha))
    check("ends there", ("mains" in said, m.head()), (False, sha))
    said = start_real(m)
    check("the next start runs the new code and does not ask again within the hour",
          ("update:" in said, "not on mains power" in said), (False, True))
    after = load(m).harness()
    check("the controls are due again", [pl.control_state(controls, k, after) for k in pl.CONTROLS], ["due"] * 4)


# --- install.sh, and the owner's one command ---------------------------------
def install():
    m = Machine()
    conf = os.path.join(m.home, ".config", "fleet-power-loss", "conf")
    m.install()
    check("a plain install writes no setting", read(conf), None)
    put(conf, "PL_WINDOW=0000-0100\nPL_AUTO_UPDATE=0\nGUEST_CPUS=2")
    said = m.install("--auto-update")
    check("--auto-update: its one line, every other kept, the last without a newline too", read(conf),
          "PL_WINDOW=0000-0100\nGUEST_CPUS=2\nPL_AUTO_UPDATE=1\n")
    check("the plan says so before it is done",
          -1 < said.find("4. write PL_AUTO_UPDATE=1 to " + conf) < said.find("PL_AUTO_UPDATE is on"), True)
    has("and how to turn it off", said, "--no-auto-update")
    m.install("--auto-update")
    m.install()
    check("again, and a plain install, change nothing", read(conf), "PL_WINDOW=0000-0100\nGUEST_CPUS=2\nPL_AUTO_UPDATE=1\n")
    m.install("--no-auto-update")
    check("--no-auto-update takes that line out", read(conf), "PL_WINDOW=0000-0100\nGUEST_CPUS=2\n")
    os.unlink(conf)
    m.install("--plan")
    check("a plan writes nothing", read(conf), None)

    with open(os.path.join(ROOT, "docs", "power-loss.md"), encoding="utf-8") as f:
        lines = [line.strip() for line in f if "install.sh --auto-update" in line and line.startswith("mkdir")]
    check("the document has the one command", len(lines), 1)

    # an older checkout, whose install.sh knows nothing of the flag
    with open(os.path.join(SOURCE, "install.sh"), encoding="utf-8") as f:
        real = f.read()
    put("src/scripts/power-loss/install.sh", '#!/bin/sh\necho "usage: install.sh [--plan | --remove]" >&2\nexit 2\n')
    git(SRC, "commit", "-qam", "an older drill")
    older = git(SRC, "rev-parse", "HEAD")
    git(SRC, "push", "-qf", BARE, "main")
    home = os.path.join(TMP, "owner")
    checkout = os.path.join(home, "fleet-ops")
    subprocess.run(["git", "clone", "-q", BARE, checkout], env=ENV, check=True)
    put("src/scripts/power-loss/install.sh", real)
    newest = commit("the drill that can")
    env = dict(ENV, HOME=home, XDG_CONFIG_HOME=os.path.join(home, ".config"))
    held = os.path.join(home, ".local", "state", "fleet-power-loss", "lock")
    os.makedirs(os.path.dirname(held))
    with open(held, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        run = subprocess.Popen(["bash", "-c", lines[0]], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(1.5)
        check("it waits while a unit holds the drill's lock", (run.poll(), git(checkout, "rev-parse", "HEAD")), (None, older))
    out = run.communicate(timeout=120)[0]
    check("then it ends well: " + out[-300:], run.returncode, 0)

    def state():
        units = os.path.join(home, ".config", "systemd", "user")
        return (git(checkout, "rev-parse", "HEAD"), read(os.path.join(home, ".config", "fleet-power-loss", "conf")),
                sorted((n, read(os.path.join(units, n))) for n in os.listdir(units)))
    first = state()
    check("the checkout is main's and the update is on", first[:2], (newest, "PL_AUTO_UPDATE=1\n"))
    check("the units are written", [n for n, _ in first[2]], ["fleet-power-loss.service", "fleet-power-loss.timer"])
    done = subprocess.run(["bash", "-c", lines[0]], env=env, capture_output=True, text=True, timeout=120)
    check("a second time ends well and changes nothing", (done.returncode, state()), (0, first))
    git(checkout, "checkout", "-q", "-b", "other")
    commit("one more")
    done = subprocess.run(["bash", "-c", lines[0]], env=env, capture_output=True, text=True, timeout=120)
    check("on another branch it moves nothing", (done.returncode != 0, state()), (True, first))


for group in GROUPS:
    {"green": green, "files": files, "drill": drill, "install": install}[group]()
print("%d checks passed" % checks)
PY

python3 -B "$TMP/cases.py" "$ROOT" "$TMP/real"

# Each of these breaks one rule in a copy of the drill, and the cases of its
# group have to fail on it.
cat >"$TMP/plants.py" <<'PY'
import concurrent.futures, os, shutil, subprocess, sys

ROOT, TMP = sys.argv[1], sys.argv[2]
PLANTS = [
    ("update.py", "        if not well(r):\n", "        if False:\n", "green", "a red commit brought onto the machine"),
    ("update.py", '(("success",) if r["path"] in REQUIRED else WELL)', "WELL", "green", "a skipped verify taken for a checked commit"),
    ("update.py", '        if r["status"] != "completed":\n', "        if False:\n", "green", "a run still going read as ended"),
    ("update.py", '        if r is None or r["head_sha"] != new:\n', "        if False:\n", "green", "a commit nothing verified"),
    ("update.py", "    for path in REQUIRED:\n", "    for path in REQUIRED[:1]:\n", "green", "a push with no secret scan taken for green"),
    ("update.py", 'pushed = [r for r in found if r["event"] == "push"]', "pushed = found", "green", "a dispatched success taken for evidence"),
    ("update.py", "+ held:", ":", "green", "a dispatched failure forgotten"),
    ("update.py", 'r["head_sha"] == c and r["event"] == "push"', 'r["head_sha"] == c', "green", "a dispatch choosing the commit"),
    ("update.py", ' if order[r["head_sha"]] >= at]', "]", "green", "a failure on a commit that does not come in holding the one that does"),
    ("update.py", "newest.setdefault(r[\"path\"], r)\n",
     "r[\"head_sha\"] == new and newest.setdefault(r[\"path\"], r)\n", "green", "a failure below the commit forgotten"),
    ("update.py", 'if git(root, clock, "status", "--porcelain", "--untracked-files=no")[1]:', "if False:", "green",
     "a checkout with changes of its own moved"),
    ("update.py", '[1] != "main":', '[1] == "":', "green", "another branch of the owner's moved"),
    ("update.py", "ok=(0, 1))[0] != 0:", "ok=(0, 1))[0] > 99:", "green", "a history that is not a fast-forward taken for one"),
    ("update.py", '"core.hooksPath=/dev/null"', '"core.hooksPath=.git/hooks"', "green", "the checkout's hooks run"),
    ("update.py", "len(commits) > BEHIND", "len(commits) > 999", "green", "a checkout far behind moved"),
    ("update.py", "min(map(int, made))", 'int(git(root, clock, "show", "-s", "--format=%ct", old)[1])', "green",
     "a quiet main under scheduled runs that can never be brought in"),
    ("update.py", "    if hand:\n", "    if False:\n", "files", "a changed unit file brought in without install.sh"),
    ("update.py", r"(install\.sh|", "(nothing|", "files", "a changed install.sh not left to the owner"),
    ("update.py", '"update.pending"', '"update.other"', "files", "a machine switched off in between that never recovers"),
    ("update.py", 'pins(root, state, Clock(60), "--discard")', "pass", "files", "downloads left behind by a refusal"),
    ("install.sh", 'if [ "$got" != "$want" ]; then', "if false; then", "files", "a file kept that guest.lock does not pin"),
    ("pl.py", "    on = False\n    try:", "    on = True\n    try:", "drill", "an update nobody asked for"),
    ("pl.py", "< UPDATE_EVERY", "< 0", "drill", "an update at every start"),
    ("pl.py", "    if not fits(UPDATE_MINUTES):\n", "    if False:\n", "drill", "an update that runs into :05"),
    ("pl.py", "    if not owed and wall_stop(records(), harness()):\n", "    if False:\n", "drill",
     "a stop that is the owner's to clear, cleared by a move"),
    ("pl.py", "    theirs = lock(bench_lock())\n    if theirs is None:\n        return owed\n",
     '    theirs = lock(os.path.join(STATE, "another"))\n    if theirs is None:\n        return owed\n', "drill",
     "an update while the benchmark holds its lock"),
    ("pl.py", '    owed = os.path.exists(os.path.join(STATE, "update.pending"))\n', "    owed = False\n", "drill",
     "files owed and never put in place"),
    ("pl.py", 'return not word.startswith("settled ") if owed else word.startswith("updated ")', "return False", "drill",
     "units drilled by the old code after a move"),
    ("install.sh", "  set_auto 1\n", "  set_auto 0\n", "install", "a --auto-update that leaves it off"),
    ("install.sh", "awk '!/^[[:space:]]*PL_AUTO_UPDATE=/' \"$CONF\"", "cat \"$CONF\"", "install",
     "a setting joined to the owner's last line"),
]


def plant(n, name, old, new, group, what):
    where = os.path.join(TMP, "plant%d" % n)
    source = os.path.join(where, "source")
    shutil.copytree(os.path.join(ROOT, "scripts", "power-loss"), source, ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(source, name), encoding="utf-8") as f:
        text = f.read()
    if text.count(old) != 1:
        return "%s: what it breaks is in %s %d times, not once" % (what, name, text.count(old))
    with open(os.path.join(source, name), "w", encoding="utf-8") as f:
        f.write(text.replace(old, new))
    done = subprocess.run([sys.executable, "-B", os.path.join(TMP, "cases.py"), ROOT, os.path.join(where, "run"), source, group],
                          capture_output=True, text=True, timeout=600)
    shutil.rmtree(where, ignore_errors=True)
    if done.returncode == 0 or "FAIL " not in done.stderr:
        return "%s: not caught (%s)" % (what, done.stderr.strip()[-300:] or "the cases passed")
    return ""


with concurrent.futures.ThreadPoolExecutor(max_workers=max(2, os.cpu_count() or 2)) as pool:
    missed = [m for m in pool.map(lambda p: plant(p[0], *p[1]), enumerate(PLANTS)) if m]
if missed:
    sys.exit("FAIL\n  " + "\n  ".join(missed))
print("%d planted violations caught" % len(PLANTS))
PY
python3 -B "$TMP/plants.py" "$ROOT" "$TMP"
