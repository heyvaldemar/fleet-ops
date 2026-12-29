# fleet-ops

[![Verify](https://github.com/heyvaldemar/fleet-ops/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/heyvaldemar/fleet-ops/actions/workflows/verify.yml)
[![Fleet heartbeat](https://github.com/heyvaldemar/fleet-ops/actions/workflows/fleet-heartbeat.yml/badge.svg?branch=main)](https://github.com/heyvaldemar/fleet-ops/actions/workflows/fleet-heartbeat.yml)
[![Fleet conformance](https://github.com/heyvaldemar/fleet-ops/actions/workflows/fleet-conformance.yml/badge.svg?branch=main)](https://github.com/heyvaldemar/fleet-ops/actions/workflows/fleet-conformance.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/heyvaldemar/fleet-ops/badge)](https://scorecard.dev/viewer/?uri=github.com/heyvaldemar/fleet-ops)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/14945/badge)](https://www.bestpractices.dev/projects/14945)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

The machinery that runs a fleet of more than a hundred public repositories without a person in the loop: self-hosting templates, Terraform pipelines, Kubernetes platforms, a published image and the tools around them ([counted every morning](https://github.com/heyvaldemar/catalog/blob/main/fleet.json)). It lives in GitHub Actions, reads every repository twice a day, moves what upstream moved, proves the move on a real deployment, cuts the release, and says out loud when it cannot decide. Every rule in it was shown a real violation before it was trusted, and the tests here plant those violations again on every push.

What it produces is public: [heyvaldemar.com/evidence](https://heyvaldemar.com/evidence/) carries the numbers it counts each morning, [heyvaldemar.com/ledger](https://heyvaldemar.com/ledger/) the findings that shaped it, and [heyvaldemar.com/decisions](https://heyvaldemar.com/decisions/) the trade-offs it embodies.

## What runs, and when

| Workflow | Cadence | What it does |
|---|---|---|
| [Fleet Triage](.github/workflows/fleet-triage.yml) | twice a day | Reads every template's freshness verdict. For a digest repush or a patch release it reads the upstream release notes through Claude, writes a verdict, moves the pin, and pushes. The next run reads that push's CI answer: green cuts a release, red reverts, anything else is left in place and judged as HEAD. Minor and major versions are prepared on a branch and handed to a person. Whatever the alarm says, every pin tagged with a full version is also looked up in its registry, and a newer patch of its own major.minor rides the same way: a check that only knows upstream's newest release cannot see the patches of the line a template is on. An index pushed again over the same linux/amd64 image is reported and not moved: it is no update. A template's own Dockerfile bases move with its compose pins. An image repository (a Dockerfile and `publish.yml`, no compose file) gets its `FROM tag@sha256` digests refreshed on main the same way, unless the Go or JDK version inside the base image moved: the push rebuilds, tests and signs the image, the next run reverts a red build, and no release is cut for a rebuilt base. A failed run is rerun once if the log says a registry refused it, and never twice. |
| [Fleet Heartbeat](.github/workflows/fleet-heartbeat.yml) | daily | Asks whether the watchers are still watching: every scheduled workflow in this repository and in the fleet, whether it fired inside its own interval, whether a push workflow is red on main, whether every repository carries the standard files and branch rules, whether every URL in every security policy answers. Findings go to one issue thread that is mailed only when the set of findings gains one. An external dead-man switch expects its ping, so GitHub not running this at all is also visible. |
| [Fleet Conformance](.github/workflows/fleet-conformance.yml) | daily | Asks a different question from CI: not "did it pass" but "does this repository still meet the standard". Digest pins, a restart policy on every service, every variable the compose needs present in the file people copy, every restore script actually run by a test, every prune actually exercised, no password or token handed to a program as an argument, where `ps` shows it to every user on the host. Each rule is broken on purpose in `tests/test-conformance.sh` before the check runs. |
| [Fleet Catalog](.github/workflows/fleet-catalog.yml) | daily | Recounts the fleet and rewrites the catalogue, the profile's evidence line and `fleet.json`, which the website reads. It repeats OpenSSF Scorecard's result and the OpenSSF Best Practices badge, low marks included, rather than awarding itself a number. Nothing is committed when only the timestamp changed. |
| [Fleet Lifecycle](.github/workflows/fleet-lifecycle.yml) | weekly | Reads every pinned upstream's end-of-life date and names what is about to be unsupported, with the waivers held on purpose printed beside it so they cannot become something nobody remembers deciding. |
| [Fleet Scout](.github/workflows/fleet-scout.yml) | weekly | Ranks the self-hosting catalogue for the next template worth writing, and remembers what was declined so it does not propose the same shortlist for ever. |
| [Power loss](.github/workflows/power-loss.yml) | when the drill changes | Cuts the power under a template in a virtual machine and says what came back: which services, after how long, and whether the data written seconds before is there. Two planted failures have to be flagged before any template is believed. The fleet itself is drilled on a workstation, not on a schedule here: [docs/power-loss.md](docs/power-loss.md). |
| [Verify](.github/workflows/verify.yml) | every push | Runs every suite under `tests/` and every linter at its default severity. |

The rollouts under `scripts/rollout-*.sh` are the one-shot waves that took the fleet from one state to the next: branch rules, security policies, signed releases, the badge, the prune test. Each one is idempotent and names what it left alone.

The files a repository carries byte for byte are in `templates/`. One of them a repository opts into: `check-advisories.py`, with an `advisories.json` naming what it pins, reads each upstream project's own security advisories at its repository and fails when one names the pinned version at critical or high, or when it could not ask. It exists because a freshness check says a pin is behind, never that it is dangerous, and a project's advisory can reach a scanner's database days or weeks after it is published. It sees only what a project publishes there: a fix shipped with no advisory is invisible to it. Conformance holds a copy to the template, and `tests/test-check-advisories.sh` breaks its rules one by one and expects its selftest to fail each time.

## The rules it runs on

- **A check that cannot fail is not a check.** Every rule has a test that plants the violation and fails if the rule stays quiet. `tests/` holds 470 such cases.
- **A cause is a claim until the isolating run passes.** A red run is rerun once when the log names a registry refusal; a second failure is a signal, not a flake.
- **Only a red answer reverts.** A pushed refresh is judged by the workflow that verifies it. Skipped, cancelled and running are not verdicts.
- **A number the fleet awarded itself is a claim; one measured by a third party is a measurement.** Scorecard and the Best Practices badge are read from their sites every morning and repeated, low marks included.
- **A wait for a number is an assumption; a wait for the event is a test.** The prune test polls for the prune, with a ceiling of two cycles, and prints how long it took.
- **A list by hand falls behind the files it describes.** The workflows this repository carries are named in `scripts/expected-workflows.txt`, and a difference between the list and the checkout is a finding.

Each of these has a date and a failure behind it. The [ledger](https://heyvaldemar.com/ledger/) has all of them.

## What is not here

This repository is the public copy of the one that acts. The private one also reads two home servers' configuration mirrors and files what they taught the fleet; those two scripts, their tests and their reports stay private because they name what runs in a house. Everything else is here. The gate that produces this copy lives in the private one: an export script that refuses the whole export if any published file matches a line of a deny list, and a test that plants a hostname and a private address to prove that it does. The deny list is the one file that cannot be published, because it spells out what it denies.

The private copy's history is not here either. It starts on 1 September 2026 and carries every wrong turn; the ledger tells that story in fewer words than `git log`.

## Verify what you run

Every release carries three files made on GitHub's runner with a short-lived identity and no stored key: `fleet-ops-<tag>.tar.gz`, a `git archive` of exactly the tree the tag points at; `fleet-ops-<tag>.tar.gz.sigstore.json`, a keyless [Sigstore](https://www.sigstore.dev/) signature over it; and `fleet-ops-<tag>.intoto.jsonl`, [SLSA](https://slsa.dev/) build provenance. To check them with nothing from this repository trusted:

```bash
cosign verify-blob fleet-ops-<tag>.tar.gz \
  --bundle fleet-ops-<tag>.tar.gz.sigstore.json \
  --certificate-identity https://github.com/heyvaldemar/fleet-ops/.github/workflows/release-assets.yml@refs/tags/<tag> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

slsa-verifier verify-artifact fleet-ops-<tag>.tar.gz \
  --provenance-path fleet-ops-<tag>.intoto.jsonl \
  --source-uri github.com/heyvaldemar/fleet-ops --source-tag <tag>
```

The identity is exact: this repository's `release-assets.yml`, on the tag you deploy. A signature from any other workflow, or from this one on another ref, fails the check.

The changes between releases are in [CHANGELOG.md](CHANGELOG.md).

## Running it yourself

The workflows need one secret, `FLEET_PAT`: a fine-grained token with Contents, Actions, Issues, Pull requests and Workflows read and write on the repositories the fleet manages; Workflows because rollouts and the publish push workflow files, which GitHub refuses without it. `HEARTBEAT_PING_URL` is optional and is the dead-man switch's address; unset, the heartbeat says so rather than passing quietly.

A copy that should read everything and push nothing sets the repository variable `FLEET_REHEARSAL=true`. This is how a new copy is proven beside the one that acts.

```bash
./tests/test-heartbeat.sh
./tests/test-triage.sh
./tests/test-conformance.sh /path/to/a/conforming/template
FLEET_LOCAL_DIR=/path/to/your/repos python3 scripts/fleet-conformance.py
```

Commits the fleet pushes are authored as the maintainer, with plain commit messages, the same convention as manual pushes. An AI agent does most of the typing across the fleet, and nothing it writes ships on its word: a release is cut only after the release commit itself deploys, backs up and restores in CI, and every rule here is tested against a planted violation before it is trusted.

## License

MIT. See [LICENSE](LICENSE). Security reports: [SECURITY.md](SECURITY.md).
