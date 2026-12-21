"""Longer requests finish, and a failure says why (2026-12-21: two Gmail drafts, one email and a
six-step request had failed on the hub and the log only said "said it couldn't")."""
from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest

from nova.brain.agent import Agent, tool_params
from nova.brain.max_brain import _actions
from nova.config import BrainConfig, Config
from nova.hub import connectors as C
from nova.hub.assistant import why
from nova.security.tiers import Tier
from nova.skills.registry import Reply, SkillSpec, not_approved


class _Egress:
    def __init__(self, replies):
        self.replies, self.bodies = list(replies), []

    def post_json(self, url, body, *, headers, timeout):
        self.bodies.append(json.loads(json.dumps(body)))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _use(name, inp, stop="tool_use"):
    return {"stop_reason": stop, "content": [{"type": "tool_use", "id": "t", "name": name, "input": inp}]}


def _say(text):
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}


async def _nothing(ctx, **kw):
    return Reply(text="")


APP = SkillSpec(name="google_manage_event", tier=Tier.CONFIRM, examples=("x",), description="d", trusts_input=False,
                handler=_nothing, untrusted_output=True,
                input_schema={"type": "object", "properties": {"attendees": {"type": "array"}}, "required": []})
OWN = SkillSpec(name="add_task", tier=Tier.ACT, examples=("x",), description="d", trusts_input=False, handler=_nothing)


def _agent(replies, **brain):
    cfg = dataclasses.replace(Config(), brain=dataclasses.replace(BrainConfig(), mode="api", web_search=False, **brain))
    eg = _Egress(replies)
    return Agent(cfg, eg, key_provider=lambda: "k", skills_provider=lambda: {s.name: s for s in (APP, OWN)}), eg


def _recorder(result=("ok", True)):
    calls = []

    async def invoke(name, params, tainted):
        calls.append((name, params))
        return result

    return invoke, calls


# --- what Claude filled in arrives as it was -------------------------------------------------

def test_a_connected_app_gets_lists_and_numbers_and_novas_own_skills_get_text():
    given = {"attendees": ["a@b.com", "c@d.com"], "n": 3, "meet": True, "note": None}
    assert tool_params(APP, given) == {"attendees": ["a@b.com", "c@d.com"], "n": 3, "meet": True}
    assert tool_params(OWN, {"task": "x", "n": 3, "due": None}) == {"task": "x", "n": "3"}      # never the word "None"
    assert tool_params(None, None) == {}
    with pytest.raises(TypeError):
        tool_params(OWN, "junk")
    assert _actions({"actions": [{"tool": "t", "params": {"a": [1, 2]}}]}) == [("t", {"a": [1, 2]})]


async def test_a_guest_list_reaches_the_calendar_as_a_list():
    sent = []

    class _Conns:
        def call(self, name, tool, args):
            sent.append(args)
            return "made", False

    spec = C.make_skill(_Conns(), "google", {}, {"name": "manage_event", "inputSchema": {
        "type": "object", "properties": {"attendees": {"type": "array", "items": {"type": "string"}}}}})
    a, _ = _agent([_use("google_manage_event", {"attendees": ["a@b.com", "c@d.com"]}), _say("Done.")])
    a._skills_provider = lambda: {spec.name: spec}

    async def invoke(name, params, tainted):
        r = await spec.handler(None, **params)
        return r.text, r.success

    await a.respond("add them both", invoke)
    assert sent == [{"attendees": ["a@b.com", "c@d.com"]}]


# --- running out of steps, being cut off, losing the connection --------------------------------

async def test_out_of_steps_he_still_hears_where_it_got_to():
    a, eg = _agent([_use("add_task", {"task": str(n)}) for n in range(3)] + [_say("I did three, two are left.")], max_steps=3)
    invoke, calls = _recorder()
    r = await a.respond("add these five", invoke)
    assert len(calls) == 3 and r.text == "I did three, two are left."
    assert eg.bodies[-1]["tool_choice"] == {"type": "none"} and "tool_choice" not in eg.bodies[0]


async def test_a_call_cut_off_halfway_is_not_run():
    a, eg = _agent([_use("google_manage_event", {}, stop="max_tokens"), _say("Let me keep it shorter.")])
    invoke, calls = _recorder()
    await a.respond("write a long one", invoke)
    result = eg.bodies[1]["messages"][-1]["content"][0]
    assert calls == [] and result["is_error"] is True and "NOT run" in result["content"]


async def test_an_email_is_never_read_out_raw_when_claude_stops_answering():
    a, _ = _agent([_use("google_manage_event", {}), RuntimeError("down")])
    invoke, _ = _recorder(("From: someone. Subject: private things", True))
    r = await a.respond("what's in it", invoke)
    assert "private" not in r.text and "partway" in r.text
    a, _ = _agent([_use("add_task", {"task": "milk"}), RuntimeError("down")])
    assert (await a.respond("add milk", _recorder(("Added milk.", True))[0])).text == "Added milk."   # NOVA's own words are fine


# --- the other mailbox ---------------------------------------------------------------------------

def _mail(read_only, answers):
    asked = []

    class _Conns:
        def call(self, name, tool, args):
            asked.append(args["who"])
            return answers[args["who"]]

    tool = {"name": "get_mail", "annotations": {"readOnlyHint": read_only},
            "inputSchema": {"type": "object", "properties": {"who": {"type": "string"}, "id": {"type": "string"}}, "required": ["who"]}}
    entry = {"accounts": {"personal": "p@x.com", "school": "s@x.edu"}, "account_param": "who"}
    return C.make_skill(_Conns(), "google", entry, tool), asked


def test_an_email_not_in_one_account_is_looked_for_in_the_other():
    answers = {"p@x.com": ("HttpError 404: Requested entity was not found.", True), "s@x.edu": ("Subject: hi", False)}
    spec, asked = _mail(True, answers)
    r = asyncio.run(spec.handler(None, who="personal", id="1"))
    assert r.success and asked == ["p@x.com", "s@x.edu"] and r.text == "(this was in the school account)\nSubject: hi"


@pytest.mark.parametrize("read_only,error", [(False, "404 not found"), (True, "401 unauthorized")])
def test_only_a_lookup_that_found_nothing_is_tried_again(read_only, error):
    spec, asked = _mail(read_only, {"p@x.com": (error, True), "s@x.edu": ("ok", False)})
    assert not asyncio.run(spec.handler(None, who="personal")).success and asked == ["p@x.com"]


# --- the reason, for nova-hub doctor ----------------------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    ("HttpError 404 when requesting https://x: Requested entity was not found", "not found"),
    ("invalid_grant: Token has been expired", "needs signing in again (nova-hub connect signin)"),
    ("1 validation error for call[draft]", "wrong or missing details"),
    ("Google didn't answer (it stopped)", "no answer in time"),
    ("Dear Bob, the rent is late", "said it couldn't"), ("", "said it couldn't"),
])
def test_a_failure_is_kept_as_a_kind_never_as_its_words(text, kind):
    assert why(text) == kind


def test_not_confirmed_is_not_a_failure():
    from nova.skills.registry import _spoken_denial_text

    assert not_approved(_spoken_denial_text("confirm_timed_out")) and not_approved(_spoken_denial_text("confirm_declined"))
    assert not not_approved("Gmail didn't answer") and not not_approved(_spoken_denial_text("audit_write_failed"))
