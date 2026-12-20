"""Where this repository's Claude calls get their credentials, and how they ask.

No API key exists anywhere. The runner mints a GitHub OIDC token and Anthropic
exchanges it under a federation rule pinned to this repository and branch, so
the only thing that can spend these tokens is a workflow in this repository.

The ids live here, in one file, because two copies of an id are two things that
can drift apart: the scout and the lab sweep both read them from this module.
"""
import json
import os
import urllib.parse
import urllib.request

FEDERATION = dict(
    federation_rule_id="fdrl_01QKt4B9nXuMiFwfXsK8fDgn",
    organization_id="5b81a33e-20db-4174-a4f6-b2b4a2ee5e4d",
    service_account_id="svac_01QYRK965GvQQP3PfxnPojcy",
    workspace_id="wrkspc_011m5s23CDKyf5tfBksDf2ht",
)


def github_oidc_token():
    url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=" + urllib.parse.quote("https://api.anthropic.com", safe="")
    req = urllib.request.Request(url, headers={"Authorization": "bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["value"]


# HOW EACH MODEL IS ASKED NOT TO THINK UP FRONT. Which words do it depends on
# the model, and a wrong word is an HTTP 400, so the words are chosen from the
# model's name before the first request, from the per-model table at
# https://platform.claude.com/docs/en/build-with-claude/thinking#configuring-thinking
# One row here per row of that table that says how; a model the table does not
# name gets no `thinking` field at all, which is the one setting no row of it
# rejects. When Anthropic ships a model, the table gains a row and so does this:
# tests/test-answer-thinking.sh holds a second copy of the table to compare to.
#
# model: (the value its row accepts for "off", and whether the row accepts it
# only "at `high` effort or below", i.e. not at xhigh and max)
_THINKING_OFF = {
    "claude-sonnet-5-5": ({"type": "between_tools"}, True),
    "claude-sonnet-5": ({"type": "disabled"}, False),
    "claude-haiku-5-5": ({"type": "disabled"}, True),
    "claude-opus-5": ({"type": "disabled"}, True),
}
# Rows where both "disabled" and "between_tools" are a 400: thinking is always
# on, and the table's advice is to lower the effort level to get less of it.
_THINKING_ALWAYS_ON = frozenset((
    "claude-opus-5-5", "claude-fable-5-2", "claude-mythos-5-2", "claude-fable-5-1",
    "claude-mythos-5-1", "claude-fable-5", "claude-mythos-5", "claude-mythos-preview",
))
_EFFORT_TOO_HIGH = ("xhigh", "max")


def thinking_shape(call):
    """The keyword arguments to add to `call` so its model does not think up front.

    Nothing the caller passed is overridden: a `thinking` or an `output_config`
    in `call` means the caller decided, and nothing is added for that field.
    """
    if "thinking" in call:
        return {}
    model = call.get("model")
    if model in _THINKING_ALWAYS_ON:
        return {} if "output_config" in call else {"output_config": {"effort": "low"}}
    if model in _THINKING_OFF:
        value, high_or_below = _THINKING_OFF[model]
        effort = (call.get("output_config") or {}).get("effort")
        if high_or_below and effort in _EFFORT_TOO_HIGH:
            return {}                           # the row's "off" is a 400 at this effort
        return {"thinking": dict(value)}
    return {}


def _refused_thinking_type(e):
    """The one refusal worth asking again: an HTTP 400 whose message names a
    `thinking.type.<value>` the model does not support. Matched on the status
    rather than on the SDK's class so that this module imports nothing the
    tests would have to install."""
    return getattr(e, "status_code", None) == 400 and "thinking.type." in str(e)


def answer(client, **call):
    """One call, one text answer, or an exception that says why there is none.

    TWO THINGS EVERY CALLER HERE GOT WRONG. The lab sweep asked for 4000 tokens
    over 59 commits and got back usage saying out=4000 with not one text block
    in it: extended thinking is on by default for these models and produces
    nothing until it finishes, so the whole budget went into reasoning and the
    answer never started. Raised to 16000 it did the same. Sorting commit
    messages into three verdicts does not need it.

    And the report was written anyway, because the caller only ever read the
    text blocks and never asked whether there were any. An issue that looks
    like a verdict and is a blank is worse than no issue: it reads as "nothing
    here was worth doing". An empty answer raises; a truncated one says so in
    the text, where whoever reads the report will see it.

    THE REQUEST IS SHAPED FOR THE MODEL, once, before it is sent
    (thinking_shape). The first version sent {"type": "disabled"} to everyone
    and sent the request again, without the field, on any error whose text
    contained the word "thinking". On claude-sonnet-5-5 "disabled" is a 400, so
    the first request was wasted and the second ran with thinking on, sharing
    max_tokens with it: the failure above, back again. It also asked twice
    about errors that had nothing to do with it. Now a request that was shaped
    by this function and still draws a 400 about `thinking.type` (a row of the
    table that went stale) is sent once more without the field, and every other
    error reaches the caller as it is. A `thinking` or `output_config` the
    caller passed is never changed and never retried.
    """
    shaped = thinking_shape(call)
    try:
        msg = client.messages.create(**shaped, **call)
    except Exception as e:
        if "thinking" not in shaped or not _refused_thinking_type(e):
            raise
        del shaped["thinking"]
        msg = client.messages.create(**shaped, **call)
    text = "".join(getattr(b, "text", "") for b in msg.content).strip()
    if not text:
        raise RuntimeError("the model returned no text (stop_reason=%s, out=%d tokens)"
                           % (msg.stop_reason, msg.usage.output_tokens))
    if msg.stop_reason == "max_tokens":
        text += "\n\n*(cut off at the token ceiling: what follows the last section above was not assessed.)*"
    return text, msg
