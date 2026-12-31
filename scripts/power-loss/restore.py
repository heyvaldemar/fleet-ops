#!/usr/bin/env python3
"""restore.py - how long a restore takes, by database size (docs/restore-time.md).

Part of the power-loss drill: the same guest, wall and records. pl.py imports it
for the host's side (the queue, the verdict, the summary) and runs these units
only when no power-loss unit is left, unless PL_RESTORE=0. guest.py
imports it inside the guest, for the two boots of such a unit:

    arm     the stack is up: a mark made through the application, the rows, one
            backup by the template's own loop, then an empty database with a
            later mark in it, and a clean shutdown
    after   the next boot: the template's restore script, timed, and then the
            proof that it restored

Standard library only.
"""
import hashlib
import json
import math
import os
import re
import secrets
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OWNER, SUFFIX = "heyvaldemar", "-traefik-letsencrypt-docker-compose"

# A unit's limit: it has to be over before the benchmark's runner asks at :05.
LIMIT_MINUTES = 50
LARGE, SMALL_LARGE = 10, 6
REPEATS = 3
TRIES = 3
# The stack that came back up is left alone this long before the restore: what
# its own start reads and writes is over by then and is not in the measurement.
IDLE_SECONDS = 90
STEADY_SECONDS = 30
COMPRESSIBLE = 0.25
SEED = "pl-restore-1"
# One blob for this many rows puts about a tenth of the size in the blobs.
ROWS_PER_BLOB = 750
BLOB_CHUNKS = 1600  # of 64 bytes: 100 KiB
CALIBRATE, BATCH = 64, 100  # in blobs, each with its rows
TIMES = ("backup_seconds", "restore_seconds", "load_seconds", "healthy_seconds", "answer_seconds")
FIELDS = TIMES + ("size_bytes", "archive_bytes", "before", "after", "commit", "script_sha256", "guest_size", "harness")
PHASES = ("probe", "negative", "slow", "restore")

APPS = {
    "keycloak": {
        "engine": "postgres", "db": "postgres", "app": "keycloak", "volume": "keycloak-postgres", "prefix": "KEYCLOAK_",
        "script": "keycloak-restore-database.sh", "stdin": "{archive}\nDESTROY\n",
        "load_from": "Restoring database from", "load_to": "Restore completed.",
        "slow": {"KEYCLOAK_POSTGRES_CPU_LIMIT": "0.5", "KEYCLOAK_BACKUPS_CPU_LIMIT": "0.25"}},
    "wordpress": {
        "engine": "mariadb", "db": "mariadb", "app": "wordpress", "volume": "mariadb-data", "prefix": "",
        "script": "wordpress-restore-database.sh", "stdin": None,
        "load_from": "Restoring ", "load_to": "Restored ",
        "slow": {"WORDPRESS_MARIADB_CPU_LIMIT": "0.5", "WORDPRESS_BACKUPS_CPU_LIMIT": "0.25"}},
}

WORDS = ("account address amount archive audit balance branch budget channel charge client comment contract copy "
         "credit customer delivery detail device document draft entry error event field file folder format group "
         "history image index invoice item journal label limit list location member message method note notice "
         "number object office order owner package page payment period permit person plan policy price product "
         "profile project quote rate reason receipt record region report request result review role rule schedule "
         "section service session setting source stage status stock summary supplier task team template ticket "
         "title total type unit update user value version view warehouse week window").split()


# =============================================================================
# the host
# =============================================================================
def queue(path=None):
    """[(phase, template, size, repeat)] in the order the file has them. The
    size is a number of GiB or "large"."""
    out = []
    with open(path or os.path.join(HERE, "restore-queue.tsv"), encoding="utf-8") as f:
        for number, line in enumerate(f, 1):
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.rstrip("\n").split("\t")
            if (len(fields) != 4 or fields[0] not in PHASES or fields[1] not in APPS
                    or not re.fullmatch(r"large|[1-9]\d?", fields[2]) or not re.fullmatch(r"[1-9]", fields[3])):
                raise ValueError("restore-queue.tsv:%d: phase, template, GiB and repeat, tab separated" % number)
            out.append((fields[0], fields[1], fields[2] if fields[2] == "large" else int(fields[2]), int(fields[3])))
    return out


def mine(recs, made_with):
    """The restore records this version of the drill made: no other counts."""
    return [r for r in recs if r.get("kind") == "restore" and r.get("harness") == made_with]


def of(recs, phase, template, gib=None, repeat=None):
    return [r for r in recs if r.get("phase") == phase and r.get("template") == template
            and (gib is None or r.get("size_gib") == gib) and (repeat is None or r.get("repeat") == repeat)]


def finished(recs, phase):
    """Whether these records of one line of the queue end it. A repeat is never
    replaced. A probe or a control that measured nothing is tried again, except
    a probe that ran out of time or disk: that is its answer."""
    real = [r for r in recs if not r.get("rate_limited")]
    if phase == "restore":
        return bool(real)
    return any(r.get("outcome") in ("restored", "restore_failed") or (phase == "probe" and r.get("limit_hit"))
               for r in real) or len(real) >= TRIES


def large_size(recs):
    """The large size, or None while the probes have not said."""
    probes = [r for r in recs if r.get("phase") == "probe"]
    if any(r.get("limit_hit") for r in probes):
        return SMALL_LARGE
    done = {r.get("template") for r in probes if r.get("outcome") in ("restored", "restore_failed")}
    return LARGE if done >= set(APPS) else None


def expected(recs, cut, template, gib):
    """Minutes to keep before the benchmark's ask: half as much again as the
    longest unit of this template and size, or the whole limit."""
    own = [r["minutes"] for r in recs
           if r.get("template") == template and r.get("size_gib") == gib and r.get("outcome") == "restored" and r.get("minutes")]
    if "restore %s" % template in cut or not own:
        return LIMIT_MINUTES
    return min(LIMIT_MINUTES, math.ceil(max(own) * 1.5))


def pick(recs, made_with, release_of, commit_of, new_pulls, left, in_time=lambda minutes: True, cut=(), lines=None):
    """(("unit", "restore", template, release, minutes), job), or
    (("stop"|"wait", why), None), or (("empty",), None)."""
    ours = mine(recs, made_with)
    for phase, template, size, repeat in lines if lines is not None else queue():
        gib = large_size(ours) if size == "large" else size
        if gib is None:
            return ("stop", "the probes have not said which size is the large one"), None
        here = of(ours, phase, template, gib, repeat)
        if phase == "negative" and any(r.get("control_ok") is False for r in here):
            return ("stop", "the negative control of %s was not refused: no restore time of it can be trusted" % template), None
        if finished(here, phase):
            if phase in ("probe", "negative") and not any(
                    r.get("outcome") in ("restored", "restore_failed") or r.get("limit_hit") for r in here):
                return ("stop", "%s of %s: %d tries measured nothing" % (phase, template, TRIES)), None
            continue
        # one release of a template for the whole queue: the first unit's
        earlier = [r for r in ours if r.get("template") == template and r.get("release") and r.get("commit")]
        release = earlier[0]["release"] if earlier else release_of(template)
        commit = earlier[0]["commit"] if earlier else release and commit_of(template, release)
        if not release or not commit:
            return ("wait", "the release of %s or its commit cannot be read" % template), None
        need = expected(ours, cut, template, gib)
        if not in_time(need):
            return ("wait", "the restore unit of %s would not be over before the benchmark asks" % template), None
        if new_pulls(template, release) > left:
            return ("wait", "the pull budget of this six hours is used up"), None
        job = {"phase": phase, "template": template, "gib": gib, "repeat": repeat, "commit": commit, "need": need}
        return ("unit", "restore", template, release, LIMIT_MINUTES), job
    return ("empty",), None


def commit_of(template, release):
    """The commit a release tag names, or None."""
    ref = "refs/tags/" + release
    try:
        said = subprocess.run(["git", "ls-remote", "--tags", "https://github.com/%s/%s%s" % (OWNER, template, SUFFIX),
                               ref, ref + "^{}"], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = dict(reversed(line.split("\t", 1)) for line in said.stdout.splitlines() if "\t" in line)
    sha = found.get(ref + "^{}") or found.get(ref)
    return sha if said.returncode == 0 and sha and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def base(job, tree):
    """What a unit's record says before anything runs."""
    with open(os.path.join(tree, APPS[job["template"]]["script"]), "rb") as f:
        script = hashlib.sha256(f.read()).hexdigest()
    return {"phase": job["phase"], "size_gib": job["gib"], "repeat": job["repeat"], "commit": job["commit"],
            "script_sha256": script}


def drop_cache(paths):
    """The guest's disk file and the image under it, flushed and dropped from
    this machine's page cache, which an unprivileged user may do for files it
    can read. False where that cannot be done: then nothing starts cold."""
    if not hasattr(os, "posix_fadvise"):
        return False
    try:
        for path in paths:
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
    except OSError:
        return False
    return True


def number(value):
    """A time the guest reported: a number of seconds, or None."""
    return round(float(value), 1) if type(value) in (int, float) and 0 <= value < 10 ** 6 else None


def sums(value):
    """Rows and checksum by table, as the guest reported them, or None."""
    if not isinstance(value, dict) or sorted(value) != ["pl_blobs", "pl_rows"]:
        return None
    if not all(isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) and x.isdigit() for x in v) for v in value.values()):
        return None
    return value


def verdict(job, armed, report):
    """What one unit found, from what the guest said before and after the
    reboot. Times are kept only when the proof holds."""
    before, after = sums(armed.get("before")), sums(report.get("after"))
    out = {"before": before, "after": after, "size_bytes": armed.get("size_bytes"), "archive_bytes": armed.get("archive_bytes"),
           "backup_seconds": number(armed.get("backup_seconds"))}
    out.update({k: number(report.get(k)) for k in TIMES if k != "backup_seconds"})
    code = report.get("exit")
    # nothing was measured, whatever the line of the queue was for
    if report.get("reason"):
        return dict(out, outcome="not_measured", result="not_measured", reason=str(report["reason"])[:200])
    if type(code) is not int:
        return dict(out, outcome="not_measured", result="not_measured", reason="the script's exit was not reported")
    wrong = []
    if job["phase"] == "negative":
        # nothing about an archive that is cut short may count: the script has to
        # refuse it and leave the database as it was
        out["control_ok"] = code != 0 and report.get("second_mark_gone") is False
        wrong = ["the archive was cut short"]
    elif code != 0:
        wrong = ["the script exited %d" % code]
    else:
        if before is None or after != before:
            wrong.append("the rows or their checksum differ")
        if not armed.get("indexes") or report.get("indexes") != armed.get("indexes"):
            wrong.append("the indexes differ")
        if report.get("second_mark_gone") is not True:
            wrong.append("the second mark is still there")
        if report.get("answer_holds") is not True or out["answer_seconds"] is None:
            wrong.append("no correct answer")
        if out["healthy_seconds"] is None:
            wrong.append("not every service came back healthy")
        if not wrong and (out["load_seconds"] is None or out["restore_seconds"] is None):
            return dict(out, outcome="not_measured", result="not_measured", reason="the script's own lines were not found")
    outcome = "restore_failed" if wrong else "restored"
    return dict(out, outcome=outcome, result="measured", reason="; ".join(wrong))


def seal(job, rec, hide):
    """The record as it is kept, whichever way its unit ended: an outcome, no
    time unless it restored, and no path of this machine."""
    if rec.get("result") != "measured":
        rec["outcome"] = "not_measured"
        rec.pop("control_ok", None)
    reason = str(rec.get("reason", "")).replace("before the power cut", "in the first boot").replace(
        "after the power cut", "in the second boot")
    for path, word in hide:
        reason = reason.replace(path, word)
    rec["reason"] = reason
    rec.setdefault("outcome", "not_measured")
    rec["limit_hit"] = rec["outcome"] == "not_measured" and bool(
        re.search(r"stopped at its limit|limit of \d+ minutes ran out|disk ran low|No space left", reason))
    if rec["outcome"] != "restored":
        for key in TIMES:
            rec.pop(key, None)
    for key in ("phase", "size_gib", "repeat", "commit"):
        rec.setdefault(key, job[{"size_gib": "gib"}.get(key, key)])
    return rec


# --- the summary -------------------------------------------------------------
def whole(rec):
    return rec.get("outcome") == "restored" and all(rec.get(k) not in (None, "") for k in FIELDS)


def spread(values):
    """(median, lowest, highest) in tenths, so that the edge of a rule is exact."""
    tenths = sorted(int(round(v * 10)) for v in values)
    middle = len(tenths) // 2
    median = tenths[middle] if len(tenths) % 2 else (tenths[middle - 1] + tenths[middle]) / 2
    return median, tenths[0], tenths[-1]


def unsteady(values):
    """A range over 20% of the median."""
    median, low, high = spread(values)
    return 5 * (high - low) > median


def differ(one, two):
    """Ranges that do not overlap and medians more than 20% of the larger apart."""
    a, b = spread(one), spread(two)
    apart = a[2] < b[1] or b[2] < a[1]
    return apart and 5 * abs(a[0] - b[0]) > max(a[0], b[0])


def slow_shows(slow, normal):
    """The slowed load is over every normal one by more than 20% of their median."""
    median, _, high = spread(normal)
    return 5 * (spread([slow])[0] - high) > median


def control_word(ours, template):
    """Why no time of this template is used, or ""."""
    if not any(r.get("control_ok") is True for r in of(ours, "negative", template)):
        return "the negative control has not been refused"
    slowed = [r for r in of(ours, "slow", template) if whole(r)]
    normal = [r for r in of(ours, "restore", template, 1) if whole(r)]
    if not slowed or len(normal) < REPEATS:
        return "the difference control cannot be judged yet"
    if not slow_shows(slowed[0]["load_seconds"], [r["load_seconds"] for r in normal]):
        return "half the CPU did not make the load slower than the normal repeats by more than the noise"
    return ""


def said(values):
    median, low, high = spread(values)
    if unsteady(values):
        return "unsteady %.1f-%.1f" % (low / 10, high / 10)
    return "%.1f (%.1f-%.1f)" % (median / 10, low / 10, high / 10)


def cell(ours, template, gib):
    """The three whole records of a cell, or why it is incomplete."""
    found = [r for n in range(1, REPEATS + 1) for r in of(ours, "restore", template, gib, n) if not r.get("rate_limited")]
    good = [r for r in found if whole(r)]
    if len(good) == REPEATS and sorted(r["repeat"] for r in good) == list(range(1, REPEATS + 1)):
        return good, ""
    notes = [name for name in ("restore_failed", "not_measured") for r in found if r.get("outcome") == name]
    notes += ["a record with a field missing" for r in found if r.get("outcome") == "restored" and not whole(r)]
    return None, "incomplete: %d of %d restored%s" % (len(good), REPEATS, " (%s)" % ", ".join(notes) if notes else "")


def summary(recs, made_with):
    """The lines pl.py summary adds. A probe's times are never among them."""
    ours = mine(recs, made_with)
    if not any(r.get("kind") == "restore" for r in recs):
        return []
    large = large_size(ours)
    out = ["restore time (docs/restore-time.md), large size: %s" % ("%d GiB" % large if large else "not decided")]
    older = sum(1 for r in recs if r.get("kind") == "restore") - len(ours)
    if older:
        out.append("  %d record(s) of another version of the drill are not counted" % older)
    sizes = [1, 3, large or LARGE]
    cells = {}
    for template in APPS:
        held = control_word(ours, template)
        for gib in sizes:
            good, why = cell(ours, template, gib)
            if held or why:
                out.append("  %s %d GiB: %s" % (template, gib, why or "no time is used: " + held))
                continue
            cells[(template, gib)] = good
            out.append("  %s %d GiB: %s; archive %d bytes" % (
                template, gib, "; ".join("%s %s s" % (k[:-len("_seconds")], said([r[k] for r in good])) for k in TIMES),
                sorted(r["archive_bytes"] for r in good)[1]))
    pairs = [((t, a), (t, b)) for t in APPS for a, b in zip(sizes, sizes[1:])]
    pairs += [(("keycloak", gib), ("wordpress", gib)) for gib in sizes]
    for one, two in pairs:
        if one in cells and two in cells:
            told = [k[:-len("_seconds")] for k in TIMES if differ([r[k] for r in cells[one]], [r[k] for r in cells[two]])]
            out.append("  %s %d GiB against %s %d GiB: differ in %s" % (one + two + (", ".join(told) or "nothing",)))
    return out


# =============================================================================
# the guest: `g` is guest.py's own namespace
# =============================================================================
def asleep(template):
    """The backup loop waits a day: no backup runs while rows are made or while
    a restore is timed."""
    prefix = APPS[template]["prefix"]
    return {prefix + "BACKUP_INIT_SLEEP": "24h", prefix + "BACKUP_INTERVAL": "24h"}


def phrases():
    """64 lines of 64 characters from the fixed list, the same every time."""
    out = []
    for n in range(64):
        picked = hashlib.sha256(("%s:%d" % (SEED, n)).encode()).digest()
        out.append((" ".join(WORDS[b % len(WORDS)] for b in picked[:16]) + " " * 64)[:64])
    return out


def query(g, container, engine, text, timeout=3600):
    """Lines of the answer. The client runs in the database's own container and
    takes its credentials from there, so none is in an argument."""
    client = ('exec psql -X -q -t -A -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' if engine == "postgres" else
              'MYSQL_PWD="$MARIADB_PASSWORD" exec mariadb -N -B -u "$MARIADB_USER" "$MARIADB_DATABASE"')
    code, out = g.run(["docker", "exec", "-i", container, "sh", "-c", client], timeout, input=text)
    if code:
        raise g.Failed("the database refused: " + " | ".join(out.strip().splitlines()[-3:])[:400])
    return [line for line in out.splitlines() if line]


def schema(engine):
    if engine == "postgres":
        return ["CREATE TABLE pl_rows (id bigint PRIMARY KEY, at timestamp NOT NULL, code text NOT NULL, hashed text NOT NULL, "
                "worded text NOT NULL);", "CREATE TABLE pl_blobs (id bigint PRIMARY KEY, body bytea NOT NULL);"]
    return ["CREATE TABLE pl_rows (id bigint PRIMARY KEY, at datetime NOT NULL, code char(32) NOT NULL, hashed text NOT NULL, "
            "worded text NOT NULL) ENGINE=InnoDB;",
            "CREATE TABLE pl_blobs (id bigint PRIMARY KEY, body longblob NOT NULL) ENGINE=InnoDB;"]


def indexes(engine, make):
    if make:
        return ["CREATE INDEX pl_rows_code ON pl_rows (code);", "CREATE INDEX pl_rows_at ON pl_rows (at);"]
    on = "" if engine == "postgres" else " ON pl_rows"
    return ["DROP INDEX pl_rows_code%s;" % on, "DROP INDEX pl_rows_at%s;" % on]


def inserts(engine, first, blobs):
    """The statements for blobs first .. first+blobs-1 and the rows that go with
    them. Every value comes from the seed and the row's number."""
    low, high = (first - 1) * ROWS_PER_BLOB + 1, (first - 1 + blobs) * ROWS_PER_BLOB
    lines = ", ".join("'%s'" % p for p in phrases())
    if engine == "postgres":
        hashed = " || ".join("replace(encode(sha512(convert_to('%s:%d:' || g, 'UTF8')), 'base64'), E'\\n', '')" % (SEED, n)
                             for n in range(6))
        worded = " || ".join("p.w[1 + get_byte(x.m, %d) %% 64]" % n for n in range(8))
        return ["INSERT INTO pl_rows SELECT g, timestamp '2026-01-01' + g * interval '1 second', md5('%s:c:' || g), %s, %s "
                "FROM generate_series(%d, %d) AS g, LATERAL (SELECT decode(md5('%s:w:' || g), 'hex') AS m) AS x, "
                "(SELECT ARRAY[%s] AS w) AS p;" % (SEED, hashed, worded, low, high, SEED, lines),
                "INSERT INTO pl_blobs SELECT b, string_agg(sha512(convert_to('%s:b:' || b || ':' || i, 'UTF8')), ''::bytea "
                "ORDER BY i) FROM generate_series(%d, %d) AS b, generate_series(1, %d) AS i GROUP BY b;"
                % (SEED, first, first + blobs - 1, BLOB_CHUNKS)]
    hashed = "CONCAT(%s)" % ", ".join("REPLACE(TO_BASE64(UNHEX(SHA2(CONCAT('%s:%d:', seq), 512))), '\\n', '')" % (SEED, n)
                                      for n in range(6))
    worded = "CONCAT(%s)" % ", ".join("ELT(1 + CONV(SUBSTR(MD5(CONCAT('%s:w:', seq)), %d, 2), 16, 10) %% 64, %s)"
                                      % (SEED, 2 * n + 1, lines) for n in range(8))
    return ["INSERT INTO pl_rows SELECT seq, TIMESTAMP '2026-01-01 00:00:00' + INTERVAL seq SECOND, MD5(CONCAT('%s:c:', seq)), "
            "%s, %s FROM seq_%d_to_%d;" % (SEED, hashed, worded, low, high),
            "SET SESSION group_concat_max_len = 200000; INSERT INTO pl_blobs SELECT b.seq, GROUP_CONCAT(UNHEX(SHA2(CONCAT("
            "'%s:b:', b.seq, ':', i.seq), 512)) ORDER BY i.seq SEPARATOR '') FROM seq_%d_to_%d AS b, seq_1_to_%d AS i "
            "GROUP BY b.seq;" % (SEED, first, first + blobs - 1, BLOB_CHUNKS)]


def size(g, container, engine):
    """The database's size as the engine reports it, in bytes."""
    if engine == "postgres":
        return int(query(g, container, engine, "SELECT pg_database_size(current_database());")[-1])
    return int(query(g, container, engine, "ANALYZE TABLE pl_rows, pl_blobs;\nSELECT SUM(data_length + index_length) "
                     "FROM information_schema.tables WHERE table_schema = DATABASE();")[-1])


def load(g, container, engine, target):
    """Rows until the engine reports the target. A first part says how much one
    batch adds; the rest goes in without the secondary indexes."""
    def add(first, blobs):
        for statement in inserts(engine, first, blobs):
            query(g, container, engine, statement)

    query(g, container, engine, "\n".join(schema(engine)))
    empty = size(g, container, engine)
    add(1, CALIBRATE)
    query(g, container, engine, "\n".join(indexes(engine, True)))
    each = max(1, (size(g, container, engine) - empty) / CALIBRATE)
    done, goal = CALIBRATE, CALIBRATE + max(0, math.ceil((target - size(g, container, engine)) / each))
    query(g, container, engine, "\n".join(indexes(engine, False)))
    while done < goal:
        blobs = min(BATCH, goal - done)
        add(done + 1, blobs)
        done += blobs
        g.emit("step", step="rows: %d of %d batches" % (done, goal))
    query(g, container, engine, "\n".join(indexes(engine, True)))
    reached = size(g, container, engine)
    while reached < target:
        add(done + 1, BATCH)
        done += BATCH
        reached = size(g, container, engine)
    return reached


def checksums(g, container, engine):
    """({table: [rows, a sum over every row that no order changes]}, the
    indexes), or (None, None) when the tables cannot be read."""
    if engine == "postgres":
        part = "('x' || substr(md5(%s), 1, 15))::bit(60)::bigint"
        texts = (("pl_rows", "t::text"), ("pl_blobs", "t.id::text || md5(t.body)"))
        ask = ["SELECT count(*) || '|' || coalesce(sum(%s), 0) FROM %s AS t;" % (part % text, table) for table, text in texts]
        listed = "SELECT indexname FROM pg_indexes WHERE tablename IN ('pl_rows', 'pl_blobs') ORDER BY 1;"
    else:
        part = "CAST(CONV(SUBSTR(MD5(%s), 1, 15), 16, 10) AS UNSIGNED)"
        texts = (("pl_rows", "CONCAT_WS('|', id, at, code, hashed, worded)"), ("pl_blobs", "CONCAT_WS('|', id, MD5(body))"))
        ask = ["SELECT CONCAT(COUNT(*), '|', COALESCE(SUM(%s), 0)) FROM %s;" % (part % text, table) for table, text in texts]
        listed = ("SELECT DISTINCT CONCAT(table_name, '.', index_name) FROM information_schema.statistics "
                  "WHERE table_schema = DATABASE() AND table_name IN ('pl_rows', 'pl_blobs') ORDER BY 1;")
    try:
        found = {table: query(g, container, engine, one)[-1].split("|") for (table, _), one in zip(texts, ask)}
        return found, query(g, container, engine, listed)
    except (g.Failed, IndexError):
        return None, None


def second_mark_there(g, container, engine):
    """True or False, None when the database cannot be asked."""
    where = "current_schema()" if engine == "postgres" else "DATABASE()"
    try:
        found = query(g, container, engine, "SELECT count(*) FROM information_schema.tables "
                      "WHERE table_name = 'pl_after' AND table_schema = %s;" % where)
    except g.Failed:
        return None
    return found[-1] != "0"


# --- the application, over HTTPS ---------------------------------------------
def own(url):
    """Whether this address is the machine's own loopback."""
    try:
        return socket.gethostbyname(urllib.parse.urlsplit(url).hostname or "").startswith("127.")
    except (OSError, UnicodeError):
        return False


def https(url, body=None, headers=None, form=False, timeout=30):
    """(status, text). The guest has no certificate authority for the name it
    serves: the proxy's certificate is its own. So the certificate is not
    checked, and for that reason nothing is sent to a name that is not this
    machine's loopback (the template's workflow puts it in /etc/hosts)."""
    if not own(url):
        return 0, ""
    headers = dict(headers or {})
    data = None
    if body is not None:
        data = (urllib.parse.urlencode(body) if form else json.dumps(body)).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=timeout,
                                    context=ssl._create_unverified_context()) as r:
            return r.status, r.read(1 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception:
        return 0, ""


def holds_mark(template, origin, mark):
    """Whether a public request shows the mark the application was given."""
    path, key = ("/realms/" + mark, "realm") if template == "keycloak" else ("/?rest_route=/", "name")
    status, text = https(origin + path, timeout=5)
    try:
        return status == 200 and json.loads(text)[key] == mark
    except (ValueError, KeyError, TypeError):
        return False


def make_mark(g, template, origin, mark, settings):
    """A realm, or the title a new site is installed with. No password or token
    is printed."""
    if template == "keycloak":
        status, text = https(origin + "/realms/master/protocol/openid-connect/token",
                             {"grant_type": "password", "client_id": "admin-cli",
                              "username": settings.get("KEYCLOAK_ADMIN_USERNAME", ""),
                              "password": settings.get("KEYCLOAK_ADMIN_PASSWORD", "")}, form=True)
        if status != 200:
            raise g.Failed("keycloak did not let its administrator in: %d" % status)
        status, _ = https(origin + "/admin/realms", {"realm": mark, "enabled": True},
                          {"Authorization": "Bearer " + json.loads(text)["access_token"]})
    else:
        password = secrets.token_urlsafe(24)
        status, _ = https(origin + "/wp-admin/install.php?step=2",
                          {"weblog_title": mark, "user_name": "pldrill", "admin_password": password,
                           "admin_password2": password, "pw_weak": "1", "admin_email": "pldrill@example.com",
                           "blog_public": "0"}, form=True, timeout=300)
    for _ in range(30):
        if holds_mark(template, origin, mark):
            return
        time.sleep(2)
    raise g.Failed("the application does not show the mark it was given (it answered %d)" % status)


# --- the first boot ----------------------------------------------------------
def container_of(g, project, service):
    found = [c["id"] for c in g.containers(project) or [] if c["service"] == service]
    if not found:
        raise g.Failed("the service %s has no container" % service)
    return found[0]


def backup_lines(text):
    """(seconds the database backup took, the archive's path, its bytes), None
    while it has not ended. Times are Docker's own stamps on the loop's lines."""
    def stamp(word):
        head, _, part = word.rstrip("Z").partition(".")
        return time.mktime(time.strptime(head, "%Y-%m-%dT%H:%M:%S")) + float("0." + (part or "0"))

    started = {}
    for line in text.splitlines():
        m = re.match(r"(\S+) .*Starting (?:database )?backup to (\S+)$", line)
        if m:
            started[m.group(2)] = stamp(m.group(1))
        m = re.match(r"(\S+) .*(?:Database backup|Backup) OK: (\S+) \((\d+) bytes\)", line)
        if m and m.group(2) in started:
            return round(stamp(m.group(1)) - started[m.group(2)], 1), m.group(2), int(m.group(3))
    return None


def take_backup(g, template, tree, env, files):
    app = APPS[template]
    env = dict(env, **{app["prefix"] + "BACKUP_INIT_SLEEP": "15s"})
    g.must(g.compose(files, env["COMPOSE_PROJECT_NAME"]) + ["up", "-d", "backups"], cwd=tree, env={**os.environ, **env})
    container = container_of(g, env["COMPOSE_PROJECT_NAME"], "backups")
    while True:  # the unit's own limit is the host's
        code, out = g.run(["docker", "logs", "--timestamps", container], 120)
        if re.search(r"(?i)(database )?backup FAILED", out) and backup_lines(out) is None:
            raise g.Failed("the template's backup failed")
        found = backup_lines(out)
        if found:
            return found
        time.sleep(5)


def empty_database(g, job, tree, env, files, baseline, stack):
    """The same stack on a database that was never written. Everything else,
    the archive among it, stays."""
    app, project = APPS[job["template"]], env["COMPOSE_PROJECT_NAME"]
    env = dict(env, **(app["slow"] if job["phase"] == "slow" else {}))
    said_env = {**os.environ, **env}
    g.must(g.compose(files, project) + ["down"], cwd=tree, env=said_env)
    g.must(["docker", "volume", "rm", "%s_%s" % (project, app["volume"])])
    g.must(g.compose(files, project) + ["up", "-d"], 1800, cwd=tree, env=said_env)
    found = g.watch(stack, baseline, 900)
    if found["healthy"] is None:
        raise g.Failed("the stack was not healthy on an empty database")
    g.run(["fstrim", "/"], 600)


def arm(g, conf, stack, env, files, baseline, facts):
    """The first boot of a restore unit. Ends in a clean shutdown."""
    template = conf["template"]
    job = dict(conf["restore"], template=template)
    app, tree, project = APPS[template], stack["tree"], stack["project"]
    origin = "https://" + env["APP_HOSTNAME"]
    mark = "pl-%s-first" % conf["token"]

    g.emit("step", step="make the first mark through the application")
    make_mark(g, template, origin, mark, g.env_file(os.path.join(tree, ".env")))
    g.emit("step", step="make the rows")
    container = container_of(g, project, app["db"])
    reached = load(g, container, app["engine"], job["gib"] << 30)
    before, listed = checksums(g, container, app["engine"])
    if before is None:
        raise g.Failed("the rows cannot be read back before the backup")

    g.emit("step", step="one backup by the template's own loop")
    seconds, archive, bytes_ = take_backup(g, template, tree, env, files)
    if bytes_ < COMPRESSIBLE * reached:
        raise g.Failed("the data is too compressible: the archive is %d bytes of a database of %d" % (bytes_, reached))

    g.emit("step", step="start again on an empty database")
    empty_database(g, job, tree, env, files, baseline, stack)
    container = container_of(g, project, app["db"])
    query(g, container, app["engine"], "CREATE TABLE pl_after (v varchar(80)); INSERT INTO pl_after VALUES ('pl-second');")
    # the proof has to fail here, or it proves nothing later
    if checksums(g, container, app["engine"])[0] == before or holds_mark(template, origin, mark) \
            or second_mark_there(g, container, app["engine"]) is not True:
        raise g.Failed("the proof does not fail on an empty database")

    g.emit("armed", **facts, stack={k: stack[k] for k in ("project", "ignore", "url", "ok", "env")}, baseline=baseline,
           size_bytes=reached, before=before, indexes=listed, backup_seconds=seconds, archive_bytes=bytes_,
           archive=os.path.basename(archive), archive_path=archive, origin=origin, first_mark=mark)
    # a clean shutdown, not the one main() ends a unit with: the disk is read again
    os.sync()
    g.run(["systemctl", "poweroff"])
    time.sleep(900)


# --- the second boot ---------------------------------------------------------
def time_script(g, template, stack, baseline, command, stdin, origin, mark, clock=time.monotonic):
    """Run the restore script and watch it, the services and the application.
    Seconds from the moment the script was started."""
    app = APPS[template]
    lines = []
    began = clock()
    script = subprocess.Popen(command, cwd=stack["tree"], env={**os.environ, **stack["env"]},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")

    def read():
        for line in script.stdout:
            lines.append((clock() - began, line.rstrip()))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        script.stdin.write(stdin or "")
        script.stdin.close()
    except OSError:
        pass  # it ended without reading
    healthy = since = answered = ended = None
    down = False
    while True:
        now = clock() - began
        found = g.containers(stack["project"])
        bad = g.judge(found, baseline, stack["ignore"])
        down = down or any(c["service"] == app["app"] for c in bad)
        if down and found and not bad:
            since = now if since is None else since
            if healthy is None and now - since >= STEADY_SECONDS:
                healthy = since
        else:
            since = None
        if answered is None and holds_mark(template, origin, mark):
            answered = clock() - began
        if ended is None and script.poll() is not None:
            ended = clock() - began
        if ended is not None and (script.returncode != 0 or (healthy is not None and answered is not None)
                                  or clock() - began - ended > 900):
            break
        time.sleep(1)
    reader.join(10)

    def at(word):
        return next((t for t, line in lines if word in line), None)

    start, stop = at(app["load_from"]), at(app["load_to"])
    hide = {**g.env_file(os.path.join(stack["tree"], ".env")), **stack["env"]}
    for _, line in lines[-40:]:
        g.emit("log", service="restore", line=g.scrub(line, hide)[-300:])
    return {"exit": script.returncode, "restore_seconds": ended, "healthy_seconds": healthy, "answer_seconds": answered,
            "load_seconds": None if start is None or stop is None else stop - start}


def after(g, conf, armed, tree="/opt/pl/template"):
    """The second boot of a restore unit: what the report says. The script is
    run from the tree the first boot set up, where its .env is."""
    job, template = conf["restore"], conf["template"]
    app = APPS[template]
    stack = dict(armed["stack"], tree=tree)
    found = g.watch(stack, armed["baseline"], 900)
    if found["healthy"] is None:
        return {"reason": "the stack did not come up again after the reboot"}
    time.sleep(IDLE_SECONDS)
    container = container_of(g, stack["project"], app["db"])
    if second_mark_there(g, container, app["engine"]) is not True:
        return {"reason": "the empty database is not there any more before the restore"}
    if job["phase"] == "negative":
        backups = container_of(g, stack["project"], "backups")
        g.must(["docker", "exec", backups, "truncate", "-s", str(armed["archive_bytes"] // 2), armed["archive_path"]])
    command = ["./" + app["script"]] + ([] if app["stdin"] else [armed["archive"]])
    stdin = app["stdin"].format(archive=armed["archive"]) if app["stdin"] else None
    said_ = time_script(g, template, stack, armed["baseline"], command, stdin, armed["origin"], armed["first_mark"])
    # the clocks have stopped: what is read from here on costs no measured second
    container = container_of(g, stack["project"], app["db"])
    there = second_mark_there(g, container, app["engine"])
    said_["second_mark_gone"] = None if there is None else not there
    if said_["exit"] == 0:
        said_["after"], said_["indexes"] = checksums(g, container, app["engine"])
        said_["answer_holds"] = holds_mark(template, armed["origin"], armed["first_mark"])
    return said_
