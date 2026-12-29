#!/usr/bin/env bash
# templates/check-advisories.py, the security advisory check a repository opts
# into. No network: its own selftest answers every request from recorded
# forms. Here the selftest itself is shown to test something: each rule of the
# check is broken in turn, in a copy, and the copy's selftest must fail.
#
#   ./tests/test-check-advisories.sh
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
CANON="$PWD/templates/check-advisories.py"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/advisories.XXXXXX")" || exit 1
trap 'rm -rf "$WORK"' EXIT
fail=0

if python3 "$CANON" selftest > "$WORK/canon.log" 2>&1; then
  echo "PASS the canon's selftest"
else
  echo "FAIL the canon's selftest"; sed 's/^/  | /' "$WORK/canon.log"; fail=1
fi

# mutate <name> <text in the canon> <what it becomes>
mutate() {
  python3 - "$CANON" "$WORK/mutant.py" "$2" "$3" <<'PY' || { echo "FAIL $1: stale, its text is no longer in the canon once"; fail=1; return; }
import sys
source, target, old, new = sys.argv[1:]
text = open(source, encoding="utf-8").read()
# The selftest is not mutated: the rule is broken, the cases stay.
code, mark, cases = text.partition("# --- The selftest")
if not mark or code.count(old) != 1:
    sys.exit(1)
open(target, "w", encoding="utf-8").write(code.replace(old, new) + mark + cases)
PY
  if python3 "$WORK/mutant.py" selftest > "$WORK/mutant.log" 2>&1; then
    echo "FAIL $1: the selftest passed"; fail=1
  elif grep -q '^selftest: FAILED' "$WORK/mutant.log"; then
    echo "PASS $1"
  else
    # A copy that only crashes proves nothing about the cases.
    echo "FAIL $1: the copy crashed instead of failing a case"; tail -3 "$WORK/mutant.log" | sed 's/^/  | /'; fail=1
  fi
}

mutate "a v2 row with no upper bound colours a v3 pin" 'rows = named or rows' 'rows = rows'
mutate "'||' is not read" 're.split(r"\|\||;", text)' 're.split(r";", text)'
mutate "a known advisory may be missing" 'if missing:' 'if False:'
mutate "one request, no retry" '(0,) + tuple(WAITS)' '(0,)'
mutate "an unreadable range reads as clean" 'return True if hit else None' 'return True if hit else False'
mutate "only the first page is read" 'found += data' 'found += data; url = None'
mutate "an error object reads as a list" 'if not isinstance(data, list):' 'if False:'
mutate "a review outlives the revision it read" 'review["updated_at"] == advisory.get("updated_at")' 'True'
mutate "a review is not tied to a version" ' and key(review["version"]) == pinned' ''
mutate "a fix on an older line clears the pin" 'line = [p for p in patched if p[:2] == pinned[:2]]' 'line = patched'
mutate "one fix of a line is enough" 'pinned >= max(line)' 'pinned >= min(line)'
mutate "a fix overrides a range that names a later version" ' and not any(held for _, _, held, _ in readable)' ''
mutate "a fix is picked out of prose" \
  'm = re.fullmatch(r"(?:>=|=)?\s*(%s)" % VERSION, part.strip())' 'm = re.search(r"(%s)" % VERSION, part)'
mutate "a wildcard below reads as the end of its line" \
  'lowers.append((key(v), op == ">="))' 'lowers.append((key(v, True), op == ">="))'
mutate "an unknown suffix is read as a prerelease" ' or (m.group(2) and not PRERELEASE.fullmatch(m.group(2)))' ''
mutate "a prerelease pin is compared as a release" \
  'not re.fullmatch(r"[vV]?\d+(\.\d+){%d,3}" % (least - 1), found[0])' 'key(found[0]) is None'
mutate "a list of versions means those versions only" \
  'uppers += [(key(v, True), True) for v in bare]' 'exact += [(key(v), key(v)) for v in bare]'
mutate "medium fails the run" 'serious = severity in SERIOUS or severity == "unrated"' 'serious = True'
mutate "no severity is not serious" 'serious = severity in SERIOUS or severity == "unrated"' 'serious = severity in SERIOUS'
mutate "a withdrawn advisory counts" 'if advisory.get("withdrawn_at"):' 'if False:'
mutate "advisory text is printed as written" \
  'text = re.sub(r"\s+", " ", str(text)).replace("::", ": :").strip()' 'text = str(text)'
mutate "an open range never ends" 'and pinned > max(patched)' 'and False'
mutate "an entry needs neither expect nor publishes_none" \
  'if not (ids and none is None) and not (none is True and expect is None):' 'if False:'
mutate "not checked does not fail the run" 'return 1 if security or not_checked else 0' 'return 1 if security else 0'
mutate "a fix clears a range that was not read" \
  'return True if hit else None' 'return True if hit else (False if patched else None)'
mutate "a fix clears a range that starts after it" \
  'return any(affected and any(low > fix for low in lows) for affected, _, _, lows in readable)' 'return False'
mutate "a word for later versions is dropped" 'if lower_word and (uppers or exact):' 'if False:'
mutate "a word for earlier versions is dropped" 'if upper_word and (lowers or exact):' 'if False:'
mutate "two numbers are a release anywhere" 'least = 2 if entry.get("two_part_releases") else 3' 'least = 2'
mutate "what an open range clears is not named" 'by_open_end.append((name, ident, severity))' 'pass'
mutate "every clearing is called the open range's" \
  'if judge(advisory, pinned, packages, least, open_ends=False)[0] is not False:' 'if True:'

exit "$fail"
