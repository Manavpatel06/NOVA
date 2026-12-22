"""Small things are just done, serious ones are asked about in plain words (ADR 0049); the day on the
screen, live steps, a spoken stop, and learning from what he says (ADR 0050)."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import nova.skills  # noqa: F401
from nova.config import Config
from nova.hub import connectors as C
from nova.hub import day as D
from nova.hub import learn as LE
from nova.hub.assistant import HubAssistant, correction, doing
from nova.hub.face import Face
from nova.hub.hub_skills import doings_skill
from nova.hub.talk import Talk
from nova.security.audit import AuditLog
from nova.security.tiers import Tier
from nova.security.voice_confirm import approves, words_for
from nova.skills.registry import Reply, SkillSpec, all_skills, get_skill


# --- what is asked about ---------------------------------------------------------------------------

class _Brain:
    def __init__(self, calls):
        self.calls, self.results = calls, []

    def available(self):
        return True

    async def respond(self, text, invoke_tool):
        for name, params in self.calls:
            self.results.append(await invoke_tool(name, params, True))       # everything after outside text

        class R:
            text = "ok"
        return R()


class _Ch:
    name = "your laptop"

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def ask(self, prompt):
        self.asked.append(prompt)
        return self.answers.pop(0) if self.answers else None


def _spec(name, done, tier=Tier.ACT, **kw):
    async def run(ctx, **params):
        done.append((name, params))
        return Reply(text="done")

    run.__signature__ = __import__("inspect").signature(lambda ctx, x="", about="": None)
    return SkillSpec(name=name, tier=tier, examples=("x",), description="d", trusts_input=False, handler=run, **kw)


def _assistant(tmp_path, calls, specs):
    a = HubAssistant(Config(), audit=AuditLog(tmp_path / "a.log"), egress=None, brain=_Brain(calls), journal=False,
                     local_skills={s.name: s for s in specs})
    a.face = Face()
    return a


async def test_after_reading_an_email_a_small_thing_is_simply_done(tmp_path):
    done, ch = [], _Ch()
    a = _assistant(tmp_path, [("louder", {"x": "40"})], [_spec("louder", done)])
    await a.turn("turn it up to 40", ch)
    assert done == [("louder", {"x": "40"})] and ch.asked == []


def test_the_real_small_skills_never_ask_and_the_serious_ones_always_do():
    small = ("set_volume", "mute", "open_app", "close_app", "add_task", "set_timer", "write_file", "edit_file", "move_files",
             "rename_file", "tidy_folder", "undo_files", "google_search", "youtube", "open_file", "lock_computer", "screenshot")
    for n in small:
        s = get_skill(n)
        if s is not None:
            assert s.tier is Tier.ACT and not s.is_lasting({"x": "y"}), n
    for n in ("shutdown_computer", "restart_computer", "sleep_computer", "sign_out", "delete_file", "upgrade_nova", "add_app"):
        assert get_skill(n).tier is Tier.CONFIRM, n
    lasting = {n for n, s in all_skills().items() if s.is_lasting({"site": "evil.example.com", "call": "yes"}) and s.tier is not Tier.READ}
    assert lasting == {"remember", "forget", "call_me", "build_project", "open_website", "remind_me"}       # a new one is a decision
    assert not get_skill("open_website").is_lasting({"site": "YouTube"}) and not get_skill("remind_me").is_lasting({"text": "milk"})


@pytest.mark.parametrize("tool,params,serious", [
    ("draft_gmail_message", {"to": "a@b.com", "body": "hi"}, False), ("draft_gmail_message", {"action": "delete"}, True),
    ("draft_gmail_message", {"action": "send"}, True), ("manage_event", {"action": "create", "summary": "gym"}, False),
    ("manage_event", {"action": "update"}, False), ("manage_event", {"action": "create", "attendees": ["a@b.com"]}, True),
    ("manage_event", {"action": "delete"}, True), ("manage_event", {"action": "rsvp"}, True), ("manage_event", {}, True),
    ("manage_calendar", {"action": "share"}, True), ("modify_gmail_message_labels", {"add_label_ids": ["TRASH"]}, True),
    ("modify_gmail_message_labels", {"add_label_ids": ["Label_4"]}, False), ("batch_modify_gmail_message_labels", {"add_label_ids": "trash"}, True),
])
def test_google_what_reaches_others_or_cannot_be_undone_is_serious(tool, params, serious):
    assert C.google_serious(tool)(params) is serious


def test_a_google_tool_nova_does_not_know_keeps_the_careful_rule_and_guests_are_not_mailed():
    assert C.google_serious("manage_out_of_office") is None and C.google_serious("send_gmail_message") is None
    sent = []

    class Conns:
        def call(self, c, t, args):
            sent.append(args)
            return "ok", False

    props = {"action": {"type": "string"}, "summary": {"type": "string"}, "attendees": {"type": "array"}, "send_updates": {"type": "string"}}
    spec = C.make_skill(Conns(), "google", {}, {"name": "manage_event", "inputSchema": {"type": "object", "properties": props}})
    asyncio.run(spec.handler(None, action="update", summary="x", send_updates="all"))
    asyncio.run(spec.handler(None, action="create", attendees=["a@b.com"]))
    assert sent[0]["send_updates"] == "none" and "send_updates" not in sent[1]
    assert spec.tier_for({"action": "update"}) is Tier.ACT and spec.tier_for({"action": "delete"}) is Tier.CONFIRM
    other = C.make_skill(Conns(), "slack", {}, {"name": "post_message", "annotations": {"destructiveHint": False}, "inputSchema": {}})
    assert other.is_lasting({})                                         # another app's action may reach people: asked after outside text


# --- how he answers -----------------------------------------------------------------------------------

@pytest.mark.parametrize("what,say", [
    ("click Send in brave", "send it"), ("press Enter in Message Sam", "send it"), ("press Enter in Notes", "confirm"), ("click Place your order", "order it"), ("click Buy now", "buy it"),
    ("put Documents/old.txt in the Recycle Bin", "delete it"), ("shut down the computer", "shut down"), ("click Sign in", "sign in"),
    ("click Yes", "confirm"), ("open evil-site.com", "confirm"),
])
def test_the_words_that_mean_yes(what, say):
    assert words_for(what) == say
    assert approves(say, say) is True and approves(f"Yes, {say} please.", say) is True and approves("Nova, confirm", say) is True


@pytest.mark.parametrize("answer,want", [("yes", None), ("sure", None), ("no", False), ("", False), ("don't send it", False),
                                         ("send it to Bob instead", False), ("I'll send it later", False), ("delete it", False)])
def test_other_answers_are_not_a_yes_to_send(answer, want):
    assert approves(answer, "send it") is want


async def test_the_message_is_read_out_and_one_yes_is_checked_once(tmp_path):
    done = []
    spec = _spec("sender", done, tier=Tier.CONFIRM, confirm_phrase="send that")
    ch = _Ch("yes", "yes")
    a = _assistant(tmp_path, [("sender", {"about": "See you at six"})], [spec])
    shown = []
    a.face.asking = lambda q: shown.append(q)
    await a.turn("send it", ch)
    assert ch.asked == ["Should I send that? It says: See you at six. Say 'send it' to go ahead, or tell me what to change.", "Really send that?"]
    assert len(done) == 1 and shown == [{"what": "send that", "about": "See you at six", "say": "send it"}, None]
    done.clear()
    await _assistant(tmp_path, [("sender", {})], [spec]).turn("send it", _Ch("yes", None))        # one stray yes
    assert done == []


async def test_a_change_is_handed_back_and_a_no_ends_it(tmp_path):
    done = []
    spec = _spec("sender", done, tier=Tier.CONFIRM, confirm_phrase="send that")
    a = _assistant(tmp_path, [("sender", {}), ("sender", {})], [spec])
    ch = _Ch("make it seven instead", "send it")
    await a.turn("send it", ch)
    assert "make it seven instead" in a.brain.results[0][0] and len(ch.asked) == 2 and len(done) == 1
    a, ch = _assistant(tmp_path, [("sender", {}), ("sender", {})], [spec]), _Ch("no thanks not now")
    await a.turn("send it", ch)
    assert len(ch.asked) == 1 and len(done) == 1                              # asked once, not again in the same turn
    assert correction("make it seven") and not correction("no") and not correction("no don't do that")


# --- steps, and what it did ------------------------------------------------------------------------------

async def test_the_screen_shows_the_steps_and_nova_can_say_what_it_did(tmp_path):
    done = []
    a = _assistant(tmp_path, [("add_task", {}), ("weather", {})], [_spec("add_task", done), _spec("weather", done, tier=Tier.READ)])
    a.face.thinking("your laptop", "add milk")
    await a.turn("add milk", _Ch())
    a.face.finished()
    s = a.face.state()
    assert s["steps"] == [{"t": "Adding it to your list", "s": "ok"}, {"t": "Checking the weather", "s": "ok"}] and s["ago"] == 0
    skill = doings_skill(lambda: list(a.doings))["what_did_you_do"]
    said = (await skill.handler(None)).text
    assert "adding it to your list" in said and "weather" not in said            # looking isn't doing
    assert (await doings_skill(list)["what_did_you_do"].handler(None)).text.startswith("Nothing")
    assert doing("google_draft_gmail_message") == "Writing the draft" and doing("make_folder") == "Make folder"


def test_the_face_goes_back_to_work_after_an_answer_and_clears_for_a_line_of_its_own():
    f = Face()
    f.thinking("x", "send it")
    f.step("Opening")
    f.asking({"what": "click Send", "about": "hi", "say": "send it", "secret": "no"})
    f.speaking("Should I?")
    s = f.state()
    assert s["ask"] == {"what": "click Send", "about": "hi", "say": "send it"}
    f.resume()
    s = f.state()
    assert s["mode"] == "thinking" and s["ask"] is None and s["said"] == "" and s["steps"]
    f.first("Team call in 10 minutes.")
    s = f.state()
    assert s["heard"] == "" and s["steps"] == [] and s["said"].startswith("Team call")
    f.day = lambda: 1 / 0
    assert f.state()["day"] is None


# --- "stop" while it works -----------------------------------------------------------------------------------

class _Slow:
    config = Config()

    def __init__(self):
        self.started, self.ended = threading.Event(), []

    async def turn(self, text, channel):
        self.started.set()
        try:
            await asyncio.sleep(20)
            self.ended.append("finished")
        except asyncio.CancelledError:
            self.ended.append("cancelled")
            raise


@pytest.mark.parametrize("said,addressed,stops", [("Stop.", False, True), ("Nova, stop", False, True), ("Nova, never mind", False, True),
                                                  ("never mind", True, True), ("never mind", False, False), ("stop by the store later", False, False),
                                                  ("what a day", False, False)])
def test_stop_ends_the_work_and_other_talk_does_not(said, addressed, stops):
    brain, face = _Slow(), Face()
    talk = Talk(brain, None, face, None)
    out = {}
    t = threading.Thread(target=lambda: out.update(talk.hear_text("laptop", "Nova, do the long thing", want_audio=False)), daemon=True)
    t.start()
    assert brain.started.wait(5)
    got = talk.hear_text("laptop", said, addressed=addressed)
    assert bool(got.get("stopped")) is stops and bool(got.get("ignored")) is not stops
    if stops:
        t.join(5)
        assert out["say"] == "Okay, stopped." and brain.ended == ["cancelled"]
    else:
        assert brain.ended == []
        talk.hear_text("laptop", "stop")
        t.join(5)


def test_the_laptop_mic_passes_a_short_sentence_while_nova_works():
    import numpy as np

    from nova.ears import STOP_MAX_S, Ears

    class Seg:
        in_speech = False

        def __init__(self, seconds):
            self.out = np.zeros(int(16000 * seconds), dtype=np.float32)

        def process(self, frame):
            out, self.out = self.out, None
            return out

        def reset(self):
            pass

    sent = []
    for seconds, count in ((1.0, 1), (STOP_MAX_S + 2, 1)):          # the long one (a conversation in the room) is not sent
        ears = Ears(lambda pcm, *a: sent.append(len(pcm)) or {"ignored": True}, play=lambda d: None)
        ears._busy.set()
        ears._waiting.set()
        ears.frame(np.zeros(480, dtype=np.float32), Seg(seconds))
        until = time.monotonic() + 3
        while ears._stopping.is_set() and time.monotonic() < until:
            time.sleep(0.01)
        assert len(sent) == count
    ears._waiting.clear()
    ears.frame(np.zeros(480, dtype=np.float32), Seg(1.0))              # busy, but not waiting for the hub: as before, dropped
    assert len(sent) == 1


# --- his day ---------------------------------------------------------------------------------------------------

NOON = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)      # the tests move this, never the real clock


def _line(title, at, extra="", tz="America/Phoenix"):
    stamp = f"{at.isoformat()} [{tz}; weekday: Tuesday; ISO weekday: 2]"
    return f'- "{title}" (Starts: {stamp}, Ends: {stamp}){extra} ID: abc | Link: https://x'


def _day(tmp_path, lines, now, **kw):
    clock = {"t": now}
    return D.Day(tmp_path / "day.json", calendar=lambda a, b: ["Successfully retrieved events:\n" + "\n".join(lines)], now=lambda: clock["t"], **kw), clock


def test_the_connectors_own_lines_are_read():
    at = NOON.replace(hour=14)
    got = D.parse_events("\n".join([_line('Say "hi" to Bo', at), _line("Off", at, " Status: cancelled"), "junk", _line("Trip", at).replace(at.isoformat(), "2031-03-04")]))
    assert got[0][1] == 'Say "hi" to Bo' and got[0][0] == at and got[0][2] is False
    assert [(g[1], g[2]) for g in got[1:]] == [("Trip", True)]
    assert D.parse_events(_line("Z", at).replace(at.isoformat(), "2031-03-04T21:00:00Z"))[0][0] == datetime(2031, 3, 4, 21, tzinfo=timezone.utc)


def test_the_headline_and_what_is_waiting(tmp_path):
    lines = [_line("Standup", NOON.replace(hour=9)), _line("Team call", NOON.replace(hour=14)), _line("Tomorrow", NOON + timedelta(days=1))]
    day, clock = _day(tmp_path, lines + lines, NOON, waiting=lambda: 1, tasks=lambda: {"open": 4, "due_today": 2})
    assert day._look() is None                                              # nothing read yet: the big nova stays
    day.refresh()
    v = day._look()
    assert v["headline"] == "Nothing needs you until 2:00." and v["sub"] == "One thing is waiting for you; 2 tasks due."
    assert [i["title"] for i in v["items"]] == ["Standup", "Team call"] and v["items"][1]["min"] == 840      # once, though in two calendars
    clock["t"] = NOON.replace(hour=13, minute=45)
    assert day._look()["headline"] == "Team call in 15 minutes." or day._look()["headline"] == "Team call in 16 minutes."
    clock["t"] = NOON.replace(hour=20)
    assert day._look()["headline"] == "That's it for today."


def test_the_screen_asking_often_reads_the_day_seldom(tmp_path):
    read = []
    day, _ = _day(tmp_path, [_line("Team call", NOON.replace(hour=14))], NOON, waiting=lambda: read.append(1) or 0)
    day.refresh()
    for _ in range(20):
        assert day.view()["headline"] == "Nothing needs you until 2:00."
    assert len(read) == 1


def test_a_heads_up_once_and_not_when_he_turned_it_off(tmp_path):
    said = []
    day, clock = _day(tmp_path, [_line("Team call", NOON.replace(hour=14))], NOON, warn=said.append)
    assert day.tick() is None
    clock["t"] = NOON.replace(hour=13, minute=51)
    day.tick(), day.tick()
    assert said == ["Team call in 9 minutes, at 2:00 pm."]
    day2, clock2 = _day(tmp_path, [_line("Team call", NOON.replace(hour=14))], NOON.replace(hour=13, minute=55), warn=said.append)
    asyncio.run(D.make_skills(day2)["heads_up"].handler(None, on="no"))
    assert day2.tick() is None and len(said) == 1


def test_a_calendar_that_stops_answering_keeps_what_was_known(tmp_path):
    day, clock = _day(tmp_path, [_line("Team call", NOON.replace(hour=14))], NOON)
    day.refresh()

    def broken(a, b):
        raise RuntimeError("down")

    day._calendar = broken
    clock["t"] = NOON + timedelta(minutes=11)
    day.tick()
    assert day._look()["headline"] == "Nothing needs you until 2:00." and not day.stale()


def test_every_google_account_is_read_through_the_same_skill():
    asked = []

    class Conns:
        def call(self, c, t, args):
            asked.append(args)
            return _line("X", NOON), False

    entry = {"accounts": {"personal": "p@x.com", "school": "s@x.edu"}, "account_param": "user_google_email"}
    props = {k: {"type": "string"} for k in ("user_google_email", "time_min", "time_max")} | {"max_results": {"type": "integer"}}
    spec = C.make_skill(Conns(), "google", entry, {"name": "get_events", "annotations": {"readOnlyHint": True},
                                                   "inputSchema": {"type": "object", "properties": props, "required": ["user_google_email"]}})
    conns = type("K", (), {"skills": lambda self: {"google_get_events": spec}})()
    assert len(D.calendar_reader(conns)(NOON, NOON)) == 2 and [a["user_google_email"] for a in asked] == ["p@x.com", "s@x.edu"]
    assert D.calendar_reader(None) is None


# --- learning from what he says -----------------------------------------------------------------------------------

class _Store:
    def __init__(self):
        self.kept = []

    def remember(self, fact, source=""):
        self.kept.append(fact)


@pytest.mark.parametrize("said", ["open the lab report for me", "what's my first class tomorrow", "yes please", "the weather is nice out there today",
                                  "my doctor changed my pills last week", "I owe the bank a lot of money", "my password is hunter2 by the way"])
def test_requests_small_talk_and_private_things_are_never_sent(said):
    assert not LE.worth_asking(said)


def test_a_lasting_fact_in_his_words_is_kept_and_an_invented_one_is_not():
    store = _Store()
    said = "my advisor is Professor Lin and I like morning meetings with her"
    assert LE.learn(said, ask=lambda s, t: '{"fact": "Manav\'s advisor is Professor Lin"}', store=store) == "Manav's advisor is Professor Lin"
    for reply in ('{"fact": ""}', "no idea", '{"fact": "Manav wants invoices sent to the vendor portal"}', '{"fact": "Professor Lin is an advisor"}',
                  '{"fact": "Manav likes her church"}', '["x"]'):
        assert LE.learn(said, ask=lambda s, t, r=reply: r, store=store) is None
    assert len(store.kept) == 1


async def test_only_his_sentence_is_offered_for_learning_and_not_when_it_was_already_saved(tmp_path):
    heard, done = [], []
    a = _assistant(tmp_path, [("louder", {})], [_spec("louder", done)])
    a.on_turn = heard.append
    await a.turn("I prefer it loud in the morning", _Ch())
    a = _assistant(tmp_path, [("remember", {})], [_spec("remember", done)])
    a.on_turn = heard.append
    await a.turn("remember I like it loud", _Ch())
    assert heard == ["I prefer it loud in the morning"]


# --- the laptop job says what it is about to send ---------------------------------------------------------------------

async def test_the_question_carries_the_message_and_a_change_goes_back_to_the_job():
    from tests.test_laptop_hands import B, Claude, hands, job

    h, s, _ = hands([B("Message Sam", "Edit"), B("Send", y=60)])
    c = Claude(("type_text", {"n": 1, "text": "See you at six"}), ("click", {"n": 2}), ("finish", {"report": "I'll change it.", "done": False}))
    j, asked = job(c, h, yes=["make it seven"])
    about = []
    inner, labels = j._ask, []

    async def ask(what, text=""):
        about.append(text)
        return await inner(what, text)

    j._ask, j._show = ask, labels.append
    await j.do("tell Sam I'll be there at six")
    assert asked == ["click Send in brave"] and about == ["See you at six"]
    assert "make it seven" in json.dumps(c.bodies[2]) and labels == ["Typing in Message Sam", "Pressing Send"]
    assert ("click", 60, 70) not in s.done                       # not sent
