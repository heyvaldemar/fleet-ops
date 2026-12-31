#!/usr/bin/env python3
"""pl.py - the power-loss drill, on the machine that runs the guests.

    pl.py run                 what the timer starts: gates, then one unit after
                              another from the queue until a gate shuts
    pl.py gates               the first gate that is shut, or "open"
    pl.py summary             one line per record
    pl.py images DIR          the images a template's compose files pin
    pl.py closed | probes     what the wall drops, what a guest has to try

ONE UNIT is one template in one new QEMU guest. The guest brings the newest
release up with the steps of the template's own workflow, writes markers, and
says it is ready. This process then sends SIGKILL to QEMU: no sync, no
shutdown, no container stopped. It starts the same guest from the same disk,
touches nothing, and records what came back.

The record is one line of JSON in STATE/records. Nothing here publishes it.

Settings, from the environment (the service reads the user's own file
~/.config/fleet-power-loss/conf):
    GUEST_CPUS GUEST_MEM_GIB GUEST_DISK_GIB  what a guest gets
    PL_PULL_BUDGET   Docker Hub image pulls allowed in six hours (60)
    PL_CACHE         0 turns off the image cache behind the wall
    PL_WINDOW        "HHMM-HHMM" in UTC; unset, any hour
    PL_ONLY          "KIND TEMPLATE": this unit and no other (CI)
    PL_RESTORE       0 runs no restore-time unit (restore.py,
                     docs/restore-time.md); unset, they run when no power-loss
                     unit is left
    PL_AUTO_UPDATE   1 brings this checkout to the newest green main between
                     units (update.py). Read from the file itself, off unless set
    GATE_*           a fact given in place of the machine's, for tests

Standard library only; it runs as python3 -I, as the user who installed it.
"""
import fcntl
import hashlib
import http.client
import http.server
import importlib.util
import json
import math
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
HOME = os.path.expanduser("~")
STATE = os.environ.get("PL_STATE") or os.path.join(HOME, ".local", "state", "fleet-power-loss")
BENCH_STATE = os.environ.get("ASB_STATE") or os.path.join(HOME, ".local", "state", "agent-security-benchmark")
CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")

OWNER = "heyvaldemar"
SUFFIX = "-traefik-letsencrypt-docker-compose"
CONTROLS = ("control-norestart", "control-lost", "control-sqlite", "control-fsync")
# The units that cut the power while rows are being written (guest.py).
WRITES = ("writing", "control-fsync")
KINDS = ("template", "writing", "restore") + CONTROLS
# The engines the drill writes into.
ENGINES = ("postgres", "mariadb", "mysql")
# How long the writer writes before the cut: under the 30 s the guest's kernel
# holds a dirty page, so what was not flushed is still in its memory.
WRITING_SECONDS = 20
# A unit that writes counts when this many commits were acknowledged and the
# last of them was no older than this at the cut.
MIN_ACKS, STALL_SECONDS = 20, 5
CONTROL_TEMPLATE = "wordpress"
# the control of a SQLite file needs an application that writes into one
CONTROL_TEMPLATES = {"control-sqlite": "vaultwarden", "control-fsync": "gitea"}
# The templates whose application the drill asks for a row of its own (apps.py).
SQLITE = ("forgejo", "homeassistant", "homebox", "uptime-kuma", "vaultwarden")
# What a record was asked. 2: those templates' own database, not a file alone.
LEVEL = 2
# The disk QEMU is given, QEMU's default mode. SIGKILL loses what the guest
# still held in memory; what it had handed to its disk stays, flushed or not,
# in this machine's page cache. A guest that dies, not a drive that lies.
QEMU_CACHE = "writeback"
# Seconds between the first markers and the power cut. A file written without
# fsync is safe only once the kernel has written its page back (held 30 s, then
# a 5 s period) and the journal that names it has committed, which Ubuntu's
# cloud image does every 30 s (commit=30). At 60 such a file was empty.
SETTLE_SECONDS = 90
# How long the machine that came back is given before the answer is "no".
RECOVERY_SECONDS = 900
TRIES = 3
PULL_WINDOW = 6 * 3600
RELEASE_TTL = 6 * 3600
CONSOLE_BYTES = 16 << 20
REPORT_BYTES = 4 << 20
LOW_DISK = 5 << 30
DISK_NEED_GIB = 50
CACHE_LIMIT_GIB = 80
# The minute of every hour at which the benchmark's timer asks its queue (its
# local/linux/asb-night.timer). It does not wait for a held lock, it skips the
# hour, so no unit here is allowed to reach that minute.
BENCH_ASKS_AT = 5
# What a unit may still take after its time is up: the guest goes, the logs are kept.
END_MARGIN = 3 * 60
# What bringing the checkout forward may take, and how often it is tried. It is
# held to the same rule as a unit: over before the benchmark asks.
UPDATE_MINUTES = 15
UPDATE_EVERY = 3600
# A restore unit's guest shuts down by itself, its stack stopped as on any server.
CLEAN_OFF_SECONDS = 600
# What a unit is expected to take when this decides whether it is over before
# that minute: the longest that was measured, with room. Of the same template's
# units, or for a template with none yet, of any template's.
OWN_ROOM, OTHERS_ROOM = 1.5, 2
NO_DRILL = "no tests/dr-drill.sh in this release: nothing of the template's own writes the markers"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")


def utc(at=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def say(text):
    print(utc(), text, flush=True)


def read_json(path, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def write_json(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(doc, f, sort_keys=True)
        f.write("\n")
    os.replace(path + ".tmp", path)


def status(**pairs):
    path = os.path.join(STATE, "status.json")
    doc = read_json(path, {})
    doc.update(pairs, at=utc())
    write_json(path, doc)


def harness():
    """What a record was made with. A control is only good for this much."""
    h = hashlib.sha256()
    for name in ("pl.py", "guest.py", "apps.py", "wall.sh", "guest.lock", "restore.py", "restore-queue.tsv"):
        with open(os.path.join(HERE, name), "rb") as f:
            h.update(name.encode() + b"\0" + f.read() + b"\0")
    return h.hexdigest()[:12]


def restore():
    """restore.py, from beside this file: python3 -I does not look there."""
    spec = importlib.util.spec_from_file_location("restore", os.path.join(HERE, "restore.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- the queue, the records, the pull budget ---------------------------------
def queue(path=None):
    """[(template, minutes)] in the queue's order."""
    out = []
    with open(path or os.path.join(HERE, "queue.tsv"), encoding="utf-8") as f:
        for number, line in enumerate(f, 1):
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.rstrip("\n").split("\t")
            if len(fields) != 2 or not NAME.fullmatch(fields[0]) or not re.fullmatch(r"[1-9][0-9]{1,2}", fields[1]):
                sys.exit("queue.tsv:%d: template and minutes, tab separated" % number)
            if fields[0] in [t for t, _ in out]:
                sys.exit("queue.tsv:%d: %s is on the queue twice" % (number, fields[0]))
            out.append((fields[0], int(fields[1])))
    return out


def records(directory=None):
    directory = directory or os.path.join(STATE, "records")
    out = []
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        if name.endswith(".json"):
            rec = read_json(os.path.join(directory, name), None)
            if isinstance(rec, dict) and rec.get("kind") in KINDS:
                out.append(rec)
    return out


def wall_stop(recs, made_with):
    """Why no guest may start, or "": a unit made by this harness did not show
    its wall standing. Where a guest may see the network around it, no other one
    starts until the owner has looked, so this holds from one start to the next."""
    for r in recs:
        if r.get("wall_open") and r.get("harness") == made_with:
            return ("unit %s (%s, %s) did not show the wall standing; once you know why, rename records/%s.json "
                    "to end in .looked-at" % (r.get("unit"), r.get("kind"), r.get("template"), r.get("unit")))
    return ""


def control_state(recs, kind, made_with):
    """"ok" when this control has been flagged by this harness, "bad" when it
    was measured and passed as healthy, "unmeasured" when its tries are used up
    and none measured anything, else "due"."""
    tried = 0
    for r in recs:
        if r.get("kind") != kind or r.get("harness") != made_with:
            continue
        if r.get("result") == "measured":
            return "ok" if r.get("control_ok") else "bad"
        tried += 0 if r.get("rate_limited") else 1
    return "unmeasured" if tried >= TRIES else "due"


def template_done(recs, template, release, kind="template"):
    tried = 0
    for r in recs:
        if r.get("kind") != kind or r.get("template") != template or r.get("release") != release:
            continue
        if template in SQLITE and r.get("level", 1) < LEVEL:
            continue  # made before the drill looked at this template's database
        if (r.get("markers") or {}).get("file_settled") is False and r.get("settle_seconds", SETTLE_SECONDS) < SETTLE_SECONDS:
            continue  # the settled file may not have been committed yet: ask again
        if r.get("result") == "measured" or r.get("final"):
            return True
        tried += 0 if r.get("rate_limited") else 1
    return tried >= TRIES


def served(recs, template):
    """Whether a unit has read a server's database of this template: there is
    something to write into."""
    return template not in SQLITE and any(
        r.get("kind") == "template" and r.get("template") == template and r.get("result") == "measured"
        and (r.get("database") == "server" or (r.get("markers") or {}).get("db_settled") is not None) for r in recs)


def budget_left(pulls, now, budget):
    return budget - sum(p["count"] for p in pulls if now - p["at"] < PULL_WINDOW)


def bench_unit():
    return os.path.join(CONFIG, "systemd", "user", "asb-night.service")


def until_ask(now):
    """Seconds from `now` to the benchmark's next ask."""
    return (BENCH_ASKS_AT * 60 - now) % 3600


def fits(minutes, now=None):
    """Whether a unit that takes this long is over before the benchmark next
    asks. A machine without the benchmark has nobody to keep the lock free for."""
    if not os.path.isfile(bench_unit()):
        return True
    now = time.time() if now is None else now
    return minutes * 60 + END_MARGIN <= until_ask(now)


def window_end(limit, now):
    """When, on time.monotonic's clock, a unit that was let in on less than its
    limit has to be stopped for the benchmark's ask. None when its whole limit
    is over in time: then nothing but the limit itself ends it."""
    return None if fits(limit, now) else time.monotonic() + until_ask(now) - END_MARGIN


def cut_path():
    """The units the window stopped and that have not been measured since."""
    return os.path.join(STATE, "cut.json")


def expected(recs, cut, kind, template, limit):
    """Minutes to keep before the benchmark's ask when a unit of this starts.
    Never more than its limit, which is also what it needs when nothing of its
    kind was measured, or when the window has stopped it since."""
    if "%s %s" % (kind, template) in cut:
        return limit
    measured = [r for r in recs if r.get("kind") == kind and r.get("result") == "measured" and r.get("minutes")]
    own = [r["minutes"] for r in measured if r.get("template") == template]
    if own:
        return min(limit, math.ceil(max(own) * OWN_ROOM))
    if measured:
        return min(limit, max(r["minutes"] for r in measured) * OTHERS_ROOM)
    return limit


def pick(rows, recs, made_with, release_of, new_pulls, left, in_time=lambda minutes: True, cut=()):
    """("unit", kind, template, release, minutes) | ("stop", why) |
    ("wait", why) | ("empty",)."""
    minutes = dict(rows)
    why = wall_stop(recs, made_with)
    if why:
        return ("stop", why)
    for kind in CONTROLS:
        state = control_state(recs, kind, made_with)
        if state == "bad":
            return ("stop", "%s was not flagged by this harness: nothing it says of a template can be trusted" % kind)
        if state == "unmeasured":
            return ("stop", "%s: %d tries measured nothing, and no template is believed until it is flagged" % (kind, TRIES))
        if state == "due":
            template = CONTROL_TEMPLATES.get(kind, CONTROL_TEMPLATE)
            release = release_of(template)
            if release is None:
                return ("wait", "the release of the controls' template cannot be read")
            limit = minutes.get(template, minutes.get(CONTROL_TEMPLATE, 45))
            if not in_time(expected(recs, cut, kind, template, limit)):
                return ("wait", "%s would not be over before the benchmark asks at :%02d" % (kind, BENCH_ASKS_AT))
            if new_pulls(template, release) > left:
                return ("wait", "the pull budget of this six hours is used up")
            return ("unit", kind, template, release, limit)
    over = late = 0
    # template units come first; then, where it has a server's database, the cut while
    # writing. Whichever has to wait for time or pulls is passed over, not waited for
    units_left = [("template", t, m) for t, m in rows] + [("writing", t, m) for t, m in rows if served(recs, t)]
    for kind, template, limit in units_left:
        release = release_of(template)
        if release is None or template_done(recs, template, release, kind):
            continue
        if not in_time(expected(recs, cut, kind, template, limit)):
            late += 1
            continue
        if new_pulls(template, release) > left:
            over += 1
            continue
        return ("unit", kind, template, release, limit)
    if late:
        return ("wait", "%d unit(s) would not be over before the benchmark asks at :%02d" % (late, BENCH_ASKS_AT))
    if over:
        return ("wait", "%d unit(s) wait for the pull budget of the next six hours" % over)
    return ("empty",)


# --- the template ------------------------------------------------------------
def newest(refs):
    """The highest vX.Y.Z of `git ls-remote --tags --refs` output."""
    tags = [ref.rsplit("/", 1)[-1] for ref in refs.split() if ref.startswith("refs/tags/")]
    found = [(tuple(int(n) for n in m.groups()), t) for t in tags for m in [TAG.fullmatch(t)] if m]
    return max(found)[1] if found else None


def release_of(template):
    path = os.path.join(STATE, "releases.json")
    known = read_json(path, {})
    entry = known.get(template)
    if entry and time.time() - entry["at"] < RELEASE_TTL:
        return entry["tag"]
    try:
        said = subprocess.run(["git", "ls-remote", "--tags", "--refs", "https://github.com/%s/%s%s" % (OWNER, template, SUFFIX)],
                              capture_output=True, text=True, timeout=60, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return None
    tag = newest(said.stdout) if said.returncode == 0 else None
    if tag:
        known[template] = {"at": time.time(), "tag": tag}
        write_json(path, known)
    return tag


def source(template, release):
    """The release's tree on this disk, fetched once."""
    directory = os.path.join(STATE, "src", "%s-%s" % (template, release))
    if os.path.isdir(os.path.join(directory, "tree")):
        return os.path.join(directory, "tree")
    shutil.rmtree(directory, ignore_errors=True)
    os.makedirs(os.path.join(directory, "unpack"))
    archive = os.path.join(directory, "src.tar.gz")
    url = "https://github.com/%s/%s%s/archive/refs/tags/%s.tar.gz" % (OWNER, template, SUFFIX, release)
    with urllib.request.urlopen(url, timeout=120) as r, open(archive, "wb") as f:
        f.write(r.read(50 << 20))
    with tarfile.open(archive) as t:
        if hasattr(tarfile, "data_filter"):
            t.extractall(os.path.join(directory, "unpack"), filter="data")
        else:
            for m in t.getmembers():
                if not (m.isfile() or m.isdir()) or m.name.startswith("/") or ".." in m.name.split("/"):
                    sys.exit("an archive entry this Python cannot extract safely: %r" % m.name[:80])
            t.extractall(os.path.join(directory, "unpack"))
    top = os.listdir(os.path.join(directory, "unpack"))
    os.rename(os.path.join(directory, "unpack", top[0]), os.path.join(directory, "tree"))
    os.rmdir(os.path.join(directory, "unpack"))
    os.unlink(archive)
    return os.path.join(directory, "tree")


INNER = re.compile(r"\$\{([A-Za-z0-9_]+)(?::?-([^${}]*))?\}")


def images(tree):
    """Every image the compose files pin, the nested ${VAR:-default} resolved."""
    env = {}
    example = os.path.join(tree, ".env.example")
    if os.path.isfile(example):
        with open(example, encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#") and key.endswith(("_IMAGE_TAG", "_IMAGE_VERSION", "_IMAGE")):
                    env[key.strip()] = value.strip()
    out = []
    for name in sorted(os.listdir(tree)):
        if not name.endswith((".yml", ".yaml")):
            continue
        with open(os.path.join(tree, name), encoding="utf-8") as f:
            for line in f:
                m = re.match(r"(?:image:\s*|[A-Za-z0-9_-]+:\s*&[A-Za-z0-9_-]+\s+)(.+)$", line.strip())
                if not m or line.strip().startswith("#"):
                    continue
                ref = m.group(1).strip().strip("\"'")
                for _ in range(8):
                    ref = INNER.sub(lambda g: env.get(g.group(1)) or (g.group(2) or ""), ref)
                if re.fullmatch(r"[a-z0-9][A-Za-z0-9._/:@-]+", ref) and (":" in ref or "/" in ref) and ref not in out:
                    out.append(ref)
    return out


def from_hub(ref):
    name = ref.split("@")[0]
    head = name.split("/", 1)[0]
    return not ("/" in name and ("." in head or ":" in head)) or head == "docker.io"


def cached():
    return set(read_json(os.path.join(STATE, "cached.json"), []))


def cache_on():
    return os.environ.get("PL_CACHE", "1") != "0" and os.path.isfile(os.path.join(STATE, "tools", "registry"))


def pulls_of(tree):
    hub = [r for r in images(tree) if from_hub(r)]
    return [r for r in hub if not cache_on() or r not in cached()]


def drilled(tree):
    return os.path.isfile(os.path.join(tree, "tests", "dr-drill.sh"))


def engine(tree):
    """The database engine the release's drill workflow names, or ""."""
    try:
        with open(os.path.join(tree, ".github", "workflows", "dr-drill.yml"), encoding="utf-8") as f:
            said = re.search(r"^\s*DB_ENGINE:[ \t]*[\"']?([a-z]*)", f.read(), re.M)
    except OSError:
        return ""
    return said.group(1) if said else ""


def cost(template, release):
    """New Docker Hub pulls of this unit. A release that cannot be fetched
    costs nothing here: its unit records why, and after three it is passed by."""
    try:
        tree = source(template, release)
        return len(pulls_of(tree)) if drilled(tree) else 0
    except (Exception, SystemExit):
        return 0


# --- the gates ---------------------------------------------------------------
def power():
    base = os.environ.get("GATE_POWER_DIR", "/sys/class/power_supply")
    own_battery = False
    for name in os.listdir(base) if os.path.isdir(base) else []:
        def fact(key, supply=name):
            try:
                with open(os.path.join(base, supply, key), encoding="utf-8") as f:
                    return f.read().strip()
            except OSError:
                return ""
        if fact("type") == "Battery":
            own_battery = own_battery or fact("scope") != "Device"
        elif fact("online") in ("1", "2"):
            return "ac"
    return "battery" if own_battery else "ac"


def other_guests():
    given = os.environ.get("GATE_GUESTS")
    if given is not None:
        return given
    found = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/comm" % pid, encoding="utf-8") as f:
                name = f.read().strip()
        except OSError:
            continue
        if name.startswith(("qemu-system-", "qemu-kvm", "VirtualBoxVM", "VBoxHeadless", "vmware-vmx", "firecracker", "cloud-hyperviso", "crosvm")):
            found.append(name)
    return " ".join(found)


def bench_busy():
    """Why the benchmark's queue keeps this one waiting, or "". Its queue comes
    first: this machine is this drill's only when that one has nothing due.
    Asked of the benchmark's own night.py, which only reads."""
    given = os.environ.get("GATE_BENCH")
    if given is not None:
        return "" if given == "empty" else "the benchmark's queue is not empty"
    try:
        with open(bench_unit(), encoding="utf-8") as f:
            found = re.search(r"^ExecStart=(.+)/local/linux/run\.sh\s*$", f.read(), re.M)
    except FileNotFoundError:
        return ""
    if not found:
        return "the benchmark's service is installed and cannot be read"
    env = dict(os.environ)
    try:
        with open(os.path.join(CONFIG, "agent-security-benchmark", "linux.conf"), encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and re.fullmatch(r"[A-Z_]+", key):
                    env[key] = value.strip("\"'")
    except FileNotFoundError:
        pass
    night = os.path.join(found.group(1), "local", "linux", "night.py")
    listed = env.get("QUEUE") or os.path.join(found.group(1), "local", "linux", "queue.tsv")
    said = subprocess.run([sys.executable, "-I", "-B", night, "next", listed, os.path.join(BENCH_STATE, "records"),
                           os.path.join(BENCH_STATE, "linux", "tries")], capture_output=True, text=True, timeout=60, env=env)
    if said.returncode == 0 and said.stdout.strip() == "empty":
        return ""
    return "the benchmark's queue is not empty"


def mem_available_gib():
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            return int(re.search(r"MemAvailable:\s+(\d+)", f.read()).group(1)) // 1048576
    except (OSError, AttributeError):
        return 0


def guest_size():
    """(cpus, memory GiB, disk GiB): the machine less what it keeps to run."""
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            total = int(re.search(r"MemTotal:\s+(\d+)", f.read()).group(1)) // 1048576
    except (OSError, AttributeError):
        total = 20
    cpus = int(os.environ.get("GUEST_CPUS") or max(2, min(8, (os.cpu_count() or 4) - 2)))
    return (cpus, int(os.environ.get("GUEST_MEM_GIB") or max(4, min(16, total - 4))),
            int(os.environ.get("GUEST_DISK_GIB") or 60))


def can_wall():
    path = os.environ.get("PATH", "") + ":/usr/sbin:/sbin"
    if any(not shutil.which(c, path=path) for c in ("slirp4netns", "nft", "setpriv", "ip", "unshare")):
        return False
    try:
        closed()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return False
    return os.access("/dev/net/tun", os.R_OK | os.W_OK) and subprocess.run(
        ["unshare", "--user", "--map-root-user", "--net", "true"], capture_output=True).returncode == 0


def gates(now=None):
    """The first gate that is shut, in words, or ""."""
    window = os.environ.get("PL_WINDOW")
    if window:
        m = re.fullmatch(r"([0-2]\d[0-5]\d)-([0-2]\d[0-5]\d)", window)
        if not m:
            return "PL_WINDOW is not HHMM-HHMM"
        at = now or os.environ.get("GATE_NOW") or time.strftime("%H%M", time.gmtime())
        if not m.group(1) <= at < m.group(2):
            return "outside the window (%s UTC)" % window
    if (os.environ.get("GATE_POWER") or power()) != "ac":
        return "not on mains power"
    if other_guests():
        return "another guest is running"
    cpus, mem, disk = guest_size()
    os.makedirs(STATE, exist_ok=True)
    free = int(os.environ.get("GATE_DISK_GIB") or shutil.disk_usage(STATE).free >> 30)
    need = int(os.environ.get("PL_DISK_NEED_GIB") or DISK_NEED_GIB)
    if free < need:
        return "%d GiB of disk are free and %d are needed" % (free, need)
    available = int(os.environ.get("GATE_MEM_GIB") or mem_available_gib())
    if available < mem + 1:
        return "%d GiB of memory are available and %d are needed" % (available, mem + 1)
    kvm = os.environ.get("GATE_KVM") or ("yes" if os.access("/dev/kvm", os.R_OK | os.W_OK) else "no")
    if kvm != "yes":
        return "this user cannot use /dev/kvm"
    if (os.environ.get("GATE_WALL") or ("yes" if can_wall() else "no")) != "yes":
        return "this user cannot raise the wall the guest runs behind"
    busy = bench_busy()
    if busy:
        return busy
    net = os.environ.get("GATE_NET")
    if not net:
        net = "up" if subprocess.run(["curl", "-s", "-o", "/dev/null", "-m", "10", "--head", "https://github.com"]).returncode == 0 else "down"
    if net != "up":
        return "no network"
    return ""


# --- the wall ----------------------------------------------------------------
def wall_list(what):
    """`closed` or `probes`, as the benchmark's night.py reads them off this
    machine: the file guest.lock pins. Half a list would be a wall with a hole
    nobody knows of, so anything but a whole answer is an error."""
    helper = os.path.join(STATE, "tools", "night.py")
    said = subprocess.run([sys.executable, "-I", "-B", helper, what], capture_output=True, text=True, timeout=60, check=True)
    if not said.stdout.strip():
        raise ValueError("an empty list of addresses")
    return said.stdout.strip()


def closed():
    """What the wall drops: every range that is not the internet's, and every
    network this machine is connected to."""
    return wall_list("closed").split(", ")


def probes():
    """What a guest has to try, to show that the wall stands."""
    return wall_list("probes").split()


class Ear:
    """Two ports on this machine's own loopback. Every connection that reaches
    them is counted, whether or not it says anything; during a unit those may
    only be this process's own two requests."""

    def __init__(self):
        self.sent = []
        self.heard = []
        self.connections = []
        heard, connections = self.heard, self.connections

        class Server(http.server.ThreadingHTTPServer):
            def verify_request(self, request, client_address):
                connections.append(1)
                return True

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                heard.append(self.path[:200])
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"heard")

            def log_message(self, *a):
                pass

        first, *others = os.environ.get("EAR_ON", "127.0.0.1").split()
        self.servers = [Server((first, 0), Handler) for _ in range(2)]
        self.ports = [s.server_address[1] for s in self.servers]
        self.servers += [Server((a, p), Handler) for a in others for p in self.ports]
        for s in self.servers:
            threading.Thread(target=s.serve_forever, daemon=True).start()

    def control(self, token, when):
        """One of this process's own requests: proof that the ears hear."""
        path = "/control-%s-%s" % (when, token)
        self.sent.append(path)
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (self.ports[0], path), timeout=5) as r:
            r.read()

    def others(self):
        """(every one of this process's own requests arrived, what else reached here)"""
        strangers = [h for h in self.heard if h not in self.sent]
        silent = len(self.connections) - len(self.sent) - len(strangers)
        return all(self.heard.count(c) == 1 for c in self.sent), strangers + ["a connection with no request"] * max(0, silent)

    def close(self):
        for s in self.servers:
            s.shutdown()
            s.server_close()


def stopped(wall_json, name):
    """The addresses the wall wrote down as tried, from nft's own list."""
    try:
        with open(wall_json, encoding="utf-8") as f:
            sets = [x["set"] for x in json.load(f)["nftables"] if "set" in x]
        return {e if isinstance(e, str) else e["elem"]["val"] for s in sets if s["name"] == name for e in s.get("elem", [])}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def wall_says(wanted, tried, tried_end, control, others, answered, reported):
    """(what the record says of the wall, whether it was shown to stand). The
    proof is the host's own: the rules wrote every try down, in both lives, and
    nothing reached this machine. A second life that reported has to have been
    tried too; one that did not is not a measurement anyway."""
    said = {"probes": len(wanted), "stopped_first_boot": len(tried & set(wanted)),
            "stopped_second_boot": len(tried_end & set(wanted)), "reached_this_machine": len(others)}
    proven = set(wanted) <= tried and (not reported or set(wanted) <= tried_end)
    return said, bool(control and not others and not answered and proven)


# --- one guest ---------------------------------------------------------------
class Guest:
    """One boot of the unit's machine, from power on to power off."""

    def __init__(self, directory, logs, boot, ports):
        self.directory, self.logs, self.boot = directory, logs, boot
        self.report = os.path.join(directory, "report.%d" % boot)
        cpus, mem, _ = guest_size()
        tools = os.path.join(STATE, "tools", "tools.tar")
        pidfile = os.path.join(directory, "qemu.pid")
        if os.path.exists(pidfile):
            os.unlink(pidfile)
        command = [
            "bash", os.path.join(HERE, "wall.sh"), directory, "%d %d" % tuple(ports),
            "qemu-system-x86_64", "-name", "pl-guest", "-nodefaults", "-no-user-config", "-no-reboot", "-display", "none",
            "-machine", "q35,accel=kvm", "-cpu", "host,model-id=guest", "-smp", str(cpus), "-m", "%dG" % mem,
            "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
            "-pidfile", pidfile,
            "-chardev", "stdio,id=console,signal=off", "-serial", "chardev:console",
            "-chardev", "file,id=report,path=" + self.report,
            "-device", "virtio-serial-pci", "-device", "virtserialport,chardev=report,name=pl.report",
            "-device", "virtio-rng-pci",
            "-netdev", "user,id=net0,ipv6=off", "-device", "virtio-net-pci,netdev=net0,romfile=",
            "-drive", "if=none,id=disk,file=%s,format=qcow2,cache=%s,discard=unmap" % (os.path.join(directory, "disk.qcow2"), QEMU_CACHE),
            "-device", "virtio-blk-pci,drive=disk,serial=pl-disk,bootindex=1",
            "-drive", "if=none,id=input,file=%s,format=raw,readonly=on" % os.path.join(directory, "input.tar"),
            "-device", "virtio-blk-pci,drive=input,serial=pl-input",
            "-drive", "if=none,id=tools,file=%s,format=raw,readonly=on" % tools,
            "-device", "virtio-blk-pci,drive=tools,serial=pl-tools",
            "-blockdev", "driver=vvfat,node-name=seed,dir=%s,label=cidata,read-only=on" % os.path.join(directory, "seed"),
            "-device", "virtio-blk-pci,drive=seed,serial=pl-seed",
        ]
        env = dict(os.environ)
        if cache_on():
            env["PL_REGISTRY_BIN"] = os.path.join(STATE, "tools", "registry")
            env["PL_REGISTRY_CONF"] = os.path.join(directory, "registry.yml")
        self.console = os.path.join(logs, "console.%d.log" % boot)
        self.pidfile = pidfile
        self.started = time.monotonic()
        self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, env=env, start_new_session=True)
        self.reader = threading.Thread(target=self._keep, daemon=True)
        self.reader.start()
        self._offset = 0
        self._partial = b""
        self.stopped = False

    def _keep(self):
        """The guest's words, as many as fit; the rest is read and thrown away."""
        kept = 0
        with open(self.console, "wb") as f:
            while True:
                data = self.process.stdout.read1(65536)
                if not data:
                    return
                if kept < CONSOLE_BYTES:
                    f.write(data[:CONSOLE_BYTES - kept])
                    f.flush()
                    kept += len(data)

    def events(self):
        """(seconds since power on, event) for each new line of the report.
        The guest wrote it, so anything that is not one short object is left."""
        try:
            with open(self.report, "rb") as f:
                f.seek(self._offset)
                data = f.read(REPORT_BYTES)
        except OSError:
            return []
        if self._offset > REPORT_BYTES:
            return []
        self._offset += len(data)
        lines = (self._partial + data).split(b"\n")
        self._partial = lines.pop()[-65536:]
        out = []
        for line in lines:
            try:
                doc = json.loads(line[:65536])
            except ValueError:
                continue
            if isinstance(doc, dict) and isinstance(doc.get("event"), str):
                out.append((time.monotonic() - self.started, doc))
        return out

    def alive(self):
        return self.process.poll() is None

    def trouble(self):
        """Why the guest has to stop now, or "". Its report file has no cap of
        its own and its disk grows in this machine's, so both are watched for
        as long as QEMU runs."""
        try:
            if os.path.getsize(self.report) > REPORT_BYTES:
                return "flood"
        except OSError:
            pass
        return "disk_full" if shutil.disk_usage(STATE).free < LOW_DISK else ""

    def power_cut(self):
        """SIGKILL to QEMU itself. The wall around it stays to write down what
        it saw."""
        with open(self.pidfile, encoding="utf-8") as f:
            os.kill(int(f.read().strip()), signal.SIGKILL)

    def stop(self):
        """The guest has to stop now, not at the end of a wait. QEMU alone is
        killed, so the wall still writes down what it saw."""
        if self.stopped:
            return
        self.stopped = True
        try:
            self.power_cut()
        except ProcessLookupError:
            pass  # QEMU is gone already and the wall is writing up
        except (OSError, ValueError):
            if self.alive():
                os.killpg(self.process.pid, signal.SIGKILL)

    def end(self, seconds=30):
        """Wait for the machine to be off, under the same limits as before."""
        until = time.monotonic() + seconds
        while self.alive():
            if time.monotonic() > until or self.trouble():
                self.stop()
                break
            time.sleep(0.2)
        try:
            self.process.wait(30)
        except subprocess.TimeoutExpired:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()
        self.reader.join(10)
        for name, to in (("wall.json", "wall.%d.json"), ("registry.log", "registry.%d.log")):
            path = os.path.join(self.directory, name)
            if os.path.exists(path):
                shutil.copy(path, os.path.join(self.logs, to % self.boot))
        if os.path.exists(self.report):
            with open(self.report, "rb") as f, open(os.path.join(self.logs, "report.%d.jsonl" % self.boot), "wb") as to:
                to.write(f.read(REPORT_BYTES))


USER_DATA = """#cloud-config
# The guest's one instruction: take the harness off the input disk and bring the
# template up. No way to log in is set, so nobody can.
ssh_pwauth: false
package_update: false
package_upgrade: false
runcmd:
  - [systemctl, mask, --now, serial-getty@ttyS0.service]
  # never a second time on the same disk: the second life has to be left alone
  - [bash, -c, "exec >/dev/ttyS0 2>&1; [ -e /var/lib/pl/armed-once ] || { mkdir -p /opt/pl && tar -xf /dev/disk/by-id/virtio-pl-input -C /opt/pl && python3 /opt/pl/harness/guest.py arm; }"]
"""


def make_input(directory, tree, conf, order=None):
    """The disk the guest reads its work from: the harness, the release's tree
    and, for the second boot, what to look for."""
    staging = os.path.join(directory, "staging")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(os.path.join(staging, "harness"))
    for name in ("guest.py", "apps.py", "restore.py"):
        shutil.copy(os.path.join(HERE, name), os.path.join(staging, "harness", name))
    write_json(os.path.join(staging, "harness", "env.json"), conf)
    shutil.copytree(tree, os.path.join(staging, "template"), symlinks=True)
    if order is not None:
        write_json(os.path.join(staging, "order.json"), order)
    with tarfile.open(os.path.join(directory, "input.tar"), "w") as t:
        for name in sorted(os.listdir(staging)):
            t.add(os.path.join(staging, name), arcname=name)
    shutil.rmtree(staging)


def verdict(kind, armed, seen):
    """What one unit found, from what the guest said before and after the power
    cut. `seen` maps an event's name to (seconds since power on, event)."""
    report = seen.get("report", (0, {}))[1]
    healthy = seen.get("healthy")
    http_ = seen.get("http")

    def since(entry):
        at, event = entry
        return round(at - max(0.0, event.get("uptime", 0) - event.get("since", event.get("uptime", 0))), 1)

    want_http = bool(armed.get("app_url"))
    came_up = bool(report.get("healthy")) and (bool(report.get("http")) or not want_http)
    markers = {k: report.get("markers", {}).get(k) for k in ("db_settled", "db_last", "file_settled", "file_last")}
    # A server's database is asked for both rows. A SQLite file has to be sound
    # and hold the settled row; its last row is recorded and not judged, as the
    # last file is, because the application chose when a commit reaches the disk.
    database = "server" if armed.get("db") else "sqlite" if armed.get("sqlite") else "not_checked"
    integrity = None
    if database == "sqlite":
        integrity = report.get("integrity") if report.get("integrity") in ("ok", "damaged", "absent") else "unknown"
    owed = {"server": ["db_settled", "db_last"], "sqlite": ["db_settled"]}.get(database, [])
    owed += ["file_settled"] if armed.get("marker_file") else []
    for name in ("db_settled", "db_last", "file_settled", "file_last"):
        if not (database != "not_checked" if name.startswith("db") else armed.get("marker_file")):
            markers[name] = None
    if not owed:
        data = "not_checked"
    elif integrity in ("damaged", "absent") or any(markers[n] is False for n in owed):
        data = "lost"
    elif integrity == "unknown" or any(markers[n] is not True for n in owed):
        data = "unknown"
    else:
        data = "intact"
    writing = None
    if kind in WRITES:
        told = report.get("writing") if isinstance(report.get("writing"), dict) else {}
        acked, present = armed.get("acked", 0), told.get("present")
        if type(present) is not int or not 0 <= present <= acked:
            present = None
        writing = {"acked": acked, "present": present, "lost": None if present is None else acked - present}
        if writing["lost"]:
            data = "lost"
        elif present is None and data == "intact":
            data = "unknown"
    said = report.get("files") if isinstance(report.get("files"), dict) else {}
    files = {k: v for k, v in said.items() if k in ("settled", "synced", "last")
             and v in ("held", "absent", "empty", "other", "unreadable")}
    failed = report.get("failed") if isinstance(report.get("failed"), list) else []
    out = {"came_up": came_up, "data": data, "markers": markers, "failed": failed, "database": database,
           "integrity": integrity, "files": files or None,
           "seconds_boot": round(seen["booted"][0], 1) if "booted" in seen else None,
           "seconds_to_healthy": since(healthy) if healthy and report.get("healthy") else None,
           "seconds_to_http": since(http_) if http_ and report.get("http") else None,
           "reason": str(report.get("reason", ""))[:200]}
    if not report:
        out["reason"] = "the machine did not come back far enough to report"
        out["data"] = "unknown" if owed else "not_checked"
    if writing:
        out["writing"] = writing
    removed = bool(seen.get("tampered", (0, {}))[1].get("removed"))
    if kind == "control-norestart":
        out["control_ok"] = bool(report) and not came_up and bool(failed)
    elif kind == "control-lost":
        # the file that was taken away is named absent, not merely "not there"
        out["control_ok"] = came_up and data == "lost" and removed and files.get("settled") == "absent"
    elif kind == "control-sqlite":
        # the row is missed in a sound database whose file beside it is held
        out["control_ok"] = (came_up and data == "lost" and removed and integrity == "ok"
                             and markers["db_settled"] is False and markers["file_settled"] is True)
    elif kind == "control-fsync":
        # rows acknowledged with fsync off are the ones that have to be missed
        if writing["present"] is None:
            out.update(result="not_measured", reason="the writer's rows could not be counted after the cut")
        else:
            out["control_ok"] = writing["lost"] > 0
    if any(isinstance(f, dict) and f.get("service") == "docker" and f.get("state") == "not answering" for f in failed):
        # Nobody could ask what came back. That is not the template failing and
        # not a lost row; totals() counts it on its own.
        out.pop("control_ok", None)
        out.update(result="not_measured", docker_silent=True, came_up=None, data="unknown",
                   reason="Docker did not answer after the power cut")
    return out


def boot_cycle(console):
    """The line of a boot's console where systemd dropped a job to break an
    ordering cycle, or "". Which job it drops differs from boot to boot."""
    try:
        with open(console, "rb") as f:
            for line in f:
                if b"systemd[1]:" in line and b"to break ordering cycle" in line:
                    return line.decode("utf-8", "replace").strip()[:200]
    except OSError:
        pass
    return ""


def follow(guest, deadline, until, logs_out=None, on=None):
    """Read the guest's events until `until` says one of them ends the wait, the
    guest powers off, or the deadline passes. Returns {event: (seconds, doc)}."""
    seen = {}
    while True:
        alive = guest.alive()
        for at, doc in guest.events():
            if doc["event"] == "log":
                if logs_out is not None:
                    logs_out.write("%s: %s\n" % (str(doc.get("service"))[:64], str(doc.get("line"))[:300]))
                continue
            seen[doc["event"]] = (at, doc)
            if on:
                on(doc)
            if until(doc):
                return seen
        if not alive:
            return seen
        trouble = "deadline" if time.monotonic() > deadline else guest.trouble()
        if trouble:
            guest.stop()
            seen[trouble] = (time.monotonic() - guest.started, {})
            return seen
        time.sleep(0.2)


def acks(guest, top=0, at=None):
    """(the highest number the guest's writer was told is committed, when it got
    here), with what the guest has said since."""
    for _, doc in guest.events():
        n = doc.get("n")
        if doc["event"] == "ack" and type(n) is int and top < n <= 10 ** 7:
            top, at = n, time.monotonic()
    return top, at


def let_write(guest, seconds, deadline):
    """Read the writer's numbers while it writes."""
    top, at = 0, None
    until = min(time.monotonic() + seconds, deadline)
    while time.monotonic() < until and guest.alive() and not guest.trouble():
        top, at = acks(guest, top, at)
        time.sleep(0.05)
    return top, at


def registry_config(store):
    """The image cache: one listener, on the loopback of the namespace the guest
    runs in, and one place it asks, Docker Hub. It runs behind the guest's wall."""
    return ("version: 0.1\nlog:\n  level: warn\nstorage:\n  filesystem:\n    rootdirectory: %s\n"
            "http:\n  addr: 127.0.0.1:5000\nproxy:\n  remoteurl: https://registry-1.docker.io\n  ttl: 0s\n" % store)


def one_unit(kind, template, release, minutes, window=None, job=None):
    """One unit. `job` is a restore unit's: its guest shuts down cleanly instead
    of losing power, the host drops its page cache of the disk, and the second
    boot may take as long as the unit's limit leaves."""
    uid = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    directory = os.path.join(STATE, "guest")
    logs = os.path.join(STATE, "logs", uid)
    shutil.rmtree(directory, ignore_errors=True)
    os.makedirs(os.path.join(directory, "seed"))
    os.makedirs(logs)
    base = {"unit": uid, "kind": kind, "template": template, "release": release, "harness": harness(), "level": LEVEL,
            "qemu_cache": QEMU_CACHE, "settle_seconds": SETTLE_SECONDS,
            "where": "a GitHub-hosted runner" if os.environ.get("GITHUB_ACTIONS") == "true" else "a Linux workstation"}
    cpus, mem, disk = guest_size()
    base["guest_size"] = {"cpus": cpus, "memory_gib": mem}
    began = time.monotonic()
    deadline = began + minutes * 60
    if window is not None:
        deadline = min(deadline, window)

    def window_ended(seen):
        # not the unit's own limit, and not the wait for a recovery
        return window is not None and "deadline" in seen and time.monotonic() >= window

    ear = None
    guests = []
    def judge_wall(when, wanted, tried, tried_end, answered, reported):
        """Every probe stopped and written down outside the guest, and nothing
        but this process's own requests reached here. What the guest says it
        reached only ever counts against the wall. The wall counts as not shown
        until this says it stood: whatever goes wrong while a guest runs or
        while it is judged, the record says so, and the queue stops."""
        base["wall_open"] = True
        try:
            ear.control(token, when)
        except (OSError, http.client.HTTPException):
            pass  # `others` then says that this request did not arrive
        control, others = ear.others()
        base["wall"], walled = wall_says(wanted, tried, tried_end, control, others, answered, reported)
        if walled:
            del base["wall_open"]
        return walled

    try:
        tree = source(template, release)
        if kind in ("template", "writing") and not drilled(tree):
            return dict(base, result="not_measured", final=True, reason=NO_DRILL)
        if kind == "writing" and engine(tree) not in ENGINES:
            return dict(base, result="not_measured", final=True,
                        reason="the drill does not write into %s" % (engine(tree) or "a template that names no engine"))
        if kind in WRITES:
            base["writing_seconds"] = WRITING_SECONDS
        if job:
            base.update(restore().base(job, tree))
        new = pulls_of(tree)
        token = secrets.token_hex(8)
        ear = Ear()
        ear.control(token, "start")
        wanted = probes()
        image = os.path.join(STATE, "image", "guest.img")
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", image, "-F", "qcow2",
                        os.path.join(directory, "disk.qcow2"), "%dG" % disk], check=True)
        with open(os.path.join(directory, "seed", "meta-data"), "w", encoding="utf-8") as f:
            f.write("instance-id: pl-%s\nlocal-hostname: pl-guest\n" % uid)
        with open(os.path.join(directory, "seed", "user-data"), "w", encoding="utf-8") as f:
            f.write(USER_DATA)
        base["cache"] = cache_on()
        if cache_on():
            os.makedirs(os.path.join(STATE, "cache"), exist_ok=True)
            with open(os.path.join(directory, "registry.yml"), "w", encoding="utf-8") as f:
                f.write(registry_config(os.path.join(STATE, "cache")))
        conf = {"kind": kind, "template": template, "token": token, "probes": wanted, "ports": ear.ports,
                "mirror": "http://10.0.2.2:5000" if cache_on() else "", "settle": SETTLE_SECONDS,
                "recovery": RECOVERY_SECONDS}
        if job:
            conf["restore"] = {"phase": job["phase"], "gib": job["gib"]}
        make_input(directory, tree, conf)

        # --- the first life: bring it up, mark it, cut the power
        say("unit %s: %s %s %s, first boot" % (uid, kind, template, release))
        first = Guest(directory, logs, 1, ear.ports)
        guests.append(first)
        base["wall_open"] = True
        seen = follow(first, deadline, lambda d: d["event"] in ("armed", "failed"),
                      on=lambda d: say("  " + d["event"] + (": " + str(d.get("step"))[:80] if d.get("step") else "")))
        armed = seen.get("armed", (0, None))[1]
        if not armed and window_ended(seen):
            base["cut"] = True
        cut = False
        top, last, quiet = 0, None, None
        if armed:
            if kind in WRITES:
                top, last = let_write(first, WRITING_SECONDS, deadline)
            if job:
                cut = True  # nothing to cut: the guest is shutting itself down
            else:
                try:
                    first.power_cut()
                    cut = True
                    quiet = None if last is None else time.monotonic() - last
                except (OSError, ValueError):
                    pass  # the machine is off already: the wall is still judged
            base["ready_seconds"] = round(seen["armed"][0], 1)
        first.end(*([CLEAN_OFF_SECONDS] if job and armed else []))
        if new:
            pulls = read_json(os.path.join(STATE, "pulls.json"), [])
            pulls = [p for p in pulls if time.time() - p["at"] < PULL_WINDOW]
            write_json(os.path.join(STATE, "pulls.json"), pulls + [{"at": time.time(), "count": len(new)}])
        tried = stopped(os.path.join(logs, "wall.1.json"), "at_start")
        # The first life is judged before a second one starts. A guest that said
        # nothing never got as far as its tries at the wall.
        if set(seen) <= {"deadline", "disk_full"}:
            del base["wall_open"]
        elif not judge_wall("first", wanted, tried, set(), armed.get("answered") if armed else None, False):
            return dict(base, result="not_measured", reason="the wall was not shown to stand: %s" % json.dumps(base["wall"]))
        if not armed:
            failed = seen.get("failed", (0, {}))[1]
            why = "%s: %s" % (failed.get("step", "?"), failed.get("detail", "")) if failed else \
                "stopped at its limit" if "deadline" in seen else "this machine's disk ran low" if "disk_full" in seen else \
                "the guest's report grew past its limit" if "flood" in seen else "the guest ended without a word"
            return dict(base, result="not_measured", reason="before the power cut: " + str(why)[:300],
                        rate_limited=bool(failed.get("rate_limited")))
        if not cut:
            return dict(base, result="not_measured", reason="the machine was off before the power could be cut")
        if kind in WRITES:
            top, _ = acks(first, top)  # what was on its way here when the power went
            if top < MIN_ACKS or quiet is None or quiet > STALL_SECONDS:
                return dict(base, result="not_measured",
                            reason="the writer was not writing at the cut: %d commits acknowledged, the last %s" %
                                   (top, "never seen" if quiet is None else "%.1f s before" % quiet))
            armed = dict(armed, acked=top)
            base["last_ack_to_cut_seconds"] = round(quiet, 2)
        if cache_on():
            write_json(os.path.join(STATE, "cached.json"), sorted(cached() | set(new)))
        if job and first.stopped:
            return dict(base, result="not_measured", reason="the guest did not shut down cleanly after the first boot")
        if job and not restore().drop_cache([os.path.join(directory, "disk.qcow2"), image]):
            return dict(base, result="not_measured", reason="this machine's page cache of the disk could not be dropped")

        # --- the second life: the same disk, nothing touched
        order = {"armed": armed, "tamper": kind in ("control-lost", "control-sqlite")}
        make_input(directory, tree, conf, order)
        say("unit %s: power cut, second boot" % uid)
        second = Guest(directory, logs, 2, ear.ports)
        guests.append(second)
        base["wall_open"] = True
        limit = deadline if job else min(deadline, time.monotonic() + RECOVERY_SECONDS + 600)
        with open(os.path.join(logs, "services.log"), "w", encoding="utf-8") as out:
            seen = follow(second, limit, lambda d: d["event"] == "done", logs_out=out,
                          on=lambda d: say("  " + d["event"]))
        if "report" not in seen and window_ended(seen):
            base["cut"] = True
        second.end(120)
        tried_end = stopped(os.path.join(logs, "wall.2.json"), "at_end")
        report = seen.get("report", (0, {}))[1]
        walled = judge_wall("end", wanted, tried, tried_end, armed.get("answered") or report.get("answered"), "report" in seen)
        found = restore().verdict(job, armed, report) if job else verdict(kind, armed, seen)
        rec = dict(base, result="measured")
        rec.update(found)
        rec.update({k: armed.get(k) for k in ("docker", "compose", "kernel", "storage_driver", "root_mount", "rx_mb",
                                              "images_by_digest")})
        if not job:
            rec["last_write_to_cut_seconds"] = armed.get("since_last_write")
        if not walled:
            rec.update(result="not_measured", reason="the wall was not shown to stand: %s" % json.dumps(rec["wall"]))
        # The guest reports even when nothing came back. No report is this
        # drill or this machine failing, and says nothing of the stack.
        if "report" not in seen:
            why = "this machine's disk ran low" if "disk_full" in seen else \
                "the guest's report grew past its limit" if "flood" in seen else \
                str(seen["failed"][1].get("detail", ""))[:200] if "failed" in seen else \
                "the unit's limit of %d minutes ran out" % minutes if "deadline" in seen else \
                "the guest said nothing" if "booted" not in seen else "the guest stopped before it reported"
            rec.update(result="not_measured", reason="after the power cut: " + why)
        cycle = boot_cycle(os.path.join(logs, "console.2.log"))
        if cycle:
            # The drill changed how the guest boots: whatever followed is not
            # the stack's doing and not Docker's.
            rec.pop("docker_silent", None)
            rec.pop("control_ok", None)
            rec.update(result="not_measured", came_up=None, data="unknown",
                       reason="a boot job was dropped to break an ordering cycle, a fault of this drill: " + cycle)
        return rec
    except Exception as e:  # whatever it is, the unit says so and the next one starts
        return dict(base, result="not_measured", reason="%s: %s" % (type(e).__name__, str(e)[:200]))
    finally:
        for g in guests:
            if g.alive():
                os.killpg(g.process.pid, signal.SIGKILL)
                g.process.wait()
        if ear:
            ear.close()
        shutil.rmtree(directory, ignore_errors=True)


def keep(rec, started):
    rec["minutes"] = int((time.monotonic() - started + 59) // 60)
    rec["finished_at"] = utc()
    write_json(os.path.join(STATE, "records", rec["unit"] + ".json"), rec)
    say("record: " + json.dumps(rec, sort_keys=True))


def prune():
    """The newest logs, the newest sources and a cache that has an end."""
    logs = os.path.join(STATE, "logs")
    for name in sorted(os.listdir(logs))[:-200] if os.path.isdir(logs) else []:
        shutil.rmtree(os.path.join(logs, name), ignore_errors=True)
    src = os.path.join(STATE, "src")
    stale = sorted(os.listdir(src), key=lambda n: os.path.getmtime(os.path.join(src, n)))[:-60] if os.path.isdir(src) else []
    for name in stale:
        shutil.rmtree(os.path.join(src, name), ignore_errors=True)
    cache = os.path.join(STATE, "cache")
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, files in os.walk(cache) for f in files)
    if size > CACHE_LIMIT_GIB << 30:
        shutil.rmtree(cache, ignore_errors=True)
        write_json(os.path.join(STATE, "cached.json"), [])


def lock(path):
    """The open file that holds the lock, or None when someone else has it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    f = open(path, "a", encoding="utf-8")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def own_lock():
    return os.path.join(STATE, "lock")


def bench_lock():
    return os.path.join(BENCH_STATE, "linux", "lock")


def skipped(why):
    say("skipped: " + why)
    status(said="skipped: " + why)
    return 0


def cut_short(kind, template, release, seconds):
    """The window stopped the unit before it could say anything: no record, so
    no try. It is let in again only when its whole limit fits, which the window
    cannot stop, so no unit is stopped by it twice in a row."""
    cuts = read_json(cut_path(), {})
    cuts["%s %s" % (kind, template)] = {"release": release, "seconds": int(seconds), "at": utc()}
    write_json(cut_path(), cuts)
    note = ("cut: %s %s %s was stopped after %d s so that the benchmark finds its lock free at :%02d; no record is "
            "kept, and it starts again when its whole limit fits" % (kind, template, release, seconds, BENCH_ASKS_AT))
    say(note)
    status(said=note, cut=note)
    return 0


def measured_again(kind, template):
    """A measured unit says how long this takes: the estimate counts again."""
    cuts = read_json(cut_path(), {})
    if cuts.pop("%s %s" % (kind, template), None) is not None:
        write_json(cut_path(), cuts)


# --- the checkout brings itself forward --------------------------------------
def auto_update():
    """Whether the owner's settings file says PL_AUTO_UPDATE=1. The file is read
    each time, so turning it off reaches a start that is already running."""
    on = False
    try:
        with open(os.path.join(HOME, ".config", "fleet-power-loss", "conf"), encoding="utf-8") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and key == "PL_AUTO_UPDATE":
                    on = value.strip("\"'") == "1"
    except (OSError, ValueError):
        return False
    return on


def updater(*more):
    """update.py's one line. Whatever goes wrong with it is a reason to stay."""
    limit = UPDATE_MINUTES * 60
    try:
        said = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "update.py"), ROOT, STATE, str(limit), *more],
                              capture_output=True, text=True, timeout=limit + 60)
    except (OSError, subprocess.SubprocessError) as e:
        return "stays %s" % type(e).__name__
    lines = said.stdout.strip().splitlines()
    return lines[-1] if said.returncode == 0 and lines else "stays update.py ended with %d" % said.returncode


def bring_forward():
    """Between units only, under this drill's lock. True when this start has to
    end here: the checkout moved and this process is the old code, or the files
    of an earlier move are not in place yet."""
    owed = os.path.exists(os.path.join(STATE, "update.pending"))
    stamp = os.path.join(STATE, "update.json")
    if not owed and (not auto_update() or 0 <= time.time() - read_json(stamp, {}).get("at", 0) < UPDATE_EVERY):
        return False
    # Another version of the drill does not count the record that stopped this one:
    # moving would clear a stop that is the owner's to clear
    if not owed and wall_stop(records(), harness()):
        status(update="stays the drill has stopped until the owner has looked")
        return False
    if not fits(UPDATE_MINUTES):
        return owed
    theirs = lock(bench_lock())
    if theirs is None:
        return owed
    with theirs:
        if not owed:
            write_json(stamp, {"at": time.time()})
        word = updater(*(["--settle"] if owed else []))
    say("update: " + word)
    status(update=word)
    return not word.startswith("settled ") if owed else word.startswith("updated ")


def run():
    mine = lock(own_lock())
    if mine is None:
        say("skipped: a unit of this drill is running")
        return 0
    with mine:
        return units()


def units():
    """Unit after unit for as long as nothing says stop. The benchmark's lock is
    held for one unit at a time and never while this decides what is next."""
    rows = queue(os.environ.get("PL_QUEUE"))
    budget = int(os.environ.get("PL_PULL_BUDGET") or 60)
    only = os.environ.get("PL_ONLY", "").split()
    began = time.monotonic()
    while True:
        # the timer's next start runs what was brought in
        if bring_forward():
            return 0
        why = gates()
        if why:
            return skipped(why)
        made_with = harness()
        left = budget_left(read_json(os.path.join(STATE, "pulls.json"), []), time.time(), budget)
        if only:
            kind, template = only
            why = wall_stop(records(), made_with)
            choice = ("stop", why) if why else ("unit", kind, template, release_of(template), dict(rows).get(template, 45))
        else:
            choice = pick(rows, records(), made_with, release_of, cost, left, fits, read_json(cut_path(), {}))
        job = None
        # only when no power-loss unit is left, unless PL_RESTORE=0
        if not only and choice[0] == "empty" and os.environ.get("PL_RESTORE") != "0":
            mod = restore()
            choice, job = mod.pick(records(), made_with, release_of, mod.commit_of, cost, left, fits, read_json(cut_path(), {}))
        if choice[0] != "unit":
            word = "skipped: every release on the queue has its record" if choice[0] == "empty" else "%s: %s" % (choice[0], choice[1])
            say(word)
            status(said=word)
            return 1 if choice[0] == "stop" else 0
        _, kind, template, release, minutes = choice
        theirs = lock(bench_lock())
        if theirs is None:
            return skipped("the benchmark is running")
        with theirs:
            # asked again under its lock: deciding took time
            need = job["need"] if job else expected(records(), read_json(cut_path(), {}), kind, template, minutes)
            why = bench_busy()
            now = time.time()
            why = why or ("" if fits(need, now) else "the unit would not be over before the benchmark asks")
            if why:
                return skipped(why)
            status(said="running", unit="%s %s %s" % (kind, template, release))
            started = time.monotonic()
            rec = one_unit(kind, template, release, minutes, window_end(minutes, now), **({"job": job} if job else {}))
            if job:
                rec = restore().seal(job, rec, ((STATE, "<state>"), (HOME, "<home>")))
            # A unit that did not show the wall standing keeps its record, whatever
            # ended it: the record is what stops the queue.
            stopped_for_them = rec.get("cut") and not rec.get("wall_open")
            if not stopped_for_them:
                keep(rec, started)
        prune()
        if stopped_for_them:
            return cut_short(kind, template, release, time.monotonic() - started)
        if rec["result"] == "measured":
            measured_again(kind, template)
        status(said="finished", last="%s %s %s: %s" % (kind, template, release, rec["result"]))
        if rec.get("wall_open"):
            why = "stop: " + wall_stop([rec], rec.get("harness"))
            say(why)
            status(said=why)
            return 1
        if rec.get("rate_limited"):
            say("stopped: Docker Hub refused a pull for its rate limit; the next start tries again")
            return 0
        # One start takes no longer than its service allows.
        if only or time.monotonic() - began > 5 * 3600:
            return 0
        time.sleep(5)


def checked(rec):
    """What of a unit's data was read: "database", "file" (a marker file and no
    database) or "nothing". Read off the answers, so records made before the
    drill said which database it looked at count the same way."""
    markers = rec.get("markers") or {}
    if markers.get("db_settled") is not None or rec.get("integrity") in ("ok", "damaged", "absent"):
        return "database"
    return "file" if markers.get("file_settled") is not None else "nothing"


def summary():
    line = "%-14s %-17s %-22s %-10s %-12s %8s %8s %-8s %-8s %s"
    print(line % ("unit", "kind", "template", "release", "result", "healthy", "http", "data", "read", "what did not come up"))
    for r in records():
        if r.get("kind") == "restore":
            continue  # their own lines, below
        failed = " ".join("%s(%s)" % (f.get("service"), f.get("state")) for f in r.get("failed") or [])
        word = r["result"] if r["result"] != "measured" else "came up" if r.get("came_up") else "did not"
        if r.get("kind") in CONTROLS and r["result"] == "measured":
            word = "flagged" if r.get("control_ok") else "NOT FLAGGED"
        wrote = r.get("writing") or {}
        missing = "" if wrote.get("present") is None else "%d of %d acknowledged rows missing" % (wrote["lost"], wrote["acked"])
        print(line % (
            r.get("unit"), r.get("kind"), r.get("template"), r.get("release"), word,
            r.get("seconds_to_healthy") or "-", r.get("seconds_to_http") or "-", r.get("data") or "-",
            checked(r) if r["result"] == "measured" else "-",
            " ".join(part for part in (missing, failed or r.get("reason", "")) if part)))
    print("\n".join(totals(queue(os.environ.get("PL_QUEUE")), records())))
    for said in restore().summary(records(), harness()):
        print(said)
    why = wall_stop(records(), harness())
    if why:
        print("stopped: " + why)


def totals(rows, recs):
    """How much of the queue has been measured. A template counts as measured
    when a unit of it measured; the rest are named with why."""
    measured, not_measured, untried = [], [], []
    read = {"database": [], "file": [], "nothing": []}
    for template, _ in rows:
        mine = [r for r in recs if r.get("kind") == "template" and r.get("template") == template]
        done = [r for r in mine if r.get("result") == "measured"]
        if done:
            measured.append(template)
            read[checked(done[-1])].append(template)
        elif mine:
            not_measured.append("  %s: %s" % (template, str(mine[-1].get("reason", ""))[:160]))
        else:
            untried.append(template)
    out = ["measured: %d of %d templates on the queue" % (len(measured), len(rows))]
    if measured:
        out.append("database checked: %d, file only: %d" % (len(read["database"]), len(read["file"])))
    if read["file"]:
        out.append("  file only, database not looked at: %s" % ", ".join(read["file"]))
    if read["nothing"]:
        out.append("  neither a file nor a database: %s" % ", ".join(read["nothing"]))
    if not_measured:
        out += ["not measured: %d" % len(not_measured)] + not_measured
    if untried:
        out.append("not tried yet: %d" % len(untried))
    wrote = [r for r in recs if r.get("kind") == "writing" and r.get("result") == "measured"]
    if wrote:
        lost = sorted({r["template"] for r in wrote if (r.get("writing") or {}).get("lost")})
        uncounted = sorted({r["template"] for r in wrote if (r.get("writing") or {}).get("present") is None})
        out.append("cut while writing: %d template(s), acknowledged rows missing in: %s"
                   % (len({r["template"] for r in wrote}), ", ".join(lost) or "none"))
        if uncounted:
            out.append("  rows could not be counted: %s" % ", ".join(uncounted))
    silent = [r for r in recs if r.get("docker_silent")]
    if silent:
        out += ["Docker did not answer after the cut: %d unit(s)" % len(silent)]
        out += ["  %s %s %s, unit %s" % (r.get("kind"), r.get("template"), r.get("release"), r.get("unit")) for r in silent]
    return out


def main(argv):
    cmd, args = (argv or [""])[0], argv[1:]
    if cmd == "run" and not args:
        if os.environ.get("PL_ONLY", "").split()[:1] == ["restore"]:
            print("PL_ONLY cannot name a restore unit: restore-queue.tsv picks them", file=sys.stderr)
            return 2
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        return run()
    if cmd == "gates" and not args:
        print(gates() or "open")
        return 0
    if cmd == "summary" and not args:
        summary()
        return 0
    if cmd == "images" and len(args) == 1:
        print("\n".join(images(args[0])))
        return 0
    if cmd == "closed" and not args:
        print(", ".join(closed()))
        return 0
    if cmd == "probes" and not args:
        print(" ".join(probes()))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
