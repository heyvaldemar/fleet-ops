#!/usr/bin/env python3
"""update.py CHECKOUT STATE SECONDS [--settle] - bring the drill's checkout to
the newest green main, when the owner has said so (PL_AUTO_UPDATE=1). pl.py
calls it between units, never while one runs, and gives it SECONDS in all.

It moves only forward, only to a commit of the public repository's main whose
checks are green, and only after every file that commit's guest.lock pins is
here with that sha256. Anything else leaves the checkout as it was. One line:

    current SHA         main is where the checkout is
    updated OLD NEW     the checkout moved
    stays WHY           it did not, and this is why
    settled SHA         with --settle: the files of an earlier move are in place

The commit it looks at is the newest one a check was started on: a push run, or
a run of a required workflow that the workflow merging for Dependabot
dispatched. A commit on which neither ran (the triage ledger, pushed with the
workflow's own token) is never moved to by itself.

Green: verify.yml, codeql.yml and secret-scan.yml succeeded on that commit
itself (a merge by Dependabot starts no push run: there, the dispatched
verify.yml), and every workflow started by a push anywhere between the checkout
and that commit ended well the newest time it ran. A success a person
dispatched counts for nothing, a failure does. A scheduled run is not a check of
a commit and is not asked.

Standard library only; git and curl, without a credential. Where a pinned file
goes is install.sh's to know.
"""
import calendar
import json
import os
import re
import signal
import subprocess
import sys
import time

REPO = "heyvaldemar/fleet-ops"
URL = "https://github.com/%s.git" % REPO
RUNS = "https://api.github.com/repos/%s/actions/runs?branch=main&per_page=100&page=%%d" % REPO
VERIFY = ".github/workflows/verify.yml"
# The workflows with no path filter that check this repository's code on every push
REQUIRED = (VERIFY, ".github/workflows/codeql.yml", ".github/workflows/secret-scan.yml")
# dependabot-automerge.yml dispatches verify.yml as this actor. A person's dispatch is not evidence
BOT = "github-actions[bot]"
WELL = ("success", "skipped", "neutral")
PAGES = 3
# How far behind the checkout may be and still be brought forward by itself
BEHIND = 30
SHA = re.compile(r"[0-9a-f]{40}")
# What only install.sh puts in place: a change to one of these waits for the owner
HERE_IN_REPO = "scripts/power-loss/"
HAND = re.compile(r"scripts/power-loss/(install\.sh|[^/]+\.(service|timer))")


class Stays(Exception):
    pass


class Clock:
    """What is left of the time pl.py gave."""

    def __init__(self, seconds):
        self.until = time.monotonic() + seconds

    def left(self):
        left = self.until - time.monotonic()
        if left <= 0:
            raise Stays("the update took longer than it may")
        return left


def command(args, clock, env=None):
    """Run it in a process group of its own, so that the time limit ends its children too."""
    limit = clock.left()
    with subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace", start_new_session=True) as p:
        try:
            out, err = p.communicate(timeout=limit)
        except BaseException as e:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if isinstance(e, subprocess.TimeoutExpired):
                raise Stays("the update took longer than it may")
            raise
    return p.returncode, out, err


def git(root, clock, *args, ok=(0,), whole=False):
    """(exit code, output) of git with no hooks and no credential: neither the owner's
    settings nor the machine's are read. `whole` keeps the output's own blank ends."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    code, out, _ = command(["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=", "-c", "gc.auto=0",
                            "-C", root, *args], clock, env)
    if code not in ok:
        raise Stays("git %s failed" % args[0])
    return code, out if whole else out.strip()


def pins(root, state, clock, *args):
    """One of install.sh's ways with the pinned files: --fetch LOCK, --settle, --discard."""
    code, _, err = command(["bash", os.path.join(root, HERE_IN_REPO, "install.sh"), *args], clock,
                           {**os.environ, "PL_STATE": state})
    if code != 0:
        said = err.strip().splitlines()
        raise Stays("a pinned file is not in place: %s" % (said[-1][:200] if said else "install.sh ended with %d" % code))


def runs(commits, since, clock):
    """The runs on main of these commits, page by page, newest first, until a run made before
    `since` (when the oldest of them was made) is in sight: nothing older can be theirs."""
    got = []
    for page in range(1, PAGES + 1):
        # -q first: no .curlrc is read, so no credential and no other address
        code, out, _ = command(["curl", "-q", "-fsSL", "-m", "60", "-H", "Accept: application/vnd.github+json", RUNS % page], clock)
        if code != 0:
            raise Stays("the checks cannot be read")
        try:
            batch = json.loads(out)["workflow_runs"]
            got += [{"id": int(r["id"]), "head_sha": r["head_sha"], "path": r["path"], "event": r["event"],
                     "status": r["status"], "conclusion": r["conclusion"], "actor": (r.get("actor") or {}).get("login")}
                    for r in batch if r["head_sha"] in commits
                    and (r["event"] == "push" or r["event"] == "workflow_dispatch" and r["path"] in REQUIRED)]
            seen = any(calendar.timegm(time.strptime(r["created_at"], "%Y-%m-%dT%H:%M:%SZ")) < since for r in batch)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Stays("the checks cannot be read")
        if seen or len(batch) < 100:
            return got
    raise Stays("the checkout is too far behind for the checks of every commit to be read")


def trusted(r):
    """Whether a run's success is evidence: started by a push, or dispatched by the bot."""
    return r["event"] == "push" or r["actor"] == BOT


def well(r):
    """Whether a run ended well. A required workflow that was skipped has checked nothing."""
    return r["status"] == "completed" and r["conclusion"] in (("success",) if r["path"] in REQUIRED else WELL)


def green(commits, at, found):
    """commits newest first; commits[at] is the one that would be moved to."""
    order = {sha: i for i, sha in enumerate(commits)}
    new = commits[at]
    newest = {}
    for r in sorted(filter(trusted, found), key=lambda r: (order[r["head_sha"]], -r["id"])):
        newest.setdefault((r["path"], r["event"]), r)
    pushed = any(r["event"] == "push" and r["head_sha"] == new for r in found)
    for path in REQUIRED if pushed else (VERIFY,):
        r = newest.get((path, "push" if pushed else "workflow_dispatch"))
        if r is None or r["head_sha"] != new:
            raise Stays("%s has not run on %s" % (os.path.basename(path), new[:7]))
    # A run a person dispatched that did not end well holds too, until a success that
    # counts, of the same workflow, is made after it on its commit or a later one
    held = [r for r in found if not trusted(r) and not well(r) and not any(
        t["path"] == r["path"] and trusted(t) and t["status"] == "completed" and t["conclusion"] == "success"
        and t["id"] > r["id"] and order[t["head_sha"]] <= order[r["head_sha"]] for t in found)]
    for r in sorted(newest.values(), key=lambda r: (r["path"], r["event"])) + held:
        name = os.path.basename(r["path"])
        if r["status"] != "completed":
            raise Stays("%s has not ended on %s" % (name, r["head_sha"][:7]))
        if not well(r):
            raise Stays("%s is %s on %s" % (name, r["conclusion"], r["head_sha"][:7]))


def pending(state):
    """Written before the checkout moves, removed by install.sh when its files are in place."""
    return os.path.join(state, "update.pending")


def update(root, state, clock):
    old = git(root, clock, "rev-parse", "HEAD")[1]
    if git(root, clock, "symbolic-ref", "--short", "-q", "HEAD", ok=(0, 1))[1] != "main":
        raise Stays("the checkout is not on main")
    if git(root, clock, "status", "--porcelain", "--untracked-files=no")[1]:
        raise Stays("the checkout has changes of its own")
    git(root, clock, "fetch", "--quiet", "--no-tags", URL, "main")
    tip = git(root, clock, "rev-parse", "FETCH_HEAD")[1]
    if not SHA.fullmatch(tip):
        raise Stays("main cannot be read")
    if tip == old:
        return "current " + old
    if git(root, clock, "merge-base", "--is-ancestor", old, tip, ok=(0, 1))[0] != 0:
        raise Stays("main is not a fast-forward of the checkout")
    commits = git(root, clock, "rev-list", "--first-parent", "%s..%s" % (old, tip))[1].split()
    if not commits or len(commits) > BEHIND:
        raise Stays("the checkout is more than %d commits behind: it needs the owner's hand" % BEHIND)
    # not the checkout's own date: main may have stood still for weeks under a pile of scheduled runs
    made = git(root, clock, "log", "--format=%ct", "%s..%s" % (old, tip))[1].split()
    found = runs(set(commits), min(map(int, made)), clock)
    at = next((i for i, c in enumerate(commits) if any(r["head_sha"] == c and trusted(r) for r in found)), None)
    if at is None:
        raise Stays("no check has started on anything newer than %s" % old[:7])
    green(commits, at, found)
    new = commits[at]
    changed = git(root, clock, "diff", "--name-only", "--no-renames", "-z", old, new)[1].split("\0")
    hand = sorted(n for n in changed if HAND.fullmatch(n))
    if hand:
        raise Stays("%s changes %s: the owner's hand is needed (install.sh)" % (new[:7], ", ".join(map(os.path.basename, hand))))
    os.makedirs(state, exist_ok=True)
    lock = os.path.join(state, "update.lock")
    with open(lock, "w", encoding="utf-8") as f:
        # as it is: what is fetched by and what is put in place by are then the same text
        f.write(git(root, clock, "show", "%s:%sguest.lock" % (new, HERE_IN_REPO), whole=True)[1])
    moved = False
    try:
        pins(root, state, clock, "--fetch", lock)
        if clock.left() < 30:
            raise Stays("the update took longer than it may")
        with open(pending(state), "w", encoding="utf-8") as f:
            f.write("%s %s\n" % (old, new))
        try:
            git(root, Clock(60), "merge", "--ff-only", "--quiet", new)
            moved = True
        finally:
            if not moved and git(root, Clock(60), "rev-parse", "HEAD")[1] == old:
                os.unlink(pending(state))
    finally:
        if not moved:
            pins(root, state, Clock(60), "--discard")
    try:
        pins(root, state, clock, "--settle")
    except (Stays, OSError, subprocess.SubprocessError):
        pass  # the marker stays, and the next start puts them in place before any unit
    return "updated %s %s" % (old, new)


def main(argv):
    if len(argv) not in (3, 4) or argv[3:] not in ([], ["--settle"]):
        print(__doc__, file=sys.stderr)
        return 2
    root, state, seconds = argv[:3]
    try:
        clock = Clock(float(seconds))
        if argv[3:]:
            pins(root, state, clock, "--settle")
            print("settled " + git(root, clock, "rev-parse", "HEAD")[1])
        else:
            print(update(root, state, clock))
    except Stays as why:
        print("stays %s" % why)
    except (OSError, subprocess.SubprocessError) as e:
        print("stays %s" % type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
