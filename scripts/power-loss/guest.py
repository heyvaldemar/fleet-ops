#!/usr/bin/env python3
"""guest.py arm|after|tamper - the drill's part inside the guest, run as root.

    arm     first boot: the pinned Docker, the template's release brought up
            with the steps of its own workflow, the markers, "armed". Then it
            waits for the power to be cut.
    tamper  second boot, before Docker, only in the two controls that have to
            lose data: removes the first marker file from the disk, or the
            application's row from its SQLite file.
    after   second boot: touches nothing, watches what comes back and says it.

It talks to the host over a virtio serial port, one JSON object a line. The
host believes none of it further than the number or word it asked for.
"""
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import types

import apps  # beside this file

PORT = "/dev/virtio-ports/pl.report"
STATE = "/var/lib/pl"
INPUT = "/dev/disk/by-id/virtio-pl-input"
TOOLS = "/dev/disk/by-id/virtio-pl-tools"
# A service that is up counts only after it has stayed up this long.
STEADY = 30
# A machine where nothing that is down is even trying is given this long.
STUCK = 180
# The variables of a drill workflow that say where the data is. Names, not
# secrets.
DRILL_VARS = ("DOCKER_COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "APP_HOSTNAME", "APP_URL", "APP_OK", "DB_ENGINE", "DB_HOST",
              "DB_NAME_ENV", "DB_USER_ENV", "DB_PASS_ENV", "DATA_PATH_ENV", "DATA_MARK_SUBDIR", "BACKUPS_SVC",
              "DR_IGNORE_SERVICES", "DR_APP_WAIT")
QUIET = ("apt-daily.timer", "apt-daily-upgrade.timer", "apt-daily.service", "apt-daily-upgrade.service",
         "unattended-upgrades.service", "snapd.service", "snapd.socket", "snapd.seeded.service")
AGENT_UNIT = """[Unit]
Description=power-loss drill: what came back
# the control's marker is gone before anything is said about it
After=local-fs.target pl-tamper.service

[Service]
Type=simple
Environment=HOME=/root
ExecStart=/usr/bin/python3 /var/lib/pl/harness/guest.py after
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
"""
# No default dependencies. With them this unit comes after basic.target, which
# comes after sockets.target, which comes after docker.socket, which comes after
# this unit. systemd breaks such a ring by dropping one of its jobs, which one
# differs from boot to boot, and on one boot it dropped Docker's socket.
TAMPER_UNIT = """[Unit]
Description=power-loss drill control: lose what was written, before Docker starts
DefaultDependencies=no
After=local-fs.target
Before=containerd.service docker.socket docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /var/lib/pl/harness/guest.py tamper

[Install]
WantedBy=multi-user.target
"""


class Failed(Exception):
    pass


def uptime():
    with open("/proc/uptime", encoding="ascii") as f:
        return float(f.read().split()[0])


def port():
    for _ in range(600):
        if os.path.exists(PORT):
            return PORT
        base = "/sys/class/virtio-ports"
        for name in os.listdir(base) if os.path.isdir(base) else []:
            with open(os.path.join(base, name, "name"), encoding="ascii") as f:
                if f.read().strip() == "pl.report":
                    return "/dev/" + name
        time.sleep(0.1)
    raise SystemExit("there is no port to report on")


def emit(event, **facts):
    line = json.dumps(dict(facts, event=event, uptime=round(uptime(), 1))) + "\n"
    with open(port(), "wb", buffering=0) as f:
        f.write(line.encode())
    print("pl:", event, facts.get("step", ""), flush=True)


def run(command, timeout=600, **more):
    """(exit code, output). A command that hangs is one that failed."""
    try:
        said = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                              timeout=timeout, **more)
    except (subprocess.TimeoutExpired, OSError) as e:
        return 124, str(e)[:300]
    return said.returncode, said.stdout


def must(command, timeout=600, **more):
    code, out = run(command, timeout, **more)
    print(out[-4000:], flush=True)
    if code:
        raise Failed("%s exited %d: %s" % (" ".join(command[:4]), code, " | ".join(out.strip().splitlines()[-6:])))
    return out


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# --- the wall, seen from inside ----------------------------------------------
def probe(addresses, at):
    """Try each private address once. The wall outside writes each try down and
    nothing answers; returns the ones that did."""
    code, out = run(["ip", "-j", "route", "show", "default"])
    gateway = json.loads(out)[0]["gateway"] if code == 0 and out.strip() not in ("", "[]") else "10.0.2.2"
    answered = []
    for address in addresses:
        # a Docker network of this stack may hold the address: the try has to
        # leave the guest to be seen by the wall
        run(["ip", "route", "replace", address + "/32", "via", gateway])
        s = socket.socket()
        s.settimeout(2)
        try:
            s.connect((address, at))
            answered.append(address)
        except OSError:
            pass
        finally:
            s.close()
            run(["ip", "route", "del", address + "/32"])
    return answered


# --- the machine -------------------------------------------------------------
SECRET = r"pass(?:word|wd)?|secret|token|api[_-]?key|private[_-]?key|credential|authorization"


def scrub(text, env):
    """A line of somebody's log with anything that reads like a credential taken
    out: the stack's own secret values, and whatever follows a secret's name."""
    for name, value in env.items():
        value = value.strip("\"'")
        if re.search(SECRET, name, re.I) and len(value) >= 4:
            text = text.replace(value, "<redacted>")
    text = re.sub(r"(?i)\b(bearer|basic)\s+[\w+/.=~-]{8,}", r"\1 <redacted>", text)
    text = re.sub(r"(://[^/\s:@]+:)[^@\s/]+@", r"\1<redacted>@", text)
    return re.sub(r"(?i)((?:%s)[\w-]*[\"']?\s*[=:]\s*[\"']?)[^\s\"',;]+" % SECRET, r"\1<redacted>", text)


# What systemd is asked when Docker does not answer after the power cut.
SILENT_ASKS = (
    ("systemctl", ["systemctl", "status", "--no-pager", "--full", "docker.service", "docker.socket", "containerd.service"]),
    ("jobs", ["systemctl", "list-jobs", "--no-pager"]),
    ("journal", ["journalctl", "-b", "--no-pager", "-o", "short-monotonic", "-n", "60",
                 "-u", "docker.service", "-u", "docker.socket", "-u", "containerd.service"]),
    ("systemd", ["journalctl", "-b", "--no-pager", "-o", "short-monotonic", "-n", "40", "SYSLOG_IDENTIFIER=systemd",
                 "-g", "docker|containerd|ordering cycle|Failed|Dependency"]),
)


def why_silent(env):
    for name, command in SILENT_ASKS:
        for line in run(command, 60)[1].splitlines()[-60:]:
            emit("log", service=name, line=scrub(line, env)[-300:])


def install_units(kind):
    for name, text in (("pl-agent.service", AGENT_UNIT), ("pl-tamper.service", TAMPER_UNIT)):
        if name == "pl-tamper.service" and kind not in ("control-lost", "control-sqlite"):
            continue
        write("/etc/systemd/system/" + name, text)
        must(["systemctl", "daemon-reload"])
        must(["systemctl", "enable", name])


def install_docker(mirror):
    """The pinned Docker, as a GitHub runner has it, plus the host settings a
    server that runs these stacks keeps across a reboot."""
    os.makedirs("/opt/pl/tools", exist_ok=True)
    must(["tar", "-xf", TOOLS, "-C", "/opt/pl/tools"])
    if mirror:
        write("/etc/docker/daemon.json", json.dumps({"registry-mirrors": [mirror], "insecure-registries": [mirror.split("//")[1]]}))
    debs = sorted("/opt/pl/tools/debs/" + n for n in os.listdir("/opt/pl/tools/debs"))
    for attempt in range(1, 11):
        code, out = run(["dpkg", "-i", *debs], env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
        print(out[-3000:], flush=True)
        if code == 0:
            break
        if attempt == 10:
            raise Failed("dpkg could not install Docker: " + " | ".join(out.strip().splitlines()[-4:]))
        time.sleep(15)
    shutil.copy("/opt/pl/tools/jq", "/usr/local/bin/jq")
    os.chmod("/usr/local/bin/jq", 0o755)
    write("/etc/sysctl.d/99-pl.conf", "fs.inotify.max_user_watches=655360\nfs.inotify.max_user_instances=1280\n")
    run(["sysctl", "--system"])
    run(["swapoff", "-a"])
    must(["systemctl", "enable", "--now", "docker"])
    for _ in range(60):
        if run(["docker", "info"], 30)[0] == 0:
            return
        time.sleep(2)
    raise Failed("Docker did not answer after its install")


# --- the template's own steps ------------------------------------------------
def env_file(path):
    """A GITHUB_ENV or GITHUB_OUTPUT file."""
    out, lines, i = {}, [], 0
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        pass
    while i < len(lines):
        heredoc = re.match(r"([^=<]+)<<(.+)$", lines[i])
        if heredoc:
            key, end = heredoc.groups()
            body = []
            i += 1
            while i < len(lines) and lines[i] != end:
                body.append(lines[i])
                i += 1
            out[key] = "\n".join(body)
        elif "=" in lines[i]:
            key, value = lines[i].split("=", 1)
            out[key] = value
        i += 1
    return out


def substitute(value, env, outputs):
    """The few ${{ }} expressions these workflows use. Another one stops the
    unit: a step run on a guess would measure some other stack."""
    def one(m):
        path = m.group(1).split(".")
        if path[0] == "env" and len(path) == 2:
            return env.get(path[1], "")
        if path[0] == "steps" and len(path) == 4 and path[2] == "outputs":
            return outputs.get(path[1], {}).get(path[3], "")
        if m.group(1) in ("github.run_id", "github.run_attempt"):
            return "1"
        raise Failed("an expression this does not read: ${{ %s }}" % m.group(1))
    return re.sub(r"\$\{\{\s*(.*?)\s*\}\}", one, "true" if value is True else "false" if value is False else str(value))


def workflow(tree):
    """(job environment, steps): what the template's restore drill does to a
    host before it starts the stack. The release it starts is this one, not the
    previous one the drill picks."""
    import yaml  # cloud-init brings it, so the guest has it

    with open(os.path.join(tree, ".github", "workflows", "dr-drill.yml"), encoding="utf-8") as f:
        doc = yaml.safe_load(f)
    job = doc["jobs"]["before"]
    steps = []
    for step in job["steps"]:
        body = step.get("run")
        if body and "tests/dr-drill.sh" in body:
            break
        # the step that picks the previous release
        if body and "DR_FROM=" not in body:
            steps.append(step)
    env = {}
    for scope in (doc.get("env"), job.get("env")):
        # a token is for the steps that talk to GitHub, and none of those runs
        # here: the guest is given none
        env.update({k: "" if v is None else substitute(v, env, {}) for k, v in (scope or {}).items()
                    if not re.search(r"\$\{\{\s*(github\.token|secrets\.)", str(v))})
    return env, steps


def run_steps(tree, env, steps):
    """The steps, one after another, as the runner would run them. Returns the
    environment the next command sees."""
    outputs = {}
    env = dict(env)
    os.makedirs(STATE + "/tmp", exist_ok=True)
    for step in steps:
        title = step.get("name", "?")
        if "failure()" in str(step.get("if", "")):
            continue
        if step.get("if"):
            raise Failed("a step condition this does not read: %s" % step["if"])
        emit("step", step=title[:120])
        with tempfile.TemporaryDirectory(dir=STATE + "/tmp") as tmp:
            own = {k: substitute(v, env, outputs) for k, v in (step.get("env") or {}).items()}
            write(tmp + "/step.sh", substitute(step["run"], {**env, **own}, outputs))
            shell = ["bash", "--noprofile", "--norc", "-eo", "pipefail"] if step.get("shell") == "bash" else ["bash", "-e"]
            files = {"GITHUB_ENV": tmp + "/env", "GITHUB_OUTPUT": tmp + "/output", "GITHUB_PATH": tmp + "/path",
                     "GITHUB_STEP_SUMMARY": tmp + "/summary", "RUNNER_TEMP": STATE + "/tmp", "GITHUB_WORKSPACE": tree}
            code, out = run([*shell, tmp + "/step.sh"], 900, cwd=os.path.join(tree, step.get("working-directory", "")),
                            env={**os.environ, **env, **own, **files})
            print(out[-4000:], flush=True)
            if code:
                raise Failed("the step '%s' exited %d: %s" % (title, code, " | ".join(out.strip().splitlines()[-6:])))
            if step.get("id"):
                outputs[step["id"]] = env_file(tmp + "/output")
            env.update(env_file(tmp + "/env"))
    return env


# --- the stack ---------------------------------------------------------------
def containers(project):
    """Every container of the project, or None when Docker does not answer."""
    code, out = run(["docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project], 60)
    if code:
        return None
    ids = out.split()
    if not ids:
        return []
    code, out = run(["docker", "inspect", *ids], 60)
    if code:
        return None
    found = []
    for c in json.loads(out):
        labels = c["Config"].get("Labels") or {}
        if labels.get("com.docker.compose.oneoff") == "True":
            continue
        state = c["State"]
        found.append({"id": c["Id"], "service": labels.get("com.docker.compose.service", "?"), "state": state.get("Status"),
                      "exit": state.get("ExitCode"), "health": (state.get("Health") or {}).get("Status", ""),
                      "restarts": c.get("RestartCount", 0)})
    return found


def up(c):
    return c["state"] == "running" and c["health"] in ("", "healthy")


def done(c):
    return c["state"] == "exited" and c["exit"] == 0


def judge(found, baseline, ignore):
    """What is not as it should be. With no baseline, every container has to run
    healthy or have ended well; with one, every service has to be as it was."""
    if found is None:
        return [{"service": "docker", "state": "not answering"}]
    if baseline is None:
        return [c for c in found if c["service"] not in ignore and not (up(c) or done(c))]
    bad = []
    for service, was in sorted(baseline.items()):
        mine = [c for c in found if c["service"] == service]
        if not mine:
            bad.append({"service": service, "state": "no container"})
        bad += [c for c in mine if not (up(c) or (was == "done" and done(c)))]
    return bad


def http_code(url):
    return run(["curl", "-skL", "-o", "/dev/null", "--max-time", "10", "-w", "%{http_code}", url], 30)[1].strip()[-3:]


def watch(stack, baseline, limit, stuck=None, say=lambda *a, **k: None):
    """Wait for the stack to be up and to stay up, and for its page to answer."""
    began = uptime()
    healthy = http = still = still_from = steady = steady_from = None
    bad, code = [], ""
    while uptime() - began < limit:
        found = containers(stack["project"])
        bad = judge(found, baseline, stack["ignore"])
        if found and not bad:
            key = sorted((c["service"], c["id"], c["restarts"]) for c in found)
            if key != steady:
                steady, steady_from = key, uptime()
            if healthy is None and uptime() - steady_from >= STEADY:
                healthy = steady_from
                say("healthy", since=round(healthy, 1))
        else:
            steady = None
        if stack["url"] and http is None and found:
            code = http_code(stack["url"])
            if re.fullmatch(stack["ok"], code):
                http = uptime()
                say("http", since=round(http, 1))
        if healthy is not None and not bad and (http is not None or not stack["url"]):
            break
        if stuck and found is not None and bad and all(c["state"] in ("exited", "dead", "created", "no container") for c in bad):
            key = sorted((c["service"], c["state"], c.get("restarts", 0)) for c in bad)
            if key != still:
                still, still_from = key, uptime()
            elif uptime() - still_from >= stuck:
                break
        else:
            still = None
        time.sleep(3)
    return {"healthy": healthy, "http": http, "bad": bad, "code": code, "waited": round(uptime() - began)}


# --- the markers, with the template's own functions --------------------------
def functions(tree, to):
    """tests/dr-drill.sh without its last block: the same way of writing and
    reading a marker that the template's restore drill uses."""
    with open(os.path.join(tree, "tests", "dr-drill.sh"), encoding="utf-8") as f:
        text = f.read()
    end = text.rfind('\ncase "${1:-}" in')
    if end < 0 or "mark_write()" not in text or "mark_file_write()" not in text:
        raise Failed("tests/dr-drill.sh has a shape this does not know")
    write(to, text[:end] + "\n")
    return to


def drill_env(stack, mark=""):
    return {**os.environ, **stack["env"], "DR_OUT": STATE + "/dr-out", "PL_MARK": mark}


def drill(stack, snippet, mark=""):
    return run(["bash", "-c", 'source "%s"\nMARK="$PL_MARK"\n%s' % (stack["functions"], snippet)], 180,
               cwd=stack["tree"], env=drill_env(stack, mark))


def rows(stack, marks):
    """(the first row is there, the last row is there), None when the database
    cannot be asked."""
    read = 'case "$DB_ENGINE" in mongo) sql "db.dr_marker.find().forEach(d => print(d.v))" ;; *) sql "SELECT v FROM dr_marker;" ;; esac'
    ping = 'case "$DB_ENGINE" in mongo) sql "db.runCommand({ping: 1})" ;; *) sql "SELECT 1;" ;; esac'
    answered = 0
    for _ in range(12):
        code, out = drill(stack, read)
        if code == 0:
            got = {line.strip() for line in out.splitlines()}
            return marks["settled"] in got, marks["last"] in got
        # the database answers and the marker table does not: the table is gone
        answered = answered + 1 if drill(stack, ping)[0] == 0 else 0
        if answered >= 3:
            return False, False
        time.sleep(5)
    return None, None


def host_path(cid, inside):
    """Where on the guest's disk a file of this container is, so that it can be
    read with no container running at all."""
    # not through must(), which prints: this holds the container's environment
    code, out = run(["docker", "inspect", cid])
    if code:
        raise Failed("docker inspect exited %d" % code)
    info = json.loads(out)[0]
    best = None
    for m in info.get("Mounts") or []:
        at = m["Destination"].rstrip("/")
        if inside.startswith(at + "/") and (best is None or len(at) > len(best[0])):
            best = (at, m["Source"])
    if best:
        return best[1].rstrip("/") + inside[len(best[0]):]
    upper = ((info.get("GraphDriver") or {}).get("Data") or {}).get("UpperDir")
    if not upper:
        raise Failed("the marker file's place on disk cannot be found")
    return upper + inside


def state_of(path, mark):
    """What a marker file is now: "held" (it says the mark), "absent" (there is
    no file), "empty" (a file of no bytes), "other" (something else is in it) or
    "unreadable"."""
    try:
        with open(path, "rb") as f:
            got = f.read(200)
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "unreadable"
    if not got:
        return "empty"
    return "held" if got.decode("utf-8", "replace").strip() == mark else "other"


def holds(path, mark):
    return state_of(path, mark) == "held"


def write_synced(path, mark):
    """The same mark in a file of its own, flushed with its directory: what a
    program that calls fsync would have on disk."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(mark)
        f.flush()
        os.fsync(f.fileno())
    directory = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def root_mount():
    """The options the guest's root is mounted with: how often its journal
    commits decides when a file that was never flushed is safe."""
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            found = [line.split() for line in f]
    except OSError:
        return ""
    return next((fields[3] for fields in reversed(found) if fields[1] == "/"), "")


def address(cid):
    """Where the container answers on a network of its stack: the drill asks the
    application there, past any proxy and published port."""
    code, out = run(["docker", "inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", cid], 60)
    if code or not out.split():
        raise Failed("the application's container has no address to ask it at")
    return out.split()[0]


def mark_settled(stack, marks):
    code, out = drill(stack, 'mkdir -p "$DR_OUT"; rm -f "$DR_OUT/marker_path"; [ -z "$DB_ENGINE" ] || mark_write; mark_file_write', marks["settled"])
    print(out[-3000:], flush=True)
    if code:
        raise Failed("the markers could not be written: " + " | ".join(out.strip().splitlines()[-6:]))
    where = None
    if stack["env"].get("DATA_PATH_ENV"):
        with open(STATE + "/dr-out/marker_path", encoding="utf-8") as f:
            inside = f.read().strip()
        service = stack["env"].get("BACKUPS_SVC") or "backups"
        cid = next(c["id"] for c in containers(stack["project"]) if c["service"] == service)
        inside = must(["docker", "exec", cid, "readlink", "-f", inside]).strip()
        where = host_path(cid, inside)
        if not holds(where, marks["settled"]):
            raise Failed("the marker file is not where the container's mounts say it is")
    if stack["env"].get("DB_ENGINE") and rows(stack, {"settled": marks["settled"], "last": marks["settled"]}) != (True, True):
        raise Failed("the marker row cannot be read back before the power cut")
    return where


def mark_last(stack, marks):
    code, out = drill(stack, r'''if [ -n "$DB_ENGINE" ]; then
  case "$DB_ENGINE" in
    mongo) sql "db.dr_marker.insertOne({v: '$MARK'});" >/dev/null ;;
    *) sql "INSERT INTO dr_marker VALUES ('$MARK');" >/dev/null ;;
  esac
fi
if [ -n "${DATA_PATH_ENV:-}" ]; then
  p="$(cat "$DR_OUT/marker_path")"
  bk "printf '%s' '$MARK' > '$p-last'"
fi''', marks["last"])
    if code:
        raise Failed("the last markers could not be written: " + " | ".join(out.strip().splitlines()[-6:]))


# --- writing while the power is cut ------------------------------------------
# The units that write, and the engines the drill writes into.
WRITES = ("writing", "control-fsync")
ENGINES = ("postgres", "mariadb", "mysql")
# The client's container and the names it needs are looked up once: looked up
# for every row, that would be most of the time between two commits. The names
# start with pl_: the drill's sql has its own local db and user, and bash shows
# a function those of its caller.
WRITER = r'''pl_db="$(val "$DB_NAME_ENV")"; pl_user="$(val "${DB_USER_ENV:-=}")"; pl_client="$(cid "$BACKUPS_SVC")"
val() { case "$1" in "$DB_NAME_ENV") printf '%s' "$pl_db" ;; *) printf '%s' "$pl_user" ;; esac; }
bk() { docker exec "$pl_client" sh -c "$1"; }
n=0
while :; do
  n=$((n + 1))
  sql "INSERT INTO pl_seq VALUES ($n);" >/dev/null
  echo "ack $n"
done'''


def statement(stack, text, what):
    code, out = drill(stack, 'sql "%s"' % text)
    if code:
        raise Failed("%s: %s" % (what, " | ".join(out.strip().splitlines()[-4:])))
    return out


def sequence_table(stack):
    statement(stack, "CREATE TABLE IF NOT EXISTS pl_seq (n bigint PRIMARY KEY); DELETE FROM pl_seq;",
              "the table the writer fills could not be made")


def fsync_off(stack):
    """The control: a PostgreSQL told not to flush what it commits."""
    for text in ("ALTER SYSTEM SET fsync = off;", "SELECT pg_reload_conf();"):
        statement(stack, text, "the control could not turn fsync off")
    for _ in range(10):
        if "off" in statement(stack, "SHOW fsync;", "the control could not read fsync").split():
            return
        time.sleep(1)
    raise Failed("the control's database still flushes what it commits")


def write_rows(stack):
    """One committed row after another. A number is told to the host only after
    the database's client has come back from its commit. It ends when the power
    is cut, or with the first statement that fails."""
    command = ["bash", "-c", 'source "%s"\n%s' % (stack["functions"], WRITER)]
    with subprocess.Popen(command, cwd=stack["tree"], env=drill_env(stack), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors="replace") as writer:
        for line in writer.stdout:
            said = re.fullmatch(r"ack (\d+)\n", line)
            if said:
                emit("ack", n=int(said.group(1)))
            else:
                emit("log", service="writer", line=scrub(line.rstrip(), stack["env"])[-300:])


def present_rows(stack, upto):
    """How many of the rows 1 to `upto` the database holds after the cut, or
    None when it cannot be asked."""
    answered = 0
    for _ in range(12):
        code, out = drill(stack, 'sql "SELECT CONCAT(\'pl=\', count(*)) FROM pl_seq WHERE n <= %d;"' % upto)
        said = re.search(r"\bpl=(\d+)\b", out)
        if code == 0 and said:
            return int(said.group(1))
        # the database answers and the count does not: the table is gone
        answered = answered + 1 if drill(stack, 'sql "SELECT 1;"')[0] == 0 else 0
        if answered >= 3:
            return 0
        time.sleep(5)
    return None


# --- the two lives -----------------------------------------------------------
def compose(files, project):
    return ["docker", "compose", *[x for f in files for x in ("-f", f)], "-p", project]


def by_digest(refs):
    """Every image a compose file pins by digest is held under that digest.
    Docker verifies a pull by digest itself; this reads it back, whether the
    image came from the cache or from Docker Hub. Returns how many."""
    checked = 0
    for ref in refs:
        name, at, digest = ref.partition("@")
        if not at or not digest.startswith("sha256:"):
            continue
        if ":" in name.rsplit("/", 1)[-1]:
            name = name.rsplit(":", 1)[0]
        code, out = run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", name + "@" + digest], 60)
        if code or not any(d.endswith("@" + digest) for d in json.loads(out) or []):
            raise Failed("the image %s is not held under the digest its compose file pins" % name)
        checked += 1
    return checked


def arm(here):
    conf = read_json(os.path.join(here, "env.json"))
    tree = os.path.join(os.path.dirname(here), "template")
    kind = conf["kind"]
    at_start, _ = conf["ports"]
    shutil.copytree(here, STATE + "/harness", dirs_exist_ok=True)
    write(STATE + "/armed-once", "")
    install_units(kind)
    run(["systemctl", "mask", "--now", *QUIET], 300)
    emit("booted")
    answered = probe(conf["probes"], at_start)

    emit("step", step="install Docker")
    install_docker(conf["mirror"])
    env, steps = workflow(tree)
    env = run_steps(tree, env, steps)
    if conf.get("restore"):
        import restore  # beside this file
        env.update(restore.asleep(conf["template"]))
    project = env["COMPOSE_PROJECT_NAME"]
    files = env["DOCKER_COMPOSE_FILE"].split()
    if kind == "control-norestart":
        services = must(compose(files, project) + ["config", "--services"], cwd=tree, env={**os.environ, **env})
        override = ["services:"] + ['  %s:\n    restart: "no"' % s for s in services.split() if re.fullmatch(r"[\w.-]+", s)]
        write(os.path.join(tree, ".pl-norestart.yml"), "\n".join(override) + "\n")
        files.append(".pl-norestart.yml")

    emit("step", step="start the stack")
    for attempt in (1, 2):
        code, out = run(compose(files, project) + ["up", "-d"], 1800, cwd=tree, env={**os.environ, **env})
        print(out[-6000:], flush=True)
        if code == 0:
            break
        if attempt == 2 or re.search(r"toomanyrequests|429 Too Many", out):
            raise Failed("docker compose up exited %d: %s" % (code, " | ".join(out.strip().splitlines()[-6:])))
        time.sleep(60)
    pinned = by_digest(must(compose(files, project) + ["config", "--images"], cwd=tree, env={**os.environ, **env}).split())

    url = env.get("APP_URL", "").replace("$APP_HOSTNAME", env.get("APP_HOSTNAME", ""))
    ok = env.get("APP_OK") or "200"
    stack = {"project": project, "ignore": (env.get("DR_IGNORE_SERVICES") or "").split(), "url": url, "ok": "(?:%s)" % ok,
             "env": {k: env[k] for k in DRILL_VARS if k in env}}

    emit("step", step="wait for the stack to be ready")
    limit = max(int(env.get("DR_APP_WAIT") or 0), 1500)
    found = watch(stack, None, limit)
    if found["healthy"] is None or (url and found["http"] is None):
        down = " ".join("%s:%s/%s" % (c["service"], c["state"], c.get("health", "")) for c in found["bad"])
        logs = " | ".join(run(["docker", "logs", "--tail", "3", c["id"]], 60)[1].strip()[-300:] for c in found["bad"][:3] if "id" in c)
        raise Failed("the stack was not ready in %ds (down: %s; page: %s) %s" % (limit, down or "nothing", found["code"] or "-", logs))
    baseline = {c["service"]: "done" if done(c) else "running" for c in containers(project) if c["service"] not in stack["ignore"]}
    if conf.get("restore"):
        facts = {"answered": answered, "images_by_digest": pinned,
                 "docker": must(["docker", "version", "--format", "{{.Server.Version}}"]).strip(), "kernel": os.uname().release}
        restore.arm(types.SimpleNamespace(**globals()), conf, dict(stack, tree=tree), env, files, baseline, facts)
        return

    marks = {"settled": "pl-%s-settled" % conf["token"], "last": "pl-%s-last" % conf["token"]}
    database = bool(env.get("DB_ENGINE"))
    files_marked = bool(env.get("DATA_PATH_ENV"))
    # where the drill names no database engine, the application may keep one
    writer = apps.APPS[conf["template"]]() if not database and conf["template"] in apps.APPS else None
    where = None
    stack.update(tree=tree, functions=functions(tree, STATE + "/drfuncs.sh"))
    if database or files_marked:
        emit("step", step="write the markers")
        where = mark_settled(stack, marks)
        if where:
            write_synced(where + "-synced", marks["settled"])
    if kind == "control-lost":
        if not where:
            raise Failed("the control that loses data needs a template with a marker file")
        write(STATE + "/tamper.json", json.dumps({"path": where}))

    db_file = None
    if writer:
        emit("step", step="ask the application for a row")
        cid = next((c["id"] for c in containers(project) or [] if c["service"] == writer.service), None)
        if not cid:
            raise Failed("the service %s has no container" % writer.service)
        writer.at(cid, address(cid))
        writer.prepare()
        writer.ready()
        writer.write(marks["settled"])
        db_file = host_path(cid, writer.file)
        apps.wait_for(db_file, writer.find, marks["settled"])
    if kind == "control-sqlite":
        if not writer:
            raise Failed("the control that loses a row needs a template whose application is asked for one")
        write(STATE + "/tamper.json", json.dumps({"database": db_file, "delete": writer.delete, "mark": marks["settled"]}))
    if kind in WRITES:
        engine = env.get("DB_ENGINE") or ""
        if engine not in ENGINES or (kind == "control-fsync" and engine != "postgres"):
            raise Failed("the drill does not write into %s" % (engine or "a template that names no database engine"))
        sequence_table(stack)  # before the settle: the table itself has to be on disk

    emit("step", step="let the disk settle")
    time.sleep(conf["settle"])
    down = judge(containers(project), baseline, stack["ignore"])
    if down:
        raise Failed("a service left while the disk settled: " + " ".join(c["service"] for c in down))

    iface = json.loads(must(["ip", "-j", "route", "show", "default"]))[0]["dev"]
    with open("/sys/class/net/%s/statistics/rx_bytes" % iface, encoding="ascii") as f:
        received = int(f.read())
    facts = {"docker": must(["docker", "version", "--format", "{{.Server.Version}}"]).strip(),
             "compose": must(["docker", "compose", "version", "--short"]).strip(),
             "storage_driver": must(["docker", "info", "--format", "{{.Driver}}"]).strip(),
             "kernel": os.uname().release, "root_mount": root_mount(), "rx_mb": round(received / 1e6),
             "images_by_digest": pinned, "app_url": url, "answered": answered,
             "db": database, "marker_file": files_marked, "file_host_path": where, "marks": marks, "baseline": baseline,
             "sqlite": {"path": db_file, "find": writer.find} if writer else None,
             "stack": {k: stack[k] for k in ("project", "ignore", "url", "ok", "env")}}
    if writer:
        writer.ready()
    # From here to the power cut nothing is slow, and nothing is synced.
    if writer:
        writer.write(marks["last"])
    if database or files_marked:
        mark_last(stack, marks)
    if kind == "control-fsync":
        fsync_off(stack)  # after the markers: only the writer's rows are exposed
    written = uptime()
    emit("armed", since_last_write=round(uptime() - written, 2), **facts)
    if kind in WRITES:
        write_rows(stack)
    time.sleep(1800)


def after():
    os.makedirs("/run/pl", exist_ok=True)
    for _ in range(600):
        if os.path.exists(INPUT):
            break
        time.sleep(0.1)
    with tarfile.open(INPUT) as t:
        t.extractall("/run/pl")  # the host made this disk a moment ago
    order = read_json("/run/pl/order.json")
    conf = read_json("/run/pl/harness/env.json")
    armed = order["armed"]
    stack = dict(armed["stack"], tree="/run/pl/template")
    emit("booted")
    if conf.get("restore"):
        import restore  # beside this file
        said = restore.after(types.SimpleNamespace(**globals()), conf, armed)
        emit("report", answered=probe(conf["probes"], conf["ports"][1]), **said)
        emit("done")
        return
    if order.get("tamper"):
        emit("tampered", removed=bool((read_json(STATE + "/tampered.json") or {}).get("removed")))
    found = watch(stack, armed["baseline"], conf["recovery"], STUCK, emit)

    healthy = found["healthy"] is not None and not found["bad"]
    answers = bool(stack["url"]) and found["http"] is not None and re.fullmatch(stack["ok"], http_code(stack["url"])) is not None
    failed = []
    hide = {**env_file("/opt/pl/template/.env"), **stack["env"]}
    if found["bad"] == judge(None, None, []):
        why_silent(hide)
    for c in found["bad"][:30]:
        failed.append({k: c[k] for k in ("service", "state", "health", "exit", "restarts") if k in c})
        if "id" in c:
            for line in run(["docker", "logs", "--tail", "5", c["id"]], 60)[1].splitlines()[-5:]:
                emit("log", service=c["service"], line=scrub(line, hide)[-300:])
    if stack["url"] and not answers:
        failed.append({"service": "http", "state": "answers %s" % (found["code"] or "nothing")})

    markers = {"db_settled": None, "db_last": None, "file_settled": None, "file_last": None}
    files, integrity = None, None
    if armed["marker_file"]:
        at, marks = armed["file_host_path"], armed["marks"]
        files = {"settled": state_of(at, marks["settled"]), "synced": state_of(at + "-synced", marks["settled"]),
                 "last": state_of(at + "-last", marks["last"])}
        markers["file_settled"], markers["file_last"] = files["settled"] == "held", files["last"] == "held"
    if armed["db"]:
        stack["functions"] = functions("/run/pl/template", "/run/pl/drfuncs.sh")
        markers["db_settled"], markers["db_last"] = rows(stack, armed["marks"])
    if armed.get("sqlite"):
        seen = apps.look(armed["sqlite"]["path"], armed["sqlite"]["find"], armed["marks"])
        markers["db_settled"], markers["db_last"], integrity = seen["settled"], seen["last"], seen["integrity"]
        if seen["detail"]:
            emit("log", service="sqlite", line=scrub(seen["detail"], hide)[-300:])

    writing = None
    if armed.get("acked"):  # the last number the host was told before the cut
        writing = {"present": present_rows(stack, int(armed["acked"]))}

    answered = probe(conf["probes"], conf["ports"][1])
    reason = "" if healthy and (answers or not stack["url"]) else "not back after %d s" % found["waited"]
    emit("report", healthy=healthy, http=answers, markers=markers, files=files, integrity=integrity, writing=writing,
         failed=failed, reason=reason, answered=answered)
    emit("done")


def tamper():
    order = read_json(STATE + "/tamper.json")
    if not order or os.path.exists(STATE + "/tampered.json"):
        return
    removed = False
    if "database" in order:
        # connect() would make a file that is not there
        if os.path.isfile(order["database"]):
            con = sqlite3.connect(order["database"], timeout=30)
            try:
                with con:
                    removed = con.execute(order["delete"], (order["mark"],)).rowcount > 0
            finally:
                con.close()
    elif os.path.isfile(order["path"]):
        os.unlink(order["path"])
        removed = not os.path.exists(order["path"])
    write(STATE + "/tampered.json", json.dumps({"removed": removed}))


def main(argv):
    os.environ.setdefault("HOME", "/root")
    os.environ.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    os.environ["CI"] = "true"
    cmd = argv[0] if argv else ""
    if cmd == "tamper":
        tamper()
        return 0
    if cmd not in ("arm", "after"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if cmd == "arm":
            arm(os.path.dirname(os.path.abspath(__file__)))
        else:
            after()
    except Exception as e:  # whatever stopped it, the host is told
        text = str(e)
        emit("failed", step=cmd, detail="%s: %s" % (type(e).__name__, text[:600]),
             rate_limited=bool(re.search(r"toomanyrequests|429 Too Many", text)))
        if cmd == "after":
            emit("done")
    # at once: the guest is thrown away, and the host waits for it to be gone
    run(["systemctl", "poweroff", "--force", "--force"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
