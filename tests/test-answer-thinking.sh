#!/usr/bin/env bash
# answer() asks a model not to think up front, and which words do that depends
# on the model. This asserts that it asks in the words that model accepts, and
# that it asks once.
#
# It did not. answer() sent {"type": "disabled"} to every model and, on any
# error whose text contained the word "thinking", sent the request again
# without the field. That is right for claude-sonnet-5 and wrong for
# claude-sonnet-5-5, where the documentation says "disabled" is a 400 and the
# off switch is {"type": "between_tools"}. So the first request there was
# thrown away, and the second ran with thinking on and shared max_tokens with
# it, which is the exact failure the field exists to prevent (a 4000-token
# budget that came back as 4000 tokens of reasoning and no answer). The same
# substring also caught errors that had nothing to do with it.
#
# No request is made. The stand-in client answers the way the documentation's
# per-model table says the API answers, and counts the calls it was given.
# The table below is copied from
# https://platform.claude.com/docs/en/build-with-claude/thinking#configuring-thinking
# (read 2026-12-20) and written independently of the module's own, so a row
# that is wrong in one is caught by the other.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
python3 - <<'PY'
import importlib.util
import os
import sys
import types

sys.path.insert(0, "scripts")
spec = importlib.util.spec_from_file_location("fed", os.path.join("scripts", "anthropic_federation.py"))
fed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fed)

passed = failed = 0
def check(what, got, want):
    global passed, failed
    if got == want:
        print("  PASS: %s" % what); passed += 1
    else:
        print("  FAIL: %s\n        got %r, wanted %r" % (what, got, want)); failed += 1


class BadRequest(Exception):
    """What the SDK raises for an HTTP 400: anthropic.BadRequestError, whose
    status_code is 400 and whose text is the API's message."""
    status_code = 400


class Msg:
    def __init__(self, blocks, stop="end_turn", out=10):
        self.content = blocks
        self.stop_reason = stop
        self.usage = types.SimpleNamespace(input_tokens=1, output_tokens=out)

text_block = types.SimpleNamespace(text="### something\n- **Where:** somewhere")
thinking_block = types.SimpleNamespace(thinking="a long think and no answer")

# model: (accepts "disabled", accepts "between_tools"), by the table's columns.
# "high or below" in the table means a 400 at xhigh and max.
DOC = {
    "claude-sonnet-5-5":  (False, True),
    "claude-sonnet-5":    (True, False),
    "claude-haiku-5-5":   (True, False),
    "claude-opus-5":      (True, False),
    "claude-opus-5-5":    (False, False),
    "claude-fable-5-2":   (False, False),
    "claude-mythos-5-2":  (False, False),
    "claude-fable-5-1":   (False, False),
    "claude-mythos-5-1":  (False, False),
    "claude-fable-5":     (False, False),
    "claude-mythos-5":    (False, False),
    "claude-mythos-preview": (False, False),
}
HIGH_OR_BELOW = {"claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5"}


class Client:
    """Stands in for the SDK and for the API's answers to `thinking`. Keeps
    every request it was given."""
    def __init__(self, msg=None, always=None):
        self.msg = msg or Msg([text_block])
        self.always = always          # an error to raise on every call
        self.calls = []
        self.messages = types.SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        if self.always is not None:
            raise self.always
        model = kw.get("model")
        t = (kw.get("thinking") or {}).get("type")
        effort = (kw.get("output_config") or {}).get("effort")
        ok_disabled, ok_between = DOC.get(model, (False, False))
        if t == "disabled" and not ok_disabled:
            if model == "claude-sonnet-5-5":      # that model's own wording, from the errors page
                raise BadRequest('To turn thinking off on this model, send "thinking": {"type": "between_tools"} '
                                 'instead of {"type": "disabled"}.')
            raise BadRequest('"thinking.type.disabled" is not supported for this model.')
        if t == "between_tools" and not ok_between:
            raise BadRequest('"thinking.type.between_tools" is not supported for this model.')
        if t in ("disabled", "between_tools") and model in HIGH_OR_BELOW and effort in ("xhigh", "max"):
            raise BadRequest("output_config.effort '%s' is not supported when thinking is disabled on this model."
                             " Use effort 'high' or below, or enable thinking." % effort)
        return self.msg


def ask(model, **extra):
    c = Client()
    try:
        out = fed.answer(c, model=model, max_tokens=6000, system="s", messages=[{"role": "user", "content": "u"}], **extra)
    except Exception as e:                      # a request the API refused reaches the caller
        return c, e
    return c, out

def thinking_of(c):
    return [(k.get("thinking") or {}).get("type") for k in c.calls]


print("=== one call, in the words the model accepts ===")
c, out = ask("claude-sonnet-5-5")
check("claude-sonnet-5-5: exactly one request", len(c.calls), 1)
check("claude-sonnet-5-5: thinking is between_tools", thinking_of(c), ["between_tools"])
check("claude-sonnet-5-5: the answer comes back", isinstance(out, tuple) and out[0].startswith("### something"), True)
check("claude-sonnet-5-5: between_tools carries no other field", c.calls[0]["thinking"], {"type": "between_tools"})

c, out = ask("claude-sonnet-5")
check("claude-sonnet-5: exactly one request, thinking disabled", (len(c.calls), thinking_of(c)), (1, ["disabled"]))
for model in ("claude-haiku-5-5", "claude-opus-5"):
    c, out = ask(model)
    check("%s: exactly one request, thinking disabled" % model, (len(c.calls), thinking_of(c)), (1, ["disabled"]))

print()
print("=== a model whose thinking cannot be turned off ===")
for model in ("claude-opus-5-5", "claude-fable-5-2", "claude-mythos-5-2", "claude-fable-5-1", "claude-mythos-5-1",
              "claude-fable-5", "claude-mythos-5", "claude-mythos-preview"):
    c, out = ask(model)
    sent = c.calls[0] if c.calls else {}
    check("%s: one request, no disabled and no between_tools" % model,
          (len(c.calls), (sent.get("thinking") or {}).get("type") in ("disabled", "between_tools")), (1, False))
c, out = ask("claude-opus-5-5")
check("less thinking there means lower effort, and effort is all it asks for",
      (c.calls[0].get("output_config"), "thinking" in c.calls[0]), ({"effort": "low"}, False))

print()
print("=== a model this file has never heard of ===")
c, out = ask("claude-sonnet-9")
check("nothing about thinking is sent, so nothing can be a 400",
      (len(c.calls), "thinking" in c.calls[0], "output_config" in c.calls[0]), (1, False, False))
c = Client()
fed.answer(c, max_tokens=6000, messages=[])
check("a call with no model at all sends the call as it is", (len(c.calls), "thinking" in c.calls[0]), (1, False))

print()
print("=== what the caller said stands ===")
c, out = ask("claude-sonnet-5-5", thinking={"type": "adaptive"})
check("a thinking the caller passed is sent untouched, once", (len(c.calls), c.calls[0]["thinking"]), (1, {"type": "adaptive"}))
c, out = ask("claude-sonnet-5-5", thinking={"type": "disabled"})
check("and is not retried when the model refuses it: the caller hears of it",
      (len(c.calls), isinstance(out, BadRequest)), (1, True))
c, out = ask("claude-opus-5-5", output_config={"effort": "high"})
check("an output_config the caller passed is sent untouched", c.calls[0]["output_config"], {"effort": "high"})
c, out = ask("claude-sonnet-5-5", output_config={"effort": "xhigh"})
check("between_tools is a 400 at xhigh, so at xhigh nothing about thinking is sent",
      (len(c.calls), "thinking" in c.calls[0], c.calls[0]["output_config"]), (1, False, {"effort": "xhigh"}))
c, out = ask("claude-sonnet-5-5", output_config={"effort": "low"})
check("at low it is still between_tools", (len(c.calls), thinking_of(c)), (1, ["between_tools"]))
c, out = ask("claude-sonnet-5", output_config={"effort": "max"})
check("claude-sonnet-5 takes disabled at any effort, and the effort is the caller's",
      (len(c.calls), thinking_of(c), c.calls[0]["output_config"]), (1, ["disabled"], {"effort": "max"}))
c, out = ask("claude-opus-5", output_config={"effort": "max"})
check("claude-opus-5 takes disabled only at high or below, so at max none is sent",
      (len(c.calls), "thinking" in c.calls[0]), (1, False))

print()
print("=== the one refusal that is retried ===")
# A row that went stale: the model now refuses the field it used to take. This
# is the case the retry is for. Exactly one more request, without the field.
class Stale(Client):
    def _create(self, **kw):
        self.calls.append(kw)
        if "thinking" in kw:
            raise BadRequest('"thinking.type.disabled" is not supported for this model.')
        return self.msg
c = Stale()
out = fed.answer(c, model="claude-sonnet-5", max_tokens=6000, messages=[])
check("a 400 about thinking.type is asked again, once, without thinking",
      (len(c.calls), "thinking" in c.calls[0], "thinking" in c.calls[1], out[0].startswith("### something")),
      (2, True, False, True))

# Nothing else is. Each of these used to be retried because its text said
# "thinking" somewhere, which sent a second paid request for an error that a
# second request cannot fix, and hid the first one.
for what, err in [
        ("a 400 about something else that mentions thinking",
         BadRequest("output_config.effort 'xhigh' is not supported when thinking is disabled on this model.")),
        ("a 400 that is not about thinking at all", BadRequest("max_tokens: must be greater than 0")),
        ("a rate limit", type("RateLimit", (Exception,), {"status_code": 429})("thinking is slow today")),
        ("an overloaded API", type("Overloaded", (Exception,), {"status_code": 529})("thinking.type.disabled")),
        ("a TypeError from the SDK", TypeError("unexpected keyword argument 'thinking'")),
        ("an error with no status at all", RuntimeError("thinking.type.disabled"))]:
    c = Client(always=err)
    try:
        fed.answer(c, model="claude-sonnet-5", max_tokens=6000, messages=[])
        got = "no exception"
    except Exception as e:
        got = e
    check("%s reaches the caller after one request" % what, (len(c.calls), got is err), (1, True))

# The class check, against the real thing, when the SDK is there. The CI job
# that runs this file does not install it; the job that spends tokens does.
try:
    import anthropic
    try:
        import httpx2 as http
    except ImportError:
        import httpx as http
    body = {"type": "error", "error": {"type": "invalid_request_error",
                                       "message": '"thinking.type.disabled" is not supported for this model.'}}
    resp = http.Response(400, request=http.Request("POST", "https://api.anthropic.com/v1/messages"), json=body)
    real = anthropic.BadRequestError('"thinking.type.disabled" is not supported for this model.', response=resp, body=body)
except Exception as e:                           # no SDK, or one that builds errors differently
    real = None
    print("  SKIP: the SDK's own BadRequestError (%s)" % type(e).__name__)
if real is not None:
    class Real(Client):
        def _create(self, **kw):
            self.calls.append(kw)
            if "thinking" in kw:
                raise real
            return self.msg
    c = Real()
    fed.answer(c, model="claude-sonnet-5", max_tokens=6000, messages=[])
    check("the SDK's own BadRequestError is the one that is retried", len(c.calls), 2)

print()
print("=== an answer that is empty is not an answer ===")
got = fed.answer(Client(Msg([text_block])), model="claude-sonnet-5-5")[0]
check("a normal answer comes back as its text", got.startswith("### something"), True)
try:
    fed.answer(Client(Msg([thinking_block], stop="max_tokens", out=16000)), model="claude-sonnet-5-5")
    check("all budget spent on thinking is refused", "no exception", "an exception")
except RuntimeError as e:
    check("all budget spent on thinking is refused, and says so", "no text" in str(e) and "16000" in str(e), True)
got = fed.answer(Client(Msg([text_block], stop="max_tokens")), model="claude-sonnet-5-5")[0]
check("a truncated answer says so in the report itself", "cut off at the token ceiling" in got, True)

print()
print("passed: %d   failed: %d" % (passed, failed))
sys.exit(1 if failed else 0)
PY
