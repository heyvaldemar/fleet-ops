# The power-loss drill

The host loses power. No service is stopped, nothing is synced. When the power
is back, which stacks come up by themselves, after how many seconds, and is the
data written before the cut still there?

Every template's CI answers other questions: does it deploy, does an upgrade
from the previous release work, does a clean machine restore from a backup. None
of them answers this one. The drill in `scripts/power-loss/` does, one template
at a time.

## One unit

One template in one new QEMU guest.

1. The newest release is brought up with the steps of the template's own
   workflow (its networks, its `.env`, its hosts entries), then `up -d`. The
   unit waits until every service is running and healthy and the page answers.
2. Markers are written the way the template's `tests/dr-drill.sh` writes them: a
   database row and a file in the data directory. Where that drill names no
   database engine and the application keeps a SQLite file, the application is
   asked for a row of its own (below). After 90 seconds, a second row and a
   second file, and the power is cut at once.
3. `SIGKILL` to the QEMU process. No `sync`, no container stopped, no shutdown.
4. The same guest starts from the same disk and nobody touches it. The drill
   watches what Docker brings back, for up to 15 minutes, and reads the markers.
5. One line of JSON: template, release, whether it came up, seconds from power
   on to healthy and to the first answer over HTTPS, whether the data is intact,
   what was read to say so, and what did not come back.

If Docker does not answer when the power is back, nobody can say what came
back. The unit is `not_measured`: not a failed stack and not lost data. The
guest writes what systemd knows about Docker into the unit's `services.log`,
with anything that reads like a credential taken out, and `pl.py summary` counts
these units on their own: one that repeats is a finding about Docker after a
power cut. A boot that dropped a job to break an ordering cycle is a fault of the
drill, and is not measured either.

A release with no `tests/dr-drill.sh` is not measured: nothing of the template's
own says how a marker is written and read. Its record says `not_measured` and
why, and no guest starts for it. At the time of writing that is 7 of the 50
templates on the queue, so a full round measures 43 of 50, which is not the same
as the fleet being checked. `pl.py summary` ends with that count.

## What is judged

| The template | Database | Judged |
|---|---|---|
| its drill names an engine (PostgreSQL, MariaDB and so on) | `server` | both rows and the settled file |
| homebox, vaultwarden, forgejo, uptime-kuma, homeassistant | `sqlite` | the file opens and passes `PRAGMA integrity_check`, the settled row, the settled file |
| every other one | `not_checked` | the settled file alone, where it names a data directory |

`not_checked` says nothing about a database. Of the templates in that row,
several keep a SQLite file the drill does not look at yet (ollama's web
interface, mailu, beszel, navidrome, jellyfin, audiobookshelf), portainer keeps
its state in BoltDB, and homepage and dozzle keep no database. `pl.py summary`
counts "database checked" and "file only" apart and names the second.

**The row is the application's.** A Homebox tag is made over its API, a
vaultwarden account is registered, a Forgejo organisation is made over its API,
an uptime-kuma tag over its Socket.IO API, a Home Assistant state is set over its
REST API. The drill then only reads the file. How soon a commit reaches the disk
is set per connection (`PRAGMA synchronous`), so a row the drill inserted itself
would measure the drill.

**The last row of a SQLite file is recorded and not judged**, like the last
file. With a write-ahead log and `synchronous=NORMAL` a commit is not flushed
when the application answers, and SQLite documents that the newest ones may be
gone after a power cut. vaultwarden 1.37.5 and uptime-kuma 2.5.13 set `NORMAL`
on their connections, Forgejo's driver does by default, and Home Assistant
commits a few seconds after the request. `markers.db_last` says what happened.
The last row of a server's database is a committed transaction, and it is judged.

**Which file is judged.** The settled file is written as the template's own
drill writes it, without `fsync`, and is judged 90 seconds later. By then the
kernel has written its page back (after 30 to 35 seconds) and the journal that
names it has committed, which on Ubuntu's cloud image takes up to another 30
(`commit=30`, recorded as `root_mount`). The drill used to wait 60 seconds, and
that was short: on such a guest the file came back empty while its flushed copy
was held. A record with a shorter `settle_seconds` that says the settled file
was lost is not believed, and the queue drills that release again. `files` says
what each file holds after the cut: `held`, `absent`, `empty`, `other` or
`unreadable`.
Beside the settled one the drill writes a second copy and does flush it
(`synced`), which is not judged: where it is held and the settled one is not,
the settled one was never written back; where both are gone, something took
them. The last file is recorded and not judged: an application that never calls
`fsync` may lose a file written a moment earlier, and that is how filesystems
work.

## The cut while writing

A `template` unit asks about rows committed before a quiet cut. A `writing` unit
cuts the power while rows are still arriving. The queue offers these after the
`template` units, for the templates whose server database a unit has read, on
PostgreSQL, MariaDB or MySQL. A `template` unit that has to wait for time or for
pulls does not hold them back.

The guest makes a table for numbered rows and lets the disk settle. Then one
writer inserts a row, waits for the database to answer the commit, tells the
host the number and inserts the next, through the `sql` function of the
template's own drill. After 20 seconds the host kills QEMU with the writer still
writing. After the cut every number up to the last one the host was told has to
be there.

- `writing.acked` is that last number, `writing.present` how many of the rows up
  to it are there, `writing.lost` the difference. Any lost row is lost data.
- A unit counts when at least 20 commits were acknowledged and the last came in
  no more than 5 seconds before the cut (`last_ack_to_cut_seconds`). Otherwise
  it is `not_measured`.
- It is one writer, one commit at a time, each through a new client. It says
  nothing about a database under load.
- MongoDB, MSSQL and SQLite files are not written into.

## Four controls, first

No template is drilled until all four have been flagged by the same version of
the drill. A change to the drill makes them due again.

| Control | What is planted | What the drill has to say |
|---|---|---|
| `control-norestart` | every service gets `restart: "no"` | the stack did not come up |
| `control-lost` | the settled marker file is removed from the disk before Docker starts for the second time | data lost, the file `absent` |
| `control-sqlite` | the application's settled row is deleted from its SQLite file, at the same moment | data lost in a database that passes its check |
| `control-fsync` | PostgreSQL is told `fsync = off` before the writer starts | acknowledged rows are missing |

A control that is not flagged, or that three tries could not measure, stops the
queue.

No control damages a SQLite file in a guest. That the check calls a damaged
file damaged is held by `tests/test-power-loss.sh`, on a file with pages
overwritten.

## What this is, and what it is not

**It is a guest that dies, not a disk that lies.** The disk is a qcow2 file with
`cache=writeback`. `SIGKILL` to QEMU loses everything the guest still held in
memory: its page cache, its unwritten journal, every process in mid-sentence.
What the guest had already handed to its disk survives, flushed or not, because
the host's kernel keeps it. A real power cut can also lose what a drive with a
volatile write cache had acknowledged, or reorder it. This drill cannot show
that, and a stack that passes here is not proved against it. The same holds for
the cut while writing: a row the database flushed is safe here, whatever a real
drive would have done with it.

Also:

- The cut comes when the stack is quiet, seconds after the last write. It is not
  a cut under load.
- One cut per release is one observation, not a rate.
- The guest is Ubuntu 24.04 with Docker 28.0.4, the Docker the templates' CI
  has (pins in `scripts/power-loss/guest.lock`). Automatic apt and snap updates
  are off in it.
- Images come through a pull-through cache of Docker Hub, and each one is read
  back under the digest its compose file pins before anything is measured.

## The wall

The guest runs a template's containers as root inside a virtual machine on
someone's own network. It reaches the internet and nothing else: no private
address, no address or connected network of the machine that runs it, no IPv6.
The rules stand in a network namespace outside the guest (`wall.sh`, the wall of
[agent-security-benchmark](https://github.com/heyvaldemar/agent-security-benchmark)'s
night runner), and what they close is read off the machine by that runner's own
`night.py`, pinned by sha256 in `guest.lock`. The wall is checked in every unit,
in both lives of the guest: the guest tries private addresses, the rules write
each try down, and nothing may reach the machine.

The first life is judged before the second one starts. A unit where that is not
shown, or that breaks off before it could be judged while a guest was running,
is not a measurement, and it stops the queue: no other guest starts, at this
start or any later one. `status.json` names the unit, and its logs are in
`logs/<unit>`. Once you know why and it is put right, rename
`records/<unit>.json` to `records/<unit>.looked-at` and the next start goes on.
The stop belongs to the version of the drill that made the record: one you
updated by hand begins with its controls, which try the wall again. The drill
does not bring its own checkout forward while the stop holds.

The image cache is inside that wall, not beside it. It is a registry that runs in
the guest's network namespace, listens on that namespace's loopback only, asks
one place, Docker Hub, and is held to the same rules as the guest: the guest
reaches no address of the machine through it, and a unit's proof of the wall is
taken with the cache on. A disk of saved images, loaded with `docker load`, would
open no socket at all, but a loaded image does not carry the digest a compose
file pins, so `up` would pull it again.

## Running it

On a Linux machine with KVM, as an ordinary user:

```bash
git clone https://github.com/heyvaldemar/fleet-ops ~/fleet-ops
```

```bash
~/fleet-ops/scripts/power-loss/install.sh
```

Before anything is downloaded `install.sh` says what a round costs: about 27 GB
of downloads and about 80 GB of free disk. `install.sh --plan` prints that and
what it would do, and stops. It never asks for root; if a program is missing it
prints the one package command to run by hand. It enables a user timer that looks
every ten minutes and drills one template after another while the machine is on
mains power and no other guest runs.

Where agent-security-benchmark's night runner is installed, that runner comes
first. The two share its lock and never run together; the drill holds it for one
unit at a time and starts none while the runner's queue has an unfinished line.
The runner asks at :05 and skips the hour if it finds the lock held, so the drill
keeps that minute free every hour, also after the runner had nothing to do: it
may learn of new work only when it asks.

A unit starts when the time it is expected to take, and three minutes to end it,
are left before :05. That is half as much again as the longest measured unit of
the same template, or, for a template with none yet, twice the longest of any:
never more than the limit in `queue.tsv`, and the limit itself while nothing has
been measured. A unit let in on less than its limit that is still running at :02
is stopped. It leaves no record and uses none of its three tries; `status.json`
and the journal say which it was, after how long and why, and its logs stay. It
starts again only when its whole limit fits, so the window does not stop it
twice in a row. One exception keeps its record: a unit that had not shown the
wall standing stops the queue, whatever ended it.

```bash
python3 -I ~/fleet-ops/scripts/power-loss/pl.py summary
```

Records stay in `~/.local/state/fleet-power-loss/records`, one file each. The
drill sends them nowhere.

Settings, in `~/.config/fleet-power-loss/conf`:

| Setting | Default | Meaning |
|---|---|---|
| `PL_WINDOW` | any hour | `HHMM-HHMM` in UTC |
| `GUEST_CPUS`, `GUEST_MEM_GIB`, `GUEST_DISK_GIB` | the machine less two cores and 4 GiB, at most 8 and 16; 60 | what a guest gets |
| `PL_PULL_BUDGET` | 60 | new Docker Hub images per six hours |
| `PL_CACHE` | 1 | 0 turns the image cache off |
| `PL_AUTO_UPDATE` | off | 1 lets the checkout bring itself forward (below) |
| `PL_RESTORE` | 1 | the units of [restore-time.md](restore-time.md) run once no unit of this drill is left; 0 turns them off |

## Bringing the checkout forward

Off unless the owner turns it on:

```bash
~/fleet-ops/scripts/power-loss/install.sh --auto-update
```

```bash
~/fleet-ops/scripts/power-loss/install.sh --no-auto-update
```

The first writes `PL_AUTO_UPDATE=1` to the settings file, the second takes that
line out. Every other line stays. On a checkout that does not have this yet, one
line brings it to `main` and turns it on. It takes the drill's lock, so it waits
until a running start has ended, which can be hours:

```bash
mkdir -p ~/.local/state/fleet-power-loss && flock ~/.local/state/fleet-power-loss/lock sh -c 'cd ~/fleet-ops && [ "$(git symbolic-ref --short HEAD)" = main ] && git pull --ff-only origin main && ./scripts/power-loss/install.sh --auto-update'
```

**When.** Between units only, under the drill's lock and the lock it shares with
the benchmark's runner, at most once an hour. It has 15 minutes and, like a unit,
starts only when it is over before that runner asks at :05. A start that moved
the checkout ends there, and the timer's next start runs the new code. A change
to the drill makes the four controls due again, as always.

**What the machine trusts.** Whatever reaches `main` of
`https://github.com/heyvaldemar/fleet-ops` with green checks runs on it as its
user, outside the guest, without anyone there having read it. GitHub's answer
about those checks is read over HTTPS without a credential. No signature is
checked. The checks are this repository's own, so they are no defence against
somebody who can write `main`: that defence is the repository's rules and the
maintainer's account.

**What counts as green.** The commit moved to is the newest one whose push
started a check. `verify.yml`, `codeql.yml` and `secret-scan.yml` have to have
succeeded on it, started by that push. Every other workflow started by a push
between the checkout and that commit has to have ended well the newest time it
ran. A commit pushed with a workflow's own token starts no check: the triage
ledger's, and a merge by Dependabot. It is passed over and comes in under the
next push that is green, whose `verify.yml` and `codeql.yml` read the whole tree.
A dispatched success counts for nothing, a dispatched failure does. Scheduled
runs are not asked.

**What it never does.** It does not move backwards, to another branch, over
changes of the checkout's own or to a commit whose checks it cannot read. It does
not clear a stop: while a unit that did not show the wall standing waits for you,
the checkout stays, since a new version of the drill would no longer count that
unit's record. A control that was not flagged does not hold it, because the new
version has to have all four flagged before it drills a template. It runs no git
hook and uses no credential. It installs no package, writes no unit file and asks
for no root: a commit that changes `install.sh`, the service or the timer waits
until the owner runs the one line above. Files that a new `guest.lock` pins are
downloaded and held to their sha256 before the checkout moves. A machine switched
off between the move and the files being put in place finishes that at its next
start, before any unit.

**What it said.** The last attempt is the `update` line of `status.json`, and in
the journal. A failed update leaves the drill running on the code it has.

| `update` | Meaning |
|---|---|
| `current SHA` | `main` is where the checkout is |
| `updated OLD NEW` | the checkout moved |
| `settled SHA` | the files of an earlier move are in place |
| `stays the checkout is not on main` | another branch, or no branch |
| `stays the checkout has changes of its own` | a tracked file was edited |
| `stays main is not a fast-forward of the checkout` | the checkout has a commit `main` does not |
| `stays git ... failed` | a fetch or a move did not work, for example a file of yours is in the way |
| `stays the checkout is more than 30 commits behind ...` | move it by hand |
| `stays the checks cannot be read`, `... too far behind for the checks ...` | GitHub did not answer, or the runs do not reach back that far |
| `stays no push newer than SHA has started a check` | what is newer came from a workflow and waits for the next push |
| `stays the drill has stopped until the owner has looked` | see [the wall](#the-wall): the record has to be looked at first |
| `stays WORKFLOW has not run on SHA`, `has not ended`, `is failure` | that commit is not green; a rerun or a fix clears it |
| `stays SHA changes FILE: the owner's hand is needed (install.sh)` | run the one line above |
| `stays a pinned file is not in place: ...` | a download failed or was not the pinned one |
| `stays the update took longer than it may`, `stays ...Error`, `stays update.py ended with N`, `stays main cannot be read` | tried again in an hour |

## Docker Hub

Anonymous pulls are limited per address (100 in six hours when this was written,
see [Docker's page](https://docs.docker.com/docker-hub/usage/pulls/)). The cache
keeps each image once, and the queue starts no template whose new images would
pass the budget: it takes the next that fits, or waits. A pull that is refused
anyway makes the unit `not_measured`, never a failed stack, and does not use up
one of its three tries.

## The record

```json
{"unit": "20300101120000", "kind": "template", "template": "example", "release": "v1.0.0",
 "result": "measured", "came_up": true, "data": "intact",
 "database": "sqlite", "integrity": "ok", "level": 2,
 "seconds_boot": 21.4, "seconds_to_healthy": 63.0, "seconds_to_http": 66.2,
 "failed": [], "markers": {"db_settled": true, "db_last": false, "file_settled": true, "file_last": false},
 "files": {"settled": "held", "synced": "held", "last": "absent"},
 "cache": true, "images_by_digest": 3,
 "last_write_to_cut_seconds": 0.0, "qemu_cache": "writeback",
 "wall": {"probes": 7, "stopped_first_boot": 7, "stopped_second_boot": 7, "reached_this_machine": 0}}
```

A `writing` record also holds `writing`, `writing_seconds` and
`last_ack_to_cut_seconds`.

A record made before the drill looked at the SQLite files has no `level`. Such
records stay as they are and are counted by what they hold; for the five
templates above the queue drills the same release once more.

`result: not_measured` carries a `reason` and says nothing about the template.
Logs of the last 200 units, the guest's console among them, are in
`~/.local/state/fleet-power-loss/logs`.
