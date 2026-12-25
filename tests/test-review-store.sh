#!/usr/bin/env bash
# A review is asked for once, and again only when what it was shown changed.
#
# Triage meets every held bump at every run. Its reviews were remembered inside
# one run only, so a bump that waited two weeks for a person was reviewed, and
# paid for, twenty-eight times. This drives main() itself with the network and
# the model replaced, counts how often the model is asked, and changes one
# input at a time.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
python3 - <<'PY'
import contextlib, importlib.util, io, json, os, sys, tempfile, types

for name in ("anthropic", "anthropic_federation"):
    mod = types.ModuleType(name)
    if name == "anthropic":
        mod.Anthropic = lambda **k: None
        mod.WorkloadIdentityCredentials = lambda **k: None
    else:
        mod.FEDERATION = {}
        mod.answer = lambda *a, **k: ("", None)
        mod.github_oidc_token = lambda *a, **k: ""
    sys.modules[name] = mod

spec = importlib.util.spec_from_file_location("ur", "scripts/upstream-review.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

passed = failed = 0
def check(what, got, want):
    global passed, failed
    if got == want:
        print("  PASS: %s" % what); passed += 1
    else:
        print("  FAIL: %s\n        got %r, wanted %r" % (what, got, want)); failed += 1

asked = []
reply = ["**Verdict:** NEEDS ATTENTION - a migration"]
def answer(client, **call):
    asked.append(call["messages"][0]["content"])
    return reply[0], types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=100, output_tokens=10))
m.answer = answer

world = {"notes": "### v1.1.0\nnew things", "diff": "no difference"}
m.release_notes = lambda source, frm, to: (world["notes"], None)
m.from_release = lambda source, frm: None
m.upgrade_doc = lambda source, to: (None, None, 0)
m.image_diff = lambda image, frm, to: world["diff"]

work = tempfile.mkdtemp()
os.chdir(work)
store = os.path.join(work, "store")
A, B = "a" * 64, "b" * 64
def template(app="1.0.0", db="16", digest=A):
    with open("t.yml", "w", encoding="utf-8") as f:
        f.write("image: o/app:%s@sha256:%s\nimage: postgres:%s@sha256:%s\n" % (app, digest, db, digest))

runs = [0]
def run(to="1.1.0", with_store=True, cache=None):
    """One triage run: its own run cache, the shared store. Returns how many
    times the model was asked, and what the run was given."""
    runs[0] += 1
    before = len(asked)
    sys.argv = ["x", "--repo", "t", "--image", "o/app", "--from", "1.0.0", "--to", to,
                "--out", "o.md", "--json", "o.json", "--cache", cache or os.path.join(work, "cache%d" % runs[0])]
    if with_store:
        sys.argv += ["--store", store]
    for f in ("o.md", "o.json"):
        if os.path.exists(f):
            os.remove(f)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        m.main()
    with open("o.md", encoding="utf-8") as f:
        text = f.read()
    with open("o.json", encoding="utf-8") as f:
        return len(asked) - before, text, json.load(f)

print("=== the same question, run after run ===")
template()
n, first, data = run()
check("the first run asks", n, 1)
check("and says it asked", data.get("kept_from"), None)
n, text, data = run()
check("the next run does not", n, 0)
check("it is given the same review", text, first)
check("with the verdict the bump is decided on", data["verdict"], "NEEDS ATTENTION - a migration")
check("and the day it was asked", data.get("kept_from"), data.get("asked_on"))
template(digest=B)
check("a rebuilt image moves only a digest: not asked", run()[0], 0)

print("=== something it was shown has changed ===")
template(db="17")
check("another version in the compose file: asked", run()[0], 1)
world["notes"] = "### v1.1.0\nnew things, and a breaking change added later"
check("the notes were edited: asked", run()[0], 1)
world["diff"] = "- `User`: '' -> '1000'"
check("the image configuration differs: asked", run()[0], 1)
check("another target version: asked", run(to="1.2.0")[0], 1)
model, m.MODEL = m.MODEL, "another-model"
check("another model: asked", run()[0], 1)
m.MODEL = model
check("back to a question already answered: not asked", run()[0], 0)

print("=== what must never be answered from the store ===")
world["notes"] = "### v1.1.0\nthird text"
reply[0] = "the model wrote no verdict line"
check("a reply without a verdict is not kept", [run()[0], run()[0]], [1, 1])
reply[0] = "**Verdict:** SAFE TO APPLY - fixes only"
check("so a good reply can still replace it", [run()[0], run()[0]], [1, 0])
for f in os.listdir(store):
    if f.endswith(".json"):
        with open(os.path.join(store, f), "w", encoding="utf-8") as h:
            h.write('{"verdict": "SAFE')
check("a torn entry is asked for again, not trusted", run()[0], 1)
check("without a store nothing is remembered", [run(with_store=False)[0], run(with_store=False)[0]], [1, 1])

print("=== the run cache still does its own job ===")
world["notes"] = "### v1.1.0\nfourth text"
shared = os.path.join(work, "one-run")
n, _, _ = run(cache=shared)
template(app="1.1.0", db="17")
n2, _, data = run(cache=shared)
check("a second image of the same release, mid-rewrite, is not asked", [n, n2], [1, 0])
check("and is marked as reused inside the run", data.get("reused_from"), "o/app")

print("\n%d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
PY
