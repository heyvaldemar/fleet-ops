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
   database row and a file in the data directory. After 60 seconds, a second row
   and a second file, and the power is cut at once.
3. `SIGKILL` to the QEMU process. No `sync`, no container stopped, no shutdown.
4. The same guest starts from the same disk and nobody touches it. The drill
   watches what Docker brings back, for up to 15 minutes, and reads the markers.
5. One line of JSON: template, release, whether it came up, seconds from power
   on to healthy and to the first answer over HTTPS, whether the data is intact,
   and what did not come back.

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

Data is judged by the two database rows (the last one is a committed
transaction, seconds old at the cut) and the settled file. The last file is
recorded and not judged: an application that never calls `fsync` may lose a file
written a moment earlier, and that is how filesystems work.

## Two controls, first

No template is drilled until both have been flagged by the same version of the
drill. A change to the drill makes them due again.

| Control | What is planted | What the drill has to say |
|---|---|---|
| `control-norestart` | every service gets `restart: "no"` | the stack did not come up |
| `control-lost` | the settled marker file is removed from the disk before Docker starts for the second time | data lost |

A control that is not flagged, or that three tries could not measure, stops the
queue.

## What this is, and what it is not

**It is a guest that dies, not a disk that lies.** The disk is a qcow2 file with
`cache=writeback`. `SIGKILL` to QEMU loses everything the guest still held in
memory: its page cache, its unwritten journal, every process in mid-sentence.
What the guest had already handed to its disk survives, flushed or not, because
the host's kernel keeps it. A real power cut can also lose what a drive with a
volatile write cache had acknowledged, or reorder it. This drill cannot show
that, and a stack that passes here is not proved against it.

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
The stop belongs to the version of the drill that made the record: an updated
one begins with its two controls, which try the wall again.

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
 "seconds_boot": 21.4, "seconds_to_healthy": 63.0, "seconds_to_http": 66.2,
 "failed": [], "markers": {"db_settled": true, "db_last": true, "file_settled": true, "file_last": false},
 "cache": true, "images_by_digest": 3,
 "last_write_to_cut_seconds": 0.0, "qemu_cache": "writeback",
 "wall": {"probes": 7, "stopped_first_boot": 7, "stopped_second_boot": 7, "reached_this_machine": 0}}
```

`result: not_measured` carries a `reason` and says nothing about the template.
Logs of the last 200 units, the guest's console among them, are in
`~/.local/state/fleet-power-loss/logs`.
