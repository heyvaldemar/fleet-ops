# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html):
a major version changes what the fleet does on its own, a minor one adds a
check or a job, a patch fixes one.

## [Unreleased]

### Added
- **A measurement of restore time by database size**
  ([docs/restore-time.md](docs/restore-time.md)). In the power-loss drill's
  guest, after its units (`PL_RESTORE=0` turns it off): keycloak and wordpress at
  three sizes, the template's own backup and restore script timed, with controls
  and a proof that the restore restored. Nothing has been measured yet.
- **The power-loss drill can bring its own checkout forward.** Off until the
  owner runs `install.sh --auto-update`. Between units, at most once an hour, it
  fast-forwards to the newest commit of the public `main` whose checks are
  green, after the files its `guest.lock` pins are here by sha256. A change to a
  unit file or to `install.sh` still waits for the owner.
- **A power-loss drill for the templates** (`scripts/power-loss/`,
  [docs/power-loss.md](docs/power-loss.md)). A template is brought up in a new
  QEMU guest with the steps of its own workflow, markers are written, QEMU is
  killed, and the same disk is started again untouched: which services come
  back by themselves, after how long, and is the data there. Two controls, a
  stack that may not restart and a marker removed from the disk, have to be
  flagged before any template is believed. The guest reaches the internet and
  nothing private. A release with no restore drill of its own is recorded as not
  measured. Where the agent-security-benchmark night runner is installed, its
  queue comes first: a unit starts on what units before it took, and is stopped
  without a record if it would still be running when the runner asks.
- **The power-loss drill reads the application's SQLite file.** For homebox,
  vaultwarden, forgejo, uptime-kuma and homeassistant, whose restore drill names
  no database engine, the application is asked for a row over its own API, and
  after the cut the file has to open, pass `PRAGMA integrity_check` and hold it.
  A third control deletes that row and has to be flagged. A record says which
  marker file is absent, empty or different, and `summary` counts "database
  checked" apart from "file only".
- **The power-loss drill cuts the power while rows are being written.** For a
  template on PostgreSQL, MariaDB or MySQL a writer commits numbered rows and
  tells the host each number the database acknowledged; after the cut every one
  has to be there. A fourth control turns `fsync` off and has to be flagged.
- **A security advisory check a repository can opt into.**
  `templates/check-advisories.py` reads the advisories each pinned project
  publishes at its own repository and fails when one names the pinned version at
  critical or high. It also fails when it could not ask, after three tries: an
  empty answer from a project that has published advisories, a version it cannot
  read from the pinned file and a serious advisory whose range it cannot read are
  all "not checked", never "clean". A reading recorded in `advisories.json` holds
  only for the revision of the advisory it was made against and the version it
  was read for. Every run names, in a line of its own, what only one inference
  cleared: a range with no upper bound, read as ending at the highest fix.
  Conformance holds a copy to the template byte for byte; no repository has to
  carry one.

### Changed
- **The catalog and the profile line open on the main lines.** They were printed
  in the order the matching rules need, so a reader met 51 application templates
  and 17 game servers before the Kubernetes platforms. The reading order is now
  a list of its own, and a group it forgets stops the run. The profile line also
  says that a few game servers are tested against stand-ins in CI, which "boots
  in CI daily" did not.

### Fixed
- **A refresh is no longer reverted for a port GitHub's runner holds.** A pushed
  refresh was judged by its run's conclusion, so a `docker compose up` that found
  host port 443 taken, before a container of ours had started, reverted it
  (actions/runner-images#15496). The run is now asked again, up to attempt 4, and
  the refresh stays and is judged at the following run; on attempt 4 it is
  reverted with the cause named. Every failed job that speaks for the change has
  to show that line, and any other failure reverts as before. Nothing is waited
  on inside a run.
- **Three false alarms left the fleet's daily report.** A run stopped by that same
  port is rerun up to attempt 4 with the cause named, where any other failure
  keeps its single retry. A finished branch whose version main covers with a
  floating tag (3.8 against 3.8.0) is counted in one line instead of asking for a
  person, and is not deleted. A queued run is not reported once a newer scheduled
  run of the same workflow has finished green.
- **Fleet triage reaches the end of its report again.** From 2026-12-02 on, every
  run stopped at the first prepared branch of a template that writes its version
  into the image tag: a lookup that found nothing ended the script a few lines
  before the report was handed over. Bumps were still pushed and judged, but
  nothing that needed a person reached one. The lookup may now come back empty,
  and a run that dies anyway files what it had found, with a line that it stopped.
- **An upstream review is asked for once.** A bump held for a person was reviewed
  again by every run; the last two runs before this change shared 20 of the later
  one's 21 reviews. A review is now kept between runs under a hash of everything
  the model was shown (notes, compose file, image configurations, prompt, model),
  so it is asked for again exactly when some of that changes. The report says how
  many were asked, what they cost in tokens and how many were kept.
- **Four conformance rules could be satisfied without the thing they ask for.**
  One digest answered for every image in the file; now each image a compose file
  pulls needs its own, read through its anchor and never from a comment. An
  upgrade drill was two words anywhere in the workflow; now it is a step that is
  switched on, takes the previous release out of git and starts it. A dump piped
  into a compressor with no `set -o pipefail` before it passed, although that was
  the first defect the check was written for; now it is a finding. And a backup
  service or a start step under another name was passed over in silence; the
  report now lists it under "Rules that did not apply". Each has a planted fault
  the old check missed. On the 74 public repositories with a compose file, read
  on 23 December 2026, the new rules find nothing broken and name 15 whose
  layout a rule does not reach.
- **A comment on somebody else's pull request reads as one.** The upstream list
  showed such a comment with the pull request's own date and state, so "merged"
  stood next to work the project's author did. It is dated by the comment now and
  says "on a pull request that is merged", as reviews already did.
- **Audiobookshelf's release notes are read from its new home.** The project
  moved from `advplyr/audiobookshelf` to `audiobookshelf/audiobookshelf` on
  GitHub on 23 December, and the source check went red on the redirect, as it is
  meant to: a redirect is followed only after somebody has looked at it. The
  image keeps its old name, which the project's own README still gives.
- **A README that names only the minor line moves with the line.** Triage moved
  an Expected `"version"` only where it equalled the full version, and
  Rocket.Chat answers with the minor line alone: 9.1.2 shipped, the README said
  "9.0", and conformance was red from 20 to 23 December.
- **The daily conformance run proves the rules for evidence repositories too.**
  `tests/test-conformance-evidence.sh` ran in `verify.yml` on every change, but
  not in the daily run beside the other rule suites.
- **The catalog reads a link to a whole review.** A review whose text is in its
  body has no line comment to link to, only `#pullrequestreview-<id>`, and
  `upstream_one()` called such an item unreadable. It is now dated by the review
  and carries the state of the pull request, like a `#discussion_r` link.
  `tests/test-catalog.sh` holds it.
- **The scout and the upstream review ask each model not to think in the words
  that model accepts, and ask once.** `answer()` sent `thinking: {"type":
  "disabled"}` to every model and, on any error whose text contained the word
  "thinking", sent the request again without it. On `claude-sonnet-5-5`
  `disabled` is an HTTP 400 (the off switch there is `{"type": "between_tools"}`,
  at effort `high` or below), so overriding `SCOUT_MODEL` or `REVIEW_MODEL` to
  it wasted the first request and ran the second with thinking on, sharing
  `max_tokens` with it: the lab sweep's 4000-token budget that came back as
  4000 tokens of reasoning and no answer. The request is now shaped from the
  model's name before it is sent, from the per-model table in the thinking
  documentation: `between_tools` for Sonnet 5.5, `disabled` for the models whose
  row says so, and for a model whose thinking cannot be turned off (Opus 5.5,
  the Fable and Mythos models) no `thinking` at all and `effort: low`, which
  is that documentation's way to get less of it. A model the table does not name
  gets neither. A `thinking` or `output_config` the caller passes is never
  changed. The retry is now one case: an HTTP 400 whose message names a
  `thinking.type.<value>` the model does not support, for a field `answer()`
  added itself, once, without the field. Every other error, including the ones
  that merely mention thinking, reaches the caller as it is. The default
  models, `claude-sonnet-5` for both, are unchanged and still get `disabled`.
  `tests/test-answer-thinking.sh` holds the table a second time and a client
  that answers the way the API does: one request per model, none a 400.
- **one-gpu-agent-evals is a measured repository, named as one.** Its files
  are the measured shape (`loadgen/`, `deploy/`) and its workflow is
  `e2e.yml`, but no name rule could say so, so the heartbeat's conformance run
  failed every day on "its files are a measured Kubernetes repository, but its
  name puts it outside those rules". It is listed in `scripts/fleet_kind.py`
  like `kubernetes-llm-inference-gateway`, and in the kind test.
- **A red lint job is no longer a verdict on a pin refresh.** A refresh writes a
  digest and a changelog line and cannot change what a linter reads. On
  2026-12-04, 05 and 06 ShellCheck `:stable` gained SC2337, the lint job went red
  on every push of game-server-wireguard-relay, and the refresh pass reverted its
  `itzg/minecraft-server` refresh each night. A run whose only red jobs are
  `Lint ...` now leaves the refresh in place, reports the lint as its own
  finding, and does not cut a release for it.
- **The triage no longer erases a commit a person added to a `bump/*` branch.**
  Every run did `checkout -B` and `push -f`, so on 22 November 2026 at 14:59Z
  the docs commit with the `watch_mode` migration note vanished from diun's
  pull request #9, one click from merging without it. A branch carrying a
  commit the bump did not make (its subject does not start with
  `chore(deps): move `) is now left exactly as it is, the report says the bump
  is out of date, and an open pull request on it gets one comment saying so.
  A branch that is only the bump is rewritten with `--force-with-lease` against
  the sha the triage saw, so a commit that lands in between is not lost
  either. `tests/test-triage.sh` has the case.

### Security
- **A release is verified for its exact signer, and a changed archive must be
  refused for being changed.** Three findings of the security review of
  b14587e, in `templates/release-assets.yml`, which 120 public repositories
  carry:
  - The signature was checked against the prefix
    `^https://github.com/<owner>/<repo>/`, which any workflow of the
    repository matches, on any branch. The job and the README now name
    `release-assets.yml` on the ref the run ran on, `@refs/tags/<tag>` for a
    release.
  - The changed-archive check counted any non-zero exit as a refusal. With
    Sigstore out of reach for the changed copy, the real cosign v3.1.3 exited
    1 on a TUF error and the old step went green (outline-keycloak v2.2.27,
    locally). Each tool must now refuse in its own words: "invalid signature
    when validating ASN.1 encoded signature" for cosign, and "artifact hash
    does not match provenance subject" for slsa-verifier. Anything else,
    including a missing tool, fails the job.
  - A run started by hand from a feature branch signed and attached
    provenance naming that branch. It now refuses to start anywhere but main,
    and its verify step checks `--source-branch main`.
  - Found by the cloud evidence pack, whose checks pin the tag's identity: a
    run by hand on a release that already had its files replaced them
    (`--clobber`), so the signature named main instead of the tag. A run by
    hand now refuses a release that already carries its signature, or one
    it cannot read; to replace the files on purpose, delete them first.

  `tests/test-release-assets.sh` (43) runs those steps the way GitHub runs
  them, against stand-ins answering in the tools' words, on the template and
  on the copy from before (`tests/fixtures/release-assets/`). Each finding is
  green on the old copy and red on the new one. With `LIVE=1` it also runs
  the real tools on a real release. The README advice for releases signed by
  hand on `main` (`@refs/heads/main`, `--source-branch main`) was checked on
  outline-keycloak v2.1.0. `scripts/readme-exact-identity.py` moves the 69
  README sections the rollout wrote to the exact identity; a section in any
  other form is reported, not rewritten. README-public.md is moved by hand.
- **The security-contact rollout calls a policy current only by the line it
  writes.** Any link to the advisory form used to count, so a policy keeping
  an old contact line beside the new one, or naming the form in its own words
  with an old address in it, was reported current and never read again. Both
  are now left alone and reported, and the run ends red.
  `tests/test-security-contact.sh` (8) runs the script dry against local
  repositories in place of GitHub, and the old copy to show the finding.
- **A commit a script makes says +0000.** git writes the machine's UTC offset
  into the author and committer dates, so a rollout run from a laptop put
  the laptop's time zone into every commit it pushed. `scripts/git-auth.sh`,
  which every script that pushes sources, now sets `TZ=UTC`.
  `tests/test-git-auth.sh` (3) commits from a UTC+9 zone with it (+0000)
  and without it (+0900).

### Added
- **The heartbeat reads what scheduled runs ended in, in every repository,
  private ones included.** `--fleet` and `--private` already asked whether a
  schedule fired; the public sweep also looked at the newest run of any event
  in repositories triage does not walk, and the private half at no outcome at
  all, so a daily job in the live website's repository could fail every
  morning with the heartbeat green. `scheduled_outcomes()` now judges the
  latest scheduled runs (the twenty `last_fired()` had already fetched, so no
  extra request per workflow): a failure with no green inside the workflow's
  own interval, and a scheduled run still unfinished after twelve hours,
  confirmed against the merged run list or the run itself before it is
  reported. A red run inside triage's list stays triage's. Each sweep prints
  "N of M live schedules read". A gap somebody owns is named in
  `scripts/known-gaps.txt` as `repository:workflow.yml` and reported as standing.
- **An operator-absence report.** `scripts/absence-report.py` is the method
  behind the November 2026 fact file, written so a planned absence is
  measured the same way and its numbers sit next to November's: `collect`
  reads a UTC window of the public repositories (a PUBLIC repository query,
  forks and archives left out; no login that is not the owner's or a bot's
  is kept), `report` prints runs by event, scheduled runs against their cron
  time, cron times with no run, red streaks and what closed each, releases,
  Kubernetes freshness, who acted, people outside waiting, Actions minutes and
  the fleet's own jobs, and `compare` puts two windows side by side per 24
  hours. `tests/test-absence-report.sh` (86) plants each rule, runs the
  collector against a stand-in for `gh` that also answers for a private
  repository, and runs November's recorded sweep
  (`tests/fixtures/absence-2026-11`) through the same code. The rules and
  the November reference are in `docs/drills/operator-absence.md`.
- **Conformance: a product is not a template.** oxy-llm-gateway was the only
  red repository in every sweep from 15 November on, for four rules only a
  template can meet: a Deployment Verification workflow, an `.env.example` to
  copy, an `update.sh` that moves a deployed host between release tags, and an
  `x-images` block. Its verdict is its own CI. A name in `fleet_kind.GATEWAYS`
  now skips those four and nothing else: what it runs is still held to every
  rule (no secret on a command line, restart policies, health checks), and the
  catalog asks the same list. Checked on oxy-llm-gateway's main: clean. Five
  new cases in `tests/test-conformance.sh` (117), the clean one failing on the
  old rules.
- **One freshness check for every Kubernetes repository, with a three-day
  grace for new releases.** The seven repositories that pin charts, images,
  tools and providers outside Dependabot each carried their own
  `scripts/check-freshness.py`: five versions, and a fix made in one (release
  candidates, a throttling registry) reached none of the others.
  `templates/check-freshness.py` is the one copy now, the union of all five,
  and what differs between repositories is in each one's `freshness.json`; a
  misspelt key, a listed check whose lock file is missing, or a pin file whose
  check is not listed fails the run. A release younger than three days is a
  `::warning::` naming the moment it becomes a failure; older, or with a date
  that cannot be read, it fails, and a moved tag fails at once. Before, every
  upstream release turned these repositories red for three days that the
  release-age rule forbade acting on: helm v4.3.2, published 2026-11-13 at
  04:53Z, failed kubernetes-supply-chain-admission at once (run
  43680156929). On one snapshot of upstream, each old copy and the canon
  checked the same pins (12 to 61 per repository) and found the same lags,
  except 11 findings inside the grace (helm v4.3.2 in five of them). The
  canon also reads a values file's `repo:` as the image's repository, as
  Coder's chart names it: the Coder server's pin in
  kubernetes-coder-agent-workspaces `helm/values.yaml` was read by no copy,
  and was checked only because a recording of a past run quoted it.
  With more than one Terraform lock file a provider's line names its file,
  and the selftest shows its throttling simulation's output indented, so its
  deliberate `::error::` lines never mark a passing run.
  `tests/test-check-freshness.sh` (63): 44 cases with no network, the copy
  from before the canon fails the five young-release cases, nine mutations
  of the canon are each caught, and the selftest prints no workflow command. Conformance holds every copy to
  the template byte for byte and reads `freshness.json` with the template's
  own validator, three new cases in each of the Kubernetes and sandbox
  suites; pyflakes now reads `templates/` too.

### Fixed
- **The freshness canon judges a Terraform provider against its newest stable
  release.** `against_registry()` took the registry's `version`, the last one
  published, pre-releases included: coder/coder 2.20.1-pre0 (17 November 2026)
  made kubernetes-coder-agent-workspaces' pin on 2.20.0 a finding. It now takes
  `newest()` of the versions the registry lists, as every other source in the
  canon does, and a registry with no stable release is reported. Three
  selftest cases, which fail on the old function. Every copy of the canon
  (eight repositories) moves with it, because conformance compares them byte
  for byte.
- **Catalog: the webhook streak counts only runs a delivery started, each once.**
  A run kept in `webhook_scheduled_in_a_row` now has to say `webhook: true`,
  and the ids have to be as many as the streak: a scheduled run with no
  delivery, a run that does not say what started it, or one run listed twice
  no longer reaches fleet.json, where "daily" about the delivery rests on it.
  The live record was right (two runs, both started by a delivery); the
  filter let a wrong one through. Three new cases in `tests/test-catalog.sh`
  (201), each failing on the old filter. And the conformance webhook rule
  takes a `--config -` only from what runs, not from a comment after `#`; one
  new case (112). Both found by freshness-canon's review on 2026-11-16.
- **Conformance: the first sweep of the 16.11 rules had two false findings.**
  The webhook rule read `$WEBHOOK_HOST` as the hook's URL:
  cypress-cloud-triage-agent's live check curls `https://$WEBHOOK_HOST/healthz`,
  and a name for where the hook lives (`_HOST`, `_HOSTNAME`, `_PORT`, `_PATH`)
  is not the credential. The secret-probe rule asked for the probe in a
  workflow itself, and terraria's workflow runs `tests/e2e-game.sh`, which
  runs the probe: a test script a workflow runs now counts, one step away, and
  a comment there still does not. Both fixes were run over the two repositories
  before going live: no finding. Five new cases in `tests/test-conformance.sh`
  (111); the two that pass now fail on the old rules.
- **Triage does not release a refresh somebody else already released.** A
  pushed refresh waits in the pending ledger for the next run, and in between
  another session may cut a release that carries it. On 2026-11-14 tf2's
  refresh cdb96b9 went out in the game line's v2.2.0; the row stayed, and that
  evening triage judged the refresh green and released whatever was under
  [Unreleased], one CI line, as v2.2.3. Before cutting, `released_in` now asks
  whether the highest semver tag already contains the pushed commit, and if it
  does the report names that tag and no release is cut. A lookup that fails
  says nothing and the release is cut as before. Six cases in
  `tests/test-triage.sh` (298); on the old code three of them fail.
- **No personal address in any security policy.** Every SECURITY.md in the
  fleet gave a personal address as the email channel, from the 2026-09-25
  rollout on; on 2026-11-14 the maintainer decided a personal address appears
  nowhere public. `scripts/rollout-security-contact.sh` now rewrites the one
  contact line, recognised by its shape (the three spellings the fleet
  carried), to link GitHub's private advisory form for that repository and to
  give the public address the site gives, from `SECURITY_CONTACT_EMAIL`, never
  printed. A rewrite is pushed only when exactly one line changed and the
  line count held; commits carry `[skip ci]`; private vulnerability reporting
  is switched on in every repository the link lands in.
  `scripts/rollout-security-policy.sh`, which writes the policy for a
  repository that has none, writes the same line. Neither script contains a
  personal address. This repository's own SECURITY.md described a Keycloak
  template, copied from one; it now describes fleet-ops.
- **Triage and lifecycle name a private repository only in the house copy.**
  Both run in the public copy, whose run log, report and issue anyone can
  read, and both listed `/user/repos`, which answers with the private
  repositories too, then kept whatever `fleet_kind` accepted by name. No
  private repository passed that filter yet, and 703 public logs read on
  2026-10-27 named none; the first one named like a template would have been
  published by both. They now keep a repository only when its answer says
  `"private": false` (an answer without the field counts as private), and the
  house copy (`FLEET_ROLE=house`) keeps the rest, the line
  `fleet-heartbeat.py` drew on 2026-10-27. `tests/test-triage-privacy.sh`
  serves both listings a public template, a private one, one with no
  visibility and an archived one through a fake `gh`, with invented names; on
  the old code four of its five checks fail.
- **SQL Server's notes are read from Microsoft, and its registry without a
  token.** `mcr.microsoft.com/mssql/server` sat in NO_NOTES, so on 2026-11-14
  the review of 2022-CU27 -> CU28 came back NEEDS ATTENTION with "no release
  notes could be read and the registry could not be queried either". Both
  were there: Microsoft keeps a build list per release line and a KB article
  per update, and its registry answers anonymously, while `_token()` raised
  for a host with no token endpoint before asking it anything. The image now
  sits in WEB_NOTES, read by `mssql_notes()`: the 2022 build list, then the
  article of every update after the pin up to the target, newest first, each
  named with its KB, build, date and address, with the fixes that apply on
  Linux listed and the Windows-only ones counted. That move also carried two
  security updates on CU27 (KB5126934, KB5129300) that the template's
  freshness check never saw; they are read now as part of the range.
  "absent:" is said only when Microsoft's own list answered and does not
  carry the version; a list that does not answer, or answers with no update
  in it, is no verdict and says so. A link read off Microsoft's page is
  somebody else's text, so a fetch goes only over https to the host the list
  lives on, checked before the request and again on every redirect: a row
  linking a file or another host is named and left unread. Microsoft's
  registry is asked with no token, and a token endpoint answering
  `access_token` alone is no longer read twice. `tests/test-review-mssql.sh`
  (47) shows the reader those answers offline and proves the 2022 list live
  against the image's own `com.microsoft.version` label for CU27 and CU27
  GDR1; against the old reviewer it fails at once, and with the host check
  taken out six of its cases fail.
- **Conformance reads README shell blocks, and any value expanded into
  `-e NAME=`.** The rule against secrets on a command line matched
  `docker -e NAME=value` only for names with PASS, PWD, SECRET, TOKEN, KEY or
  CRED in them, and read no Markdown. Two passwords got past it: the
  jediacademy README gave its rcon password to docker as `-e PW=` filled from
  a `grep` of `.env` (fixed in its v1.3.0; zomboid's README carried the same
  command), and rathena's password test logged in with `-e P=` filled from
  its second argument. It now flags `-e`/`--env NAME=` with a value from a
  variable, a positional argument or a command, whatever the name, and reads
  the bash, sh, shell, zsh and console fences of every README.md and of
  docs/. A declared exemption also covers a command continued with `\` when
  it sits above the command's first line, where a comment can go. The fleet
  was swept with it before it went live: 37 lines in 18 repositories. Four
  put a real secret on a command line: the zomboid and glpi READMEs,
  modernuo's `tools/set-password.sh` with the password it had just
  generated, and rathena's test. The rest carried ports, file names, hosts
  and database names, and now pass them the same way, by name; the sandbox
  probe's per-run canary is declared. Reading for it turned up nextcloud's
  restore handing the database password to `psql -v`, which no pattern here
  names; fixed in both nextcloud templates. Seven new cases in
  `tests/test-conformance.sh` (86), the README ones checked against a yaml
  fence and prose that carry the same command and must stay quiet.
- **An index pushed again over the same image is not an update.** A
  multi-platform tag names an index, and an index can be pushed again over
  the very same images: a platform added, an attestation rewritten. On
  2026-11-08 `postgres:15` moved from index `1149d804` to `1aac5b49` while
  its linux/amd64 image stayed `61a5b377afa2`, and zabbix v1.10.17 was
  released for a rewritten manifest list and no new code (Bitbucket 10.5.2
  and GLPI 11.0.12 moved in the same run with new amd64 builds, which is an
  update). Every digest refresh triage makes (compose pins, `FROM` lines,
  a terraform template's CI images) now compares the linux/amd64 build inside
  the old and the new index (`imagetools inspect --raw`, a single-platform
  image being its own build). The same build is reported as "index re-pushed
  over the same linux/amd64 build — not an update" and nothing is written,
  pushed or released; a red that is only that is not sent to a person. A
  digest names fixed content, so what it carries is read once a run. The
  templates run, and CI proves, linux/amd64; an index whose arm64 image alone
  changed is not moved. v1.10.17 stands: tags are immutable.
- **A template's own pin check reads a re-pushed index the same way.** The
  triage stopped calling an index pushed again over the same linux/amd64
  build an update, but the check every template runs daily still compared
  the pin with the digest of the tag's index and failed on any difference,
  so it went red for an image nobody rebuilt and the triage, rightly, moved
  nothing to turn it green. On 2026-11-09 that was fifteen templates:
  alpine:3.22, whose new index rebuilt only linux/riscv64, in eleven of
  them, and nextcloud 35.0.2, joomla 6.2.0 and wordpress 7.1.4.
  `scripts/rollout-freshness-same-build.py` puts the same comparison into
  every `digest drift` check in the fleet: the same build passes with a
  notice naming both digests, a new build fails with the error text it
  always had, and a build that cannot be read still fails.
  `tests/test-freshness-same-build.sh` runs the standard step on four
  indexes recorded from the registry, each checked against its own digest:
  both directions, nothing moved (no index read at all), an unreadable
  index, an index with no plain linux/amd64 build, every shape of the check
  the fleet carries, and the ones the rollout must refuse. Conformance now
  asks it of every repository, so a check copied from an older template is
  a finding.
- **An image is judged on every platform it ships.** The same-build rule
  read linux/amd64 alone, and the image repositories publish linux/amd64 and
  linux/arm64. A base rebuilt for arm64 only, a debian:trixie-slim say, was
  called the same build and left pinned. The arm64 image would then have
  gone on being built on the old packages, while the image's own pin check,
  which reads both platforms, stayed red with nothing to turn it green. An
  image repository's bases are now read on both. The exception is a stage
  built `--platform=$BUILDPLATFORM` (golang, maven), which runs on the
  runner and is read on linux/amd64. arm64/v8 counts as arm64, and each
  digest is still read once a run. A compose template's own Dockerfile stays
  on linux/amd64, the platform its CI proves. 21 new cases in
  `tests/test-triage.sh` (276), among them an arm64-only rebuild under a
  final stage (moved) and under a build-platform stage (not moved).

### Added
- **What the GitKraken CLI keeps of a Claude Code session, measured.**
  GitKraken Desktop and GitLens get live agent status from a Claude Code
  plugin that pipes every hook event, prompt, command, its output and the
  agent's last reply included, to `gk ai hook run`. The manual gk hook store
  workflow hands gk synthetic events on Linux and macOS arm64 runners (gk's
  own folders on each; connections counted on Linux) and records what it
  writes after each event, the file modes under two umasks, when ended
  sessions are purged, what `remove-session` takes away, whether deleted text
  stays in its SQLite file until VACUUM and whether SQLite's secure_delete
  would wipe it (tried on a copy), and every connect() the hook makes
  with telemetry on and off. Each check is first shown what it looks for. The
  result is kept in `docs/gk-hook-store.json`. gk runs only from a core zip
  pinned in `scripts/gk-core-pins.json` (https URL, no redirect, sha256; on
  macOS also Axosoft's Developer ID); with no pin the run stops, and
  `record: true` only fetches a new version and prints its pin.
- **Conformance: a Redis health check reads the reply, and a health check's
  `test:` is a command line.** `redis-cli` exits 0 on an error reply: against
  `requirepass` a bare `redis-cli ping` prints NOAUTH, with a wrong
  `REDISCLI_AUTH` it prints WRONGPASS, and both exit 0 (measured on redis
  7.4.11, 2026-11-14), so three templates' checks were green with any
  password. A service with `requirepass` whose check runs `redis-cli ping`
  now has to test for PONG on the line that pings; a PONG in a trailing
  comment or elsewhere in the service reads nothing. And a secret compose interpolates into a
  health check's `test:` is read like one in `command:`: affine gave its
  Redis password to `redis-cli -a` there, in a process's arguments every ten
  seconds. `redis-cli -a "$X"` is a finding of its own. Found by a host
  sweep; all four fixed and released before the rule went live (nextcloud
  v2.1.24, nextcloud-onlyoffice v2.2.21, affine v1.9.20, authelia v1.8.20,
  each proven red on its old check with a wrong password). A secret's name
  now carries KEY as a word, not as its first letters: KEYCLOAK_DB_NAME, a
  database name keycloak hands to pg_isready, was read as a secret. Run over
  the 73 compose files of the fleet before going live: no finding. Five new
  cases (99).
- **Conformance: a game template proves its image does not publish a secret.**
  The command-line rule reads the files a repository ships, and the leaks found
  on 2026-11-14 were not in any of them: six of fourteen pinned game images
  put a token or password back on show (CS2's entry script runs the server
  with `+sv_setsteamaccount`, `+rcon_password` and `+sv_password`, Project
  Zomboid's launcher prints every argument into `docker compose logs`, VEIN's
  start line printed its Steam token, LinuxGSM's `details` prints passwords
  on every start). A game template whose compose file hands a secret-named
  variable to its image now carries `tests/secret-probe.sh` and a workflow
  that runs it; the probe plants a value for each such variable and looks for
  it in `docker compose logs`, in every process's `/proc/<pid>/cmdline` in
  every container and in the host's `ps`. A comment naming the probe runs
  nothing and does not count. A template may declare
  `# conformance: allow-no-secret-probe - <why>` in its compose file.
- **Conformance: a webhook URL is not curl's argument.** The URL is the
  credential: whoever reads it posts as the bot. Two host scripts that queue
  game bans and guard a world handed one to `curl` on 2026-11-14;
  `curl --config -` with `url = "..."` on stdin is the fix and is not a
  finding. Seven new cases in `tests/test-conformance.sh` (106).
- **A template's own Dockerfile bases move like an image repository's.**
  rathena-docker builds its server on alpine and its password page on
  python, and neither base was pinned or read: `FROM alpine:${ALPINE}` with
  `ALPINE=3.24` took whatever 3.24 named on the day of the build, and
  alpine 3.24.4 (2026-11-05) was not a lag any check could see. A pinned
  `FROM tag@sha256` in any Dockerfile of a compose template is now refreshed
  in the refresh pass, with the same toolchain check, in the same commit,
  gate and release as the compose pins. Across the fleet, the only base of
  the form `FROM x:${ARG}` with an ARG naming a minor line and no digest was
  rathena-docker's; three literal bases have no digest either
  (`python:3.13-alpine` in rathena-docker, `ubuntu:26.04` in quake3,
  `dotnet/sdk` and `dotnet/runtime:10.0` in modernuo-docker).
- **Triage asks the registry for every pin's own patch line.** A template's
  freshness check names one version, upstream's newest, and a check that does
  not know a pin's line can never go red about it. Measured on 2026-11-08,
  fifteen compose pins were behind a newer patch of their own major.minor and
  no alarm said so: the ten Mailu images (2024.06.67, .68 out), Zammad's
  Elasticsearch, Dify's plugin daemon and Weaviate have digest checks and no
  version check; Nextcloud's check reads `releases/latest`, which named the
  33.0.10 maintenance release, so 35.0.1 counted as ahead while 35.0.2 had
  been out since 10-15; Open WebUI's check cut a full tag (0.12.0) to its
  minor line, so 0.12.1 to 0.12.5 never showed, and once 0.13 was out the
  alarm named only 0.13 and a branch was all that came of it. Every pin
  tagged with a full version is now looked up in its registry (Docker Hub,
  ghcr.io, quay.io, mcr.microsoft.com, any v2 registry, anonymous token,
  passed to curl on stdin), and the newest tag of the same shape in the same
  major.minor (same prefix, same suffix, a higher patch, no pre-release)
  becomes a lag line naming that pin's variable. It runs through the refresh
  pass's own rules: the upstream review, a patch rides to main unless the
  review says do not, the next run judges the push and cuts the release or
  reverts. A red template gets it beside its alarm, read after the alarm so a
  minor that rides moves the pin first. Every other template gets it in a
  pass of its own after the refresh pass, skipped while it has a push nobody
  has judged yet, because the ledger keeps one row per repository. The list
  is asked from the line's prefix (`last=1.27.`), which puts Weaviate's line
  on the first page of more than fifty thousand tags; ghcr.io keeps tags in
  push order and answers that with nothing, so a block without the pinned
  tag is asked again from after that tag, which in push order is everything
  pushed since (two pages of Open WebUI's 1674). A registry that does not
  answer is reported as not checked, never as current. The `.env.example`
  whole-pin example (`# X_IMAGE_TAG=name:tag@sha256:…`) now moves with the
  pin the same way the `X_IMAGE_VERSION` line does, on an exact match: 61 of the
  fleet's 115 such lines are stale today and are left for a sweep. 64 new
  cases in `tests/test-triage.sh` (222), among them the whole script run dry
  and for real on a red and a green template against fake gh, docker, curl
  and local git remotes.
- **Conformance: no secret on a command line.** Every repository's shipped
  scripts, compose files, Dockerfiles, entrypoints and `*.tpl`, and at a
  level of its own its tests, are read for a secret handed to a program as an
  argument, where every user on the host reads it with `ps`: a MySQL or
  MariaDB client given `-p`, `--password=`, `docker -e NAME=value` for a name
  with PASS, PWD, SECRET, TOKEN, KEY or CRED in it, `env`/`sudo NAME=value`,
  `sqlcmd -P`, an `Authorization` header built from a variable, `mc alias set`
  with the secret key, a secret in `sed`'s arguments, a crontab line carrying
  one, a Source server's `+rcon_password`, and a secret compose interpolates
  into `command:` or `entrypoint:`. `redis-server` is let through by
  measurement: it overwrites its own arguments as it starts. A line may be
  declared with `# conformance: allow-argv-secret - <why>`. Found on
  2026-11-08 in 26 repositories of the fleet and the shared `tests/dr-drill.sh`
  of 47; every one fixed on main before this rule went live. Fourteen new cases
  in `tests/test-conformance.sh`, the planted text written in pieces so this
  repository does not trip its own rule.
- **Triage refreshes the base image digests of an image repository.**
  kubectl-docker, os-shell-docker, minio-client-docker and jmx-exporter-docker
  have no compose file; their bases are `FROM tag@sha256` lines in the
  Dockerfile. Debian and the Go images repush those tags every few days, the
  freshness check went red, and triage could only say "no compose file
  found". On 2026-11-05 and 11-07 the digests were moved by hand, with six
  patch releases; Dependabot never opened a pull request for one. Triage now
  writes the new digest, a Security line under [Unreleased] and a pending
  row, and pushes to main without a tag: the push rebuilds, tests and signs
  the image, the next run reverts a red build, and a green one cuts no
  release. It refuses when the image's own `*_VERSION` (Go, the JDK) differs
  between the two digests on amd64 or arm64, because jmx-exporter's recorded
  Maven checksums break on any JDK move, and when that version cannot be
  read. Tool versions (yq, mc, jmx_exporter) stay a person's and are named.
- **What two writers in one working tree cost, measured.** Two coding agents
  pointed at one checkout share one index: a commit takes whatever is staged
  when it runs, and `index.lock` fails the other writer at once. The manual
  Worktree index race workflow runs two scripted writers on a throwaway
  repository, both in one tree and then in a `git worktree` each, ten
  repeats of each, and counts commits that add the other writer's file,
  commits that land under the other writer's message (the two share
  `.git/COMMIT_EDITMSG`), commits that delete a file, files missing from the
  final tree, lock failures by kind, and the time from a change to its
  landed commit. Commits are judged by their author, one per writer, not by
  their message. The test plants each finding and a stale lock before the
  counters are believed. The result is kept in `docs/worktree-index-race.json`.
- **Every template's deploy job looks for anonymous volumes, and conformance
  requires it.** A `VOLUME` an image declares and no mount covers holds data
  the backups never see and a `down`/`up` replaces. GLPI's config, encryption
  key and uploads lived in one from 2026-08-31 to 2026-10-11, under a named
  volume mounted at a path the image never reads, and its data archives were
  empty with every check green. A fleet-wide read of every image's declared
  volumes found GLPI the only one holding real data; twenty others are logs,
  caches and the empty data directories of backup clients. The 56 templates
  that boot in CI now inspect every container they start and fail on an
  anonymous volume not listed, with the reason, in
  `.github/anonymous-volumes`.
- **A template built from source moves its commit on its own when no SQL
  moved.** rathena-docker pins `ARG RATHENA_REF=<sha>`, because rAthena has
  no releases, only a rolling master. On 2026-10-06 master moved two commits,
  both duplicate keys removed from item tables, and triage could only call it
  "nothing was auto-fixable". It now compares the two commits upstream: with
  no SQL file and no migration among the changed files, the pin moves and
  rides the digest-refresh gate (rebuild, boot, then release or revert); with
  one, the report names the file an existing database needs applied.
  Four planted cases in `tests/test-triage.sh`.

- **Every `update.sh` stops on an env file it cannot read, and conformance
  requires it.** The new-variable check read `.env` (or the `.tfvars`) with
  `2>/dev/null`. An env file a restore had copied back as root:root 0600 made
  every value in it look unset, and with nothing new to check the checkout
  went ahead and the stack failed afterwards on the permission, with the tree
  already on the new tag. The guard names the file, its owner and mode, and
  stops before anything moves; it went to all 75 templates. Running the real
  script for that case found a second silent exit: the `${VAR:?}` search,
  under `pipefail` in a command substitution, ended the script with status 1
  whenever a release added a variable and no compose file required one, which
  is four templates today. `tests/test-update-sh.sh` runs both against the
  published scripts in a sandbox, and again with each fix taken out.

- **The heartbeat reports a person outside the fleet who is waiting for an
  answer.** An issue or pull request opened by someone who is not the owner and
  not a bot, open for more than 48 hours, never answered or answered last by
  them, is a finding with its link. Keycloak #45 sat three days unanswered
  because nothing read the issue trackers; six planted cases show the rule
  telling a waiting person from an answered one, a fresh one, a bot and a pull
  request.

- **Fleet conformance requires every Traefik stack to take
  `TRAEFIK_READ_TIMEOUT`, `TRAEFIK_WRITE_TIMEOUT` and `TRAEFIK_IDLE_TIMEOUT`.**
  Traefik reads its static configuration from the command in the compose file,
  and an override can only replace that command whole. Forty of fifty stacks
  gave an operator no way to set the entry point's timeouts and nine used nine
  different names. Forty-five take the same three today, each stack's older
  name nested inside so it keeps working; the five holding a pending security
  refresh follow once the triage has released it. Two planted cases: a timeout removed
  and a timeout written as a literal.

### Changed
- **fleet-lifecycle watches Confluence and Jira on their LTS lines.** On
  2026-10-10 Confluence 11.0 arrived needing PostgreSQL 17 and a one-way
  upgrade, and the template stayed on 10.2, Atlassian's Long Term Support
  release; its freshness check now follows that line. Holding a line needs
  someone to notice when it ends, so the end of 10.2 (2027-12-02) and of
  Jira's 11.3 LTS (2027-12-03) are read from their vendor's calendar like
  any data store's, and reported 180 days ahead.
- **Triage moves `.env.example` with the pin.** The commented `X_IMAGE_VERSION=` default now follows every version bump and every prepared major, the way the README already did. Conformance reports an example that names a version the compose file no longer pins; on 2026-09-30 fifty-four such lines across forty-two templates were found and fixed by hand.

- **The weekly sweep of the house writes down only what could become a
  template change.** Its report listed every commit it had read, the host it
  came from and the model's verdict on each, local ones included: a weekly
  narrative of two home servers for the sake of the few rows that could move
  to a public repository. The mirrors hold the commits already. The report now
  carries the counts, the rows judged portable or already shipped, and the
  sections for the portable ones; everything judged local is a number.

- **The profile's badge line says why seven public repositories are not
  registered.** The profile carried 97 public repositories, 90 registered for
  the badge and 88 under the standard, and nothing said how they relate; a
  careful reader could take three counts for three fleets. The line now says
  that the unregistered ones hold no code to rate.

### Fixed
- **Triage tells "no such tag" from "the registry did not answer".** Every
  digest was read as `imagetools inspect ... 2>/dev/null || true`, so any
  refusal, a Docker Hub 429 included, came back empty and was reported as a
  tag not published yet. `resolve_digest` now returns the digest, "no such
  manifest" (manifest unknown, not found) or "not checked" with the
  registry's reason, and every caller says which: a 429 is never "current"
  and never "unpublished". Ten new cases in `tests/test-triage.sh`; with the
  old reading restored, six of them fail.
- **`verify-mapping.sh` sends the GitHub token in a curl config file**, not as
  `-H` on curl's command line.
- **The public heartbeat no longer asks about private repositories.** Its
  sweep looked for stuck Dependabot pull requests and dead schedules in the
  private repositories too, and a finding there carries the repository's name
  and the title of the update, into a run log, a step summary and an issue
  anyone can read. Nothing had leaked by 2026-10-27; the first private pull
  request left open for a day would have. The public sweep now lists public
  repositories only, a person waiting is reported only where that copy may
  name the repository, and a watched private repository is counted rather
  than named. The private half moved to the private copy (`--private`, which
  refuses to run unless `FLEET_ROLE=house`), so the alarm for the private
  website's pull requests still reaches a person, by name, in that copy's
  own heartbeat issue. `tests/test-heartbeat-privacy.sh` runs the whole
  script against a fake `gh` with a private repository planted and fails on
  its name or title in the public output.

- **A pin to a release line gets its baseline too.** Open WebUI is pinned as
  `0.11`, a tag the image carries for the newest 0.11.x, and no GitHub release
  has that name, so on 2026-10-11 the move to 0.12.0 was reviewed with no
  baseline at all. The newest stable release inside the line is now read
  (v0.11.4 there), and the review is told that is what it got.

- **The heartbeat asks a second index before it calls a schedule stopped.**
  On 2026-10-07 at 14:27 it reported keycloak's daily verification as silent
  for 74 hours; it had fired ninety minutes earlier. Both of its questions
  went through GitHub's `event=schedule` filter, and that filter was the stale
  part: asked again it answered with a run 339 hours old, while the plain list
  of the workflow's runs was current. The plain list is now asked first: a
  scheduled run in it inside the workflow's own period settles the question
  in one request, and only an older one goes on to the filtered questions,
  where the newest answer of all still wins. The first version of this fix
  asked the plain list third, on top of the other two; with the filter stale
  nearly everywhere the sweep outgrew its twenty minutes and reported
  nothing, which is why the order matters. A plain list that cannot be read
  costs that one answer, not the sweep. The checks of this repository's own
  scheduled and push workflows merge the two lists by run id. The plain list
  is asked for twenty runs, not a hundred: a hundred is 1.6 MB and three and a
  half seconds per workflow, which across some 330 workflows was the nineteen
  minutes the second attempt took. And a server error no longer ends the
  sweep: two runs in a row died on one HTTP 500 for a single commit's
  check-runs that GitHub answered correctly minutes later, so a 5xx is asked
  twice more after a pause while a 4xx stays an answer. The job's limit is
  thirty minutes, up from twenty that a fifteen-to-seventeen-minute sweep had
  already outgrown.

- **A tag announced an hour ago is a wait, not a decision.** On 2026-10-07
  Ghost tagged 6.69.0 on GitHub one minute after the triage run started, the
  official image was hours from Docker Hub, and the report said "needs a
  human" regardless, which opened a decision issue for a routine wait. The
  age of the upstream release now decides: under 72 hours the line says it is
  a wait; older, or when the age cannot be read, a person is told, with the
  age, because a tag that never appears leaves the repository red for good.

- **The pending ledger survives a push that lands during a triage run.**
  The step that saves it committed, ran `git pull --rebase || true` and
  pushed, and the rebase had never once worked: `scripts/fleet-triage.sh` was
  committed without its exec bit on 2026-09-01, the job's `chmod +x` left it
  modified, and git refuses to rebase over a modified file. It held only
  because nothing else pushed mid-run. On 2026-10-06 at 23:11 a publish did,
  the ledger was lost, and the next run judged the previous run's twenty-six
  refreshes a second time and released them again; every one of those
  commits had its own green deploy run, checked afterwards. The ledger is now
  laid on top of the current main and pushed, three tries, failing the job by
  name if it cannot. The scripts are committed executable, and
  `tests/test-file-modes.sh` fails on any that is not.

- **The latest run on main is chosen by triage, not by GitHub's branch
  filter.** On 2026-10-06 the rerun pass asked for the newest run on main with
  `--branch main --limit 1` and was answered with one from 2026-09-14, three
  weeks and two newer runs old, so the report called a fixed freshness alarm
  current. The freshness pass in the same run, listing without the filter,
  saw that morning's run. Every lookup that wanted main now lists without it
  and picks main itself, newest first; a failed call still fails, so the
  retry around it keeps working.

- **The upstream review reads the release a template already runs, as a
  baseline.** On 2026-10-06 the review of Rocket.Chat 8.8.1 to 8.9.0 read
  `MongoDB: 8.0` under the new engine versions, called it a mismatch with
  the template's MongoDB 7.0, and triage held the bump for a person. The
  8.8.1 notes carried the same line, the template had been running 8.8.1 on
  7.0, and the startup check that enforces the version was byte-for-byte
  unchanged: it exits only below 7.0. The review had only been shown the
  notes after the pin. It now also gets the pinned release's own notes, and
  a requirement that release already stated cannot decide the verdict.
  `tests/test-review-baseline.sh` covers the lookup and reads 8.8.1 live.
- **A run lookup that GitHub did not answer is no longer "CI never answered".** On 2026-10-05 kf2's digest refresh, green one minute after its push, was reported as unjudged after 16.8 hours, escalated to a person and dropped from the pending ledger, so its release was never cut: the lookup's own failure had been swallowed into an empty result. A failed lookup is retried once and, if GitHub still says nothing, the row is kept with no verdict for the next run. The planted test with a `gh` that refuses every call fails on the old code exactly as production did.
- **Every review source is proven by tag, and "GitHub did not answer" is no longer "absent".** `scripts/verify-mapping.sh` accepts a mapping only when the repository exists under exactly that name and carries the pinned version as a tag, and exits 0 proven, 1 disproven, 2 no verdict. `tests/test-review-sources.sh` runs it on all 66 mappings against `PROVEN_AT`, the version that proved each, and shows it a missing repository, a redirect to another project, a missing tag, a good mapping and a refused credential. Proving them found four mappings that pointed at packaging repositories with no version tags (postgres, wordpress, xwiki, the Project Zomboid image), which the review had been reading as "no releases found"; they moved to NO_NOTES with where the notes actually live, and Nextcloud now reads nextcloud/server instead of nextcloud/docker.
- **Publishing refuses to revert a change made on the public copy.** Dependabot and its automerge work on the public side; the export is the private tree, so the next publish silently undid each bump and Dependabot reopened it a week later. On 2026-10-03 #9 (upload-artifact v7.0.1, upload-sarif v4.38.2) was merged there while the private copy still carried v5.0.0 and v4.38.1. `publish-public.sh` now asks, for every path it would change, who changed it last on the public side, and stops on anyone but the publisher, naming the path. The two pins are ported here.
- **A pre-release is never a bump, whatever the upstream feed calls it.** On 2026-10-02 requarks published Wiki.js 3.0.0-beta.617 without the pre-release flag, `releases/latest` named it, and triage prepared a branch to move the template onto a beta. A version with an alpha, beta, rc, preview, dev, nightly or snapshot suffix is now reported once and left alone; the Wiki.js freshness check reads the newest stable release instead of `releases/latest`.
- **A version bump moves the pin the alarm names, not every pin that shares the version.** On 2026-10-01 `itzg/mc-backup` went to 2026.9.3; the Minecraft server image, on its own release line, pinned the same 2026.9.2, and triage tried to move it to a tag that does not exist and asked a person about it. When a freshness alarm names its variable (`X_IMAGE_TAG is behind: …`), only that pin moves now.

- **The commit message goes through the export gate too.** The public copy
  is committed with the private commit's first line, and the deny list had
  never been asked about it: a hostname in a message would have reached the
  public history, where main cannot be rewritten. A message matching the
  list now refuses the publish and says so; the suite plants one.

- **The waiting-person rule no longer takes the fleet check down with it.**
  Its search named neither issues nor pull requests, which the search API now
  refuses with HTTP 422; on 27 September that one refusal ended the whole
  fleet check before it reported anything, and heartbeat issue #5 said so.
  It now asks once for issues and once for pull requests, and the suite's fake
  refuses a query that names neither, as GitHub does.

## [1.0.0] - 2026-09-26

The first public release. The templates have carried their own automation
since April 2026 and this repository has run them together since 1 September;
this is the same code, published with a clean history. What it
learned on the way is on the [ledger](https://heyvaldemar.com/ledger/), and the
trade-offs it embodies are the [decisions](https://heyvaldemar.com/decisions/).

### Added

- **Fleet Triage**, twice a day: reruns a run once when its log names a
  registry refusal; for a digest repush or a patch release reads the upstream
  release notes through Claude and writes a verdict, moves the pin, pushes, and
  judges that push at the next run: green cuts a release, a red run reverts,
  any other answer is left in place. Minor and major versions are prepared on
  a branch for a person.
- **Fleet Heartbeat**, twice a day: whether every scheduled workflow here and
  across the fleet fired inside its own interval, whether a push workflow is
  red on main, the standard files and branch rules, every URL in every
  security policy, and an external dead-man switch for the heartbeat itself.
- **Fleet Conformance**, daily: digest pins, restart policies, every variable
  the compose file needs present in `.env.example`, every restore script run
  by a test, every prune exercised by a test.
- **Fleet Catalog**, daily: the catalogue, the profile's evidence line and
  `fleet.json` for the website, with OpenSSF Scorecard and the OpenSSF Best
  Practices badge read back from their own sites.
- **Fleet Lifecycle** and **Fleet Scout**, weekly.
- **The rollouts** under `scripts/rollout-*.sh` that took the fleet from one
  state to the next, each idempotent and naming what it left alone.
- **Tests** for every rule, each planting the violation the rule exists for.
- **Signed releases**: an archive of the tag, a keyless Sigstore signature and
  SLSA build provenance on every release, by `release-assets.yml`.
