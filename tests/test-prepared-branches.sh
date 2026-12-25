#!/usr/bin/env bash
# The last stage of the triage must not be able to end it.
#
# From 2026-12-02 to 2026-12-24 every triage run stopped with exit code 1 at the
# first prepared branch of a template that writes its version into the image tag
# and has no *_IMAGE_VERSION variable: a grep that found nothing, under `set -e`
# with pipefail. The report was handed to the workflow a few lines further down,
# so for three weeks nothing that needed a person reached one.
#
# So this runs the real function under the script's own shell options, against a
# stand-in for the GitHub API, and then kills a run on purpose and asks whether
# its report still arrived.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
pass=0
fail=0
ok() { pass=$((pass + 1)); printf '  ok    %s\n' "$1"; }
no() { fail=$((fail + 1)); printf '  FAIL  %s\n' "$1"; }
has() { if grep -qF -- "$2" "$3"; then ok "$1"; else no "$1"; sed 's/^/          /' "$3"; fi; }

# git-auth.sh stops the shell without one; `gh` below is a stand-in.
export GH_TOKEN="${GH_TOKEN:-unused}"
FLEET_TEST_SOURCE_ONLY=1 . "$ROOT/scripts/fleet-triage.sh" || true
set +e   # the script turns it on; the cases below turn it on where it is judged
for f in sweep_prepared_branches on_exit review_tally kept_from; do
  if ! declare -f "$f" >/dev/null; then
    echo "  FAIL  $f could not be sourced from scripts/fleet-triage.sh"
    exit 1
  fi
done

D="sha256:$(printf 'a%.0s' $(seq 64))"
# compare <file> <removed line> <added line>
compare() { jq -n --arg f "$1" --arg p "@@ -1 +1 @@"$'\n'"-$2"$'\n'"+$3" '{files:[{filename:$f, patch:$p}]}'; }
compare literal.yml "  traefik: \${TRAEFIK_IMAGE_TAG:-traefik:3.7@$D}" "  traefik: \${TRAEFIK_IMAGE_TAG:-traefik:3.8.0@$D}" > "$WORK/literal.json"
compare gone.yml "  app: \${APP_IMAGE_VERSION:-1.0.0@$D}" "  app: \${APP_IMAGE_VERSION:-1.1.0@$D}" > "$WORK/gone.json"
compare behind.yml "  app: \${APP_IMAGE_VERSION:-1.0.0@$D}" "  app: \${APP_IMAGE_VERSION:-1.1.0@$D}" > "$WORK/behind.json"

# GitHub, for three templates with one prepared branch each.
gh() {
  case "$*" in
    "pr list"*) echo "" ;;
    *"/branches?"*) case "$*" in *literal*) echo "bump/3.8.0" ;; *) echo "bump/1.1.0" ;; esac ;;
    *DELETE*) echo "$*" >> "$WORK/deleted" ;;
    *owner/literal/compare*) cat "$WORK/literal.json" ;;
    *owner/gone/compare*) cat "$WORK/gone.json" ;;
    *owner/behind/compare*) cat "$WORK/behind.json" ;;
    *owner/literal/contents*) echo "  traefik: \${TRAEFIK_IMAGE_TAG:-traefik:3.7@$D}" ;;
    # The variable the branch moves is not on main any more.
    *owner/gone/contents*) echo "  app: \${OTHER_IMAGE_VERSION:-1.0.0@$D}" ;;
    *owner/behind/contents*) echo "  app: \${APP_IMAGE_VERSION:-2.0.0@$D}" ;;
    *) echo "unexpected: $*" >> "$WORK/unexpected"; return 1 ;;
  esac
}
OWNER=owner
DRY_RUN=false
PREPARED_THIS_RUN=()
SWEPT=0
REPORT="$WORK/report.md"

echo "== a prepared branch cannot end the run"
: > "$REPORT"
( set -euo pipefail
  for r in literal gone behind; do sweep_prepared_branches "$r"; done
  echo "reached the end" >> "$REPORT" ) >/dev/null 2>&1
rc=$?
if [ "$rc" -eq 0 ]; then ok "three branches are read and the run goes on"; else no "the run ended with exit $rc"; fi
has "it went past the last of them" "reached the end" "$REPORT"
has "a version written into the tag goes to a person" "literal: \`bump/3.8.0\` is still ahead of main" "$REPORT"
has "a variable main no longer has goes to a person" "gone: \`bump/1.1.0\` is still ahead of main" "$REPORT"
has "a branch main has overtaken is still deleted" "behind: deleted \`bump/1.1.0\` — main reached 2.0.0" "$REPORT"
if [ "$(grep -c . "$WORK/deleted" 2>/dev/null)" = 1 ]; then ok "and it is the only one deleted"; else no "wrong branches were deleted: $(cat "$WORK/deleted" 2>/dev/null)"; fi
if [ ! -e "$WORK/unexpected" ]; then ok "nothing else was asked of GitHub"; else no "$(cat "$WORK/unexpected")"; fi

echo "== a run that dies still files its report"
mkdir -p "$WORK/space"
printf '## Fleet triage\n\n- app: pin is odd, needs a human\n' > "$REPORT"
( set -euo pipefail
  WORKDIR="$(mktemp -d)"; FILED=0
  export GITHUB_WORKSPACE="$WORK/space" GITHUB_OUTPUT="$WORK/output" GITHUB_STEP_SUMMARY="$WORK/summary"
  trap on_exit EXIT
  false ) >/dev/null 2>&1
rc=$?
if [ "$rc" -eq 1 ]; then ok "the run is still red"; else no "the exit code became $rc"; fi
touch "$WORK/space/triage-report.md" "$WORK/output" "$WORK/summary"
has "what it had found reaches the workflow" "app: pin is odd, needs a human" "$WORK/space/triage-report.md"
has "with a line that the run stopped" "this run stopped before its end (exit 1)" "$WORK/space/triage-report.md"
has "both are counted, so the issue is written" "needs_human=2" "$WORK/output"
has "and the summary shows them" "this run stopped before its end" "$WORK/summary"

echo "== what the reviews cost"
echo '{"input_tokens":1000,"output_tokens":50}' > "$WORK/review-a.json"
echo '{"input_tokens":3000,"output_tokens":70,"kept_from":"2026-12-24"}' > "$WORK/review-b.json"
echo '{"input_tokens":1000,"output_tokens":50,"reused_from":"o/app"}' > "$WORK/review-c.json"
review_tally "$WORK"/review-*.json > "$WORK/tally"
has "only what was asked today is counted" "upstream reviews: 1 asked (1000 tokens in, 50 out), 2 kept from an earlier one" "$WORK/tally"
kept_from "$WORK/review-b.json" > "$WORK/kept"
has "a kept verdict names its day" "kept from 2026-12-24" "$WORK/kept"
if [ -z "$(kept_from "$WORK/review-a.json")" ]; then ok "a fresh one says nothing"; else no "a fresh review was called kept"; fi

rm -rf "$WORK"
echo
echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
