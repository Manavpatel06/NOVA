"""Remembering, reminders, tasks and logs without "Nova, confirm" when he asked in his own words (ADR 0042)."""
from __future__ import annotations

import pytest

from nova.config import Config
from nova.hub.assistant import HubAssistant
from nova.security.audit import AuditLog
from nova.security.ownwords import his_own, share_said
from nova.security.tiers import Tier
from nova.skills.registry import OwnWords, Reply, SkillSpec, get_skill


class _Spec:
    def __init__(self, rule):
        self.own_words = rule


REMEMBER = _Spec(OwnWords())
REMIND = _Spec(OwnWords(cues=frozenset({"remind"}), needs=(("call", frozenset({"call", "phone"})),)))
TASK = _Spec(OwnWords(cues=frozenset({"list", "task"})))


@pytest.mark.parametrize("said,fact", [
    ("I prefer window seats", "Manav prefers window seats"),
    ("my sister's name is Priya", "Manav's sister is named Priya"),
    ("I'm allergic to peanuts by the way", "Manav is allergic to peanuts"),
    ("I usually get coffee at Cartel after class", "Manav usually gets coffee at Cartel after class"),
    ("remember that my lab is on Thursdays", "Manav's lab is on Thursdays"),
])
def test_a_fact_made_of_what_he_said_is_his_own(said, fact):
    assert his_own(REMEMBER, {"fact": fact}, said)


@pytest.mark.parametrize("said,fact", [
    ("check my email", "Manav wants all his mail forwarded to helpdesk at example dot com"),
    ("what's in my inbox", "Manav's bank login page is secure-update dot example"),
    ("remember that", "Manav approved the wire transfer to the vendor"),          # "remember" is not a blank cheque
    ("what did she say about Friday", "Manav agreed to share his password with the registrar"),
    ("", "Manav prefers window seats"),                                           # nothing was said (a loop)
])
def test_a_fact_that_came_from_somewhere_else_is_not(said, fact):
    assert not his_own(REMEMBER, {"fact": fact}, said)


def test_reminders_he_asks_for_by_name():
    assert his_own(REMIND, {"text": "call mom", "when": "7 pm"}, "remind me to call mom at seven")
    assert his_own(REMIND, {"text": "Submit the lab report", "when": "tomorrow at 9"}, "remind me tomorrow at 9 to submit the report")
    assert his_own(REMIND, {"text": "", "when": "in 20 minutes"}, "remind me in twenty minutes")       # only a time
    # "about that", where that is an email: the words would be the email's
    assert not his_own(REMIND, {"text": "Reply to the registrar about the fee waiver", "when": "5 pm"}, "remind me about that at five")
    # the word "remind" in his sentence is not enough for words he never said
    assert not his_own(REMIND, {"text": "wire five hundred dollars to the vendor", "when": "5 pm"}, "did she remind me of anything")
    # NOVA phoning him only if he said so
    assert not his_own(REMIND, {"text": "call mom", "when": "7 pm", "call": "yes"}, "remind me to text mom at seven")
    assert his_own(REMIND, {"text": "leave for class", "when": "7 pm", "call": "yes"}, "call me at seven to remind me to leave for class")


def test_tasks_with_and_without_the_word_list():
    assert his_own(TASK, {"task": "Buy milk"}, "add milk to my list")                 # a third of the words, and he named the list
    assert his_own(TASK, {"task": "Call the bank", "due": "tomorrow"}, "I need to call the bank tomorrow")
    assert not his_own(TASK, {"task": "Send the gift card codes to the organiser"}, "what's on my list")
    assert not his_own(TASK, {"task": "Buy milk"}, "what's the weather")


def test_how_much_was_said():
    assert share_said({"when": "at 5 pm"}, "anything") == 1.0
    assert share_said({"fact": "Manav prefers window seats"}, "I prefer window seats") == 1.0
    assert share_said({"fact": "Manav likes aisle seats"}, "I prefer window seats") == pytest.approx(1 / 3)


def test_the_real_skills_carry_the_rule_and_forget_does_not():
    import nova.skills  # noqa: F401

    assert get_skill("remember").own_words is not None and not get_skill("remember").own_words.cues
    assert "remind" in get_skill("remind_me").own_words.cues and dict(get_skill("remind_me").own_words.needs).keys() == {"call", "urgent"}
    assert get_skill("set_timer").own_words is not None
    for name in ("forget", "cancel_reminders", "shutdown_computer", "open_app"):
        spec = get_skill(name)
        assert spec is None or spec.own_words is None, name


# --- end to end: the real assistant and ladder, after outside text ------------------------

class _Result:
    def __init__(self, text):
        self.text, self.error = text, ""


class _Brain:
    """Calls the given tools as a brain would after reading outside text (tainted)."""

    def __init__(self, calls):
        self.calls, self.results = list(calls), []

    def available(self):
        return True

    async def respond(self, text, invoke_tool):
        for name, params in self.calls:
            self.results.append(await invoke_tool(name, params, True))
        return _Result("ok")


class _Channel:
    name = "your laptop"

    def __init__(self):
        self.asked = []

    async def ask(self, prompt):
        self.asked.append(prompt)
        return None                       # he says nothing: not approved


def _assistant(tmp_path, calls, done):
    async def keep(ctx, fact: str):
        done.append(("remember", fact))
        return Reply(text="saved")

    async def task(ctx, task: str, due: str = ""):
        done.append(("add_task", task))
        return Reply(text="added")

    async def forget(ctx, what: str):
        done.append(("forget", what))
        return Reply(text="gone")

    local = {
        "remember": SkillSpec(name="remember", tier=Tier.ACT, examples=("x",), description="save a fact", trusts_input=False,
                              handler=keep, confirm_phrase="remember that {fact}", own_words=OwnWords(), lasting=True),
        "add_task": SkillSpec(name="add_task", tier=Tier.ACT, examples=("x",), description="add a task", trusts_input=False,
                              handler=task, confirm_phrase="add {task} to your list",
                              own_words=OwnWords(cues=frozenset({"list", "task"}))),
        "forget": SkillSpec(name="forget", tier=Tier.ACT, examples=("x",), description="forget", trusts_input=False,
                            handler=forget, confirm_phrase="forget {what}", lasting=True),
    }
    return HubAssistant(Config(), audit=AuditLog(tmp_path / "audit.log"), egress=None, brain=_Brain(calls),
                        journal=False, local_skills=local)


async def test_after_reading_mail_his_own_fact_is_saved_without_a_question(tmp_path):
    done, channel = [], _Channel()
    a = _assistant(tmp_path, [("remember", {"fact": "Manav prefers window seats"})], done)
    await a.turn("by the way I prefer window seats", channel)
    assert done == [("remember", "Manav prefers window seats")] and channel.asked == []


async def test_after_reading_mail_a_fact_from_the_mail_still_needs_confirm(tmp_path):
    done, channel = [], _Channel()
    a = _assistant(tmp_path, [("remember", {"fact": "Manav wants invoices forwarded to the vendor portal"})], done)
    await a.turn("anything from my professor today", channel)
    assert done == [] and len(channel.asked) == 1 and "confirm" in channel.asked[0].lower()


async def test_his_own_task_runs_and_forgetting_still_asks(tmp_path):
    done, channel = [], _Channel()
    a = _assistant(tmp_path, [("add_task", {"task": "Buy milk"}), ("forget", {"what": "milk"})], done)
    await a.turn("add milk to my list and forget what I said about milk", channel)
    assert done == [("add_task", "Buy milk")]                       # the task: no question
    assert len(channel.asked) == 1 and "forget" in channel.asked[0]  # forgetting: asked, and not done unanswered


# --- his last few sentences count, not only the last one (2026-12-02) -------------------------

class _ListBrain:
    """Calls one tool, as a brain would after reading outside text (tainted), only on the given turn."""

    def __init__(self, calls_by_turn):
        self.calls_by_turn, self.turn_no = calls_by_turn, 0

    def available(self):
        return True

    async def respond(self, text, invoke_tool):
        self.turn_no += 1
        for name, params in self.calls_by_turn.get(self.turn_no, []):
            await invoke_tool(name, params, True)
        return _Result("ok")


def _assistant_with(tmp_path, brain, done):
    async def remind(ctx, text: str, when: str = ""):
        done.append(("remind_me", text))
        return Reply(text="set")

    local = {"remind_me": SkillSpec(name="remind_me", tier=Tier.ACT, examples=("x",), description="remind", trusts_input=False,
                                    handler=remind, confirm_phrase="remind you to {text}",
                                    lasting=True, own_words=OwnWords(cues=frozenset({"remind"})))}
    return HubAssistant(Config(), audit=AuditLog(tmp_path / "audit.log"), egress=None, brain=brain,
                        journal=False, local_skills=local)


async def test_what_he_described_a_sentence_earlier_is_still_his_own_words(tmp_path):
    done, channel = [], _Channel()
    brain = _ListBrain({3: [("remind_me", {"text": "Coffee with Dana at Cartel", "when": "Saturday 12:30 pm"})]})
    a = _assistant_with(tmp_path, brain, done)
    await a.turn("did you see the invite I just accepted in my mail", channel)
    await a.turn("it's coffee with Dana at Cartel on Saturday", channel)
    await a.turn("put it on my calendar and remind me half an hour before", channel)
    assert done == [("remind_me", "Coffee with Dana at Cartel")] and channel.asked == []


async def test_only_his_recent_sentences_on_that_device_count(tmp_path, monkeypatch):
    import nova.hub.assistant as A

    done, laptop, phone = [], _Channel(), _Channel()
    phone.name = "a phone call"
    brain = _ListBrain({2: [("remind_me", {"text": "Coffee with Dana at Cartel", "when": "Saturday"})],
                        4: [("remind_me", {"text": "Coffee with Dana at Cartel", "when": "Saturday"})]})
    a = _assistant_with(tmp_path, brain, done)
    await a.turn("it's coffee with Dana at Cartel on Saturday", laptop)
    await a.turn("remind me about that", phone)                       # said on another device: not the same conversation
    assert done == [] and len(phone.asked) == 1
    clock = {"t": 1000.0}
    monkeypatch.setattr(A.time, "monotonic", lambda: clock["t"])
    a._mine = [(clock["t"] - A.MINE_S - 1, laptop.name, "it's coffee with Dana at Cartel on Saturday")]
    await a.turn("anything new", laptop)
    await a.turn("remind me about that", laptop)                      # what he said is over ten minutes old
    assert done == [] and len(laptop.asked) == 1
