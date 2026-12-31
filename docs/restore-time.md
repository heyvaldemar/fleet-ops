# How long a restore takes, by database size

The method. Nothing here has been measured yet.

**The question.** A database of N GiB is gone; the host, its images and the template's backup are there. How long until the
application answers correctly again? The restore time is for planning an outage, the backup time for the backup window, the
archive's size for storage. The templates' CI restores an almost empty database and does not say.

## Templates and sizes

One template per engine: the rows are the measurement's own, so a second one would mostly repeat the engine.

- **PostgreSQL: keycloak**, `keycloak-restore-database.sh`. Sets itself up; a public request shows whether a realm is there.
- **MariaDB: wordpress**, `wordpress-restore-database.sh`. A widely known application the drill already brings up.

**1, 3 and 10 GiB as the engine reports them in the guest**: `pg_database_size()`; for MariaDB `data_length + index_length`
after `ANALYZE TABLE` (InnoDB's estimate). The record holds the size reached.

Disk for 10 GiB, every copy at once: 10 data, 10 archive (as if it did not compress), 10 restored, and allowances of 10 for
system, Docker and images and 2 for logs and temporary files: **42 GiB**. A unit starts with 50 GiB free and stops below 5,
which leaves 45. Before the queue, one probe unit per engine runs at 10 GiB; its times are never reported. If either probe does
not finish inside the unit's limit or the disk, both engines use 6 GiB from the first round.

## One unit

One template, one size, one restore, in the drill's guest behind its wall. It runs only when no power-loss unit is left, never
beside one; `PL_RESTORE=0` turns it off. The queue is `scripts/power-loss/restore-queue.tsv`.

1. First boot: the stack comes up with the backup loop asleep. A first mark is made through the application (a realm; the site
   title at install). The rows are generated, counted and checksummed.
2. The backup loop is restarted with a short first sleep and takes one backup.
3. The database volume is removed, the stack starts on an empty one, and a second mark, later than the backup, is written into
   it. The proof below must **fail** here, or the unit is void. The guest shuts down cleanly.
4. The host flushes the guest's disk file and the image under it and drops both from its page cache (`posix_fadvise`).
5. Second boot: the stack comes up healthy and idles for 90 s, so that what its own start reads and writes is over before the
   clock runs. Then the script runs, answered as the template's CI does.

The backup is taken right after the rows were written, so it reads a warm cache; only the restore starts cold, in the guest and
in the host. The drive's own cache is not controlled.

## The data

SQL inside the guest, from a fixed seed (hashes of seed and row number), nothing downloaded. A table of ordinary rows, each half
hash output and half words from a fixed list, with a primary key and two secondary indexes, one in random order; a table of 100
KiB binary values holding a tenth of the size. Real data differs: many tables, foreign keys, skew, bloat, PostgreSQL large
objects. The archive-to-database ratio is recorded; under a quarter the data is too compressible and is not used.

## What is timed

| What | Clock | Starts | Stops |
|---|---|---|---|
| backup | guest log timestamps | the database backup's start line | its `OK` line |
| archive size | bytes of the file | | |
| restore script | guest monotonic | the script is started | it exits 0 |
| of that, the load | guest monotonic | its `Restoring` line | its `Restore completed` or `Restored` line |
| healthy | guest monotonic | the script is started | all services healthy after its restart, and for 30 s more |
| correct answer | guest monotonic | the script is started | first HTTPS answer that holds the first mark |

Healthy is stamped where the 30 s began, and is no finer than the healthcheck interval.

## Proof that it restored

Times count only if all hold: the row count and an order-independent checksum of the rows equal those taken before the backup;
the indexes exist; the second mark is gone; the HTTPS answer holds the first mark. The checksum is taken after the clocks have
stopped.

## Controls, noise, outcomes

For each engine, at 1 GiB:

- **negative control**, run first: the archive is cut short. The script must refuse it; nothing may count as a success.
- **must show a difference:** half the CPU limits for the database and backups containers. The load must be slower than every
  normal 1 GiB repeat, by more than 20% of their median, or no time of that engine is used.

Three repeats at most, in rounds (both engines at 1, 3, 10 GiB, then again), so drift spreads over the sizes. Each cell is
reported as median, lowest and highest. Fixed in advance: a range over 20% of the median is `unsteady` and gets no single
figure; two cells differ only if their ranges do not overlap and their medians are more than 20% of the larger apart.

Only `restored` has times. `restore_failed`: the script exited non-zero or the proof did not hold. `not_measured`, with its
reason: time limit, low disk, a guest that did not start, a failed backup or data set, an unmet precondition. Neither is ever a
zero. A failed repeat is not replaced; a probe or control that measured nothing is tried three times in all. A negative control
that the script accepts stops the queue.

A record holds the outcome and its reason, the size reached, the archive's bytes, the times, rows and checksums before and
after, the template's release and commit, the restore script's sha256, the guest's CPU and memory, and the drill's version.
Records of another version of the drill are not counted, so any change to the drill's files starts this queue again.

## Cost (an estimate, not a measurement)

2 probes, 4 control units and 18 units, each within the drill's limit of 50 minutes and clear of the benchmark's ask at :05.
**About 8 to 14 hours of guest time** on a laptop; more by the clock, since units wait for a free window.

## What this does not say

- One laptop, one virtual machine, one disk: no figure for a server or a cloud volume.
- The templates' default CPU and memory limits apply (the backups container has half a CPU).
- No download, no copy from off-site, no new host to set up: images and archive are already there.
- Only the database: not uploaded files, restore over a full database, or point-in-time recovery.
- Keycloak's script first dumps the current database into the backups container's `/tmp`, which is memory. Here that database
  is nearly empty, so this step costs nothing.
- Synthetic data, the same version, nothing above the largest size measured, and no time to notice and decide.
