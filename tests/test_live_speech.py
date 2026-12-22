"""NOVA speaks while Claude is still writing, through one unbroken stream, and the screen keeps pace
(ADR 0051; Manav, 2026-12-22: "the sentence is shown way before and the voice is pretty broken, delayed")."""
from __future__ import annotations

import asyncio
import base64
import threading
import time

import numpy as np
import pytest

from nova.config import Config
from nova.ears import Ears, Speaker, from_wav
from nova.hub import talk as T
from nova.hub.assistant import slow
from nova.hub.face import Face
from nova.hub.voice import to_wav


def _wav(secs=0.2, rate=24000):
    quiet = np.zeros(int(rate * 0.05))
    tone = np.sin(np.arange(int(rate * secs)) / 10) * 12000
    return to_wav(np.concatenate([quiet, tone, quiet]).astype("<i2").tobytes(), rate)


class _Voice:
    """Takes `cost` seconds a piece, like the hub."""

    def __init__(self, cost=0.0):
        self.cost, self.said = cost, []

    def ready(self):
        return True

    def speak(self, text):
        time.sleep(self.cost)
        self.said.append(text)
        return _wav()


REPLY = "It's sunny today. You could walk to campus, and you'd still be early for the call. Take water with you."


class _Writer:
    """An assistant that writes its reply a few words at a time."""

    config = Config()

    def __init__(self, script):
        self.script = script

    async def turn(self, text, channel):
        for kind, what, pause in self.script:
            if kind == "write":
                so_far = ""
                for w in what.split(" "):
                    so_far = f"{so_far} {w}".strip()
                    channel.on_text(so_far)
                    await asyncio.sleep(pause)
                final = what
            elif kind == "tool":
                channel.on_tool(what)
                await asyncio.sleep(pause)
            elif kind == "ask":
                final = await channel.ask(what) and "Sent." or "Okay, not sent."
        return final


def _talk(script, voice=None, face=None):
    return T.Talk(_Writer(script), voice or _Voice(), face, None)


def _rest(talk, out):
    pieces, i = [], 1
    while out.get("more"):
        got = talk.more({"id": out["more"], "part": i})
        if got.get("wait"):
            continue
        if got["audio"]:
            pieces.append(got["audio"])
        if got["last"]:
            break
        i += 1
    return pieces


def test_the_first_words_are_heard_long_before_the_reply_is_written():
    talk = _talk([("write", REPLY, 0.04)])                             # about 0.8 s of writing
    t0 = time.monotonic()
    out = talk.hear_text("laptop", "Nova, how's the weather", live=True)
    first = time.monotonic() - t0
    assert out["live"] and out["say"] == "It's sunny today." and first < 0.5
    rest = _rest(talk, out)
    assert time.monotonic() - t0 > 0.7 and " ".join(talk._speech[out["more"]]["texts"]) == REPLY and len(rest) >= 2
    old = _talk([("write", REPLY, 0.04)])
    old.assistant.turn, was = None, old.assistant.turn

    async def plain(text, channel):                                   # a device that can't do this gets the old way
        channel.on_text, channel.on_tool = getattr(channel, "on_text", None) or (lambda s: None), lambda s: None
        return await was(text, channel)

    old.assistant.turn = plain
    t0 = time.monotonic()
    whole = old.hear_text("laptop", "Nova, how's the weather")
    assert "live" not in whole and whole["say"] == REPLY and time.monotonic() - t0 > 0.7


@pytest.mark.parametrize("final", [REPLY, "Yes.", "", "One. Two. Three.", "A single long line without any stop that just goes on and on for a good while"])
def test_whatever_is_written_is_said_once_and_in_order(final):
    live = T._Live(_Voice())
    for n in range(1, len(final) + 1):
        live.feed(final[:n])
    live.finish(final)
    assert " ".join(live.texts) == final
    live.feed("late words")
    live.finish("again")
    assert " ".join(live.texts) == final


def test_a_word_before_a_slow_tool_and_none_before_a_quick_one():
    live = T._Live(_Voice())
    live.pause("Checking your calendar.")                             # nothing written yet: say what it is doing
    live.pause("Reading the email.")                                  # said something already: don't narrate everything
    live.feed("You're free")
    live.finish("You're free at three.")
    assert live.texts == ["Checking your calendar.", "You're free at three."]
    live = T._Live(_Voice())
    live.feed("Let me look at your mail")
    live.pause("Looking through your email.")                         # its own words win over the stock line
    live.finish("Two new ones.")
    assert live.texts == ["Let me look at your mail", "Two new ones."]
    live = T._Live(_Voice())
    live.feed("Setting it to forty")
    live.pause("")
    live.finish("Done, forty.")
    assert live.texts == ["Done, forty."]
    assert slow("google_search_gmail_messages") and slow("use_laptop") and not slow("set_volume") and not slow("google_search")


def test_a_device_waiting_for_words_that_are_not_there_yet_asks_again(monkeypatch):
    monkeypatch.setattr(T, "LIVE_WAIT_S", 0.05)
    talk = _talk([("tool", "Checking your calendar.", 0.5), ("write", "You're free.", 0.0)])
    out = talk.hear_text("laptop", "Nova, am I free", live=True)
    assert out["say"] == "Checking your calendar."
    assert talk.more({"id": out["more"], "part": 1}) == {"audio": "", "last": False, "wait": True}
    assert len(_rest(talk, out)) == 1


def test_a_question_in_the_middle_is_spoken_and_his_answer_gets_the_rest():
    talk = _talk([("tool", "Writing it.", 0.0), ("ask", "Send it?", 0)])
    out = talk.hear_text("laptop", "Nova, tell Sam yes", live=True)
    _rest(talk, out)
    assert talk._speech[out["more"]]["texts"] == ["Writing it.", "Send it?"]
    after = talk.hear_text("laptop", "send it", live=True)
    assert after["say"] == "Sent." and after["more"] != out["more"]


def test_a_new_question_over_a_reply_still_being_written_replaces_it():
    talk = _talk([("write", REPLY, 0.05)])
    first = talk.hear_text("laptop", "Nova, how's the weather", live=True)
    assert talk.hear_text("laptop", "yeah I think so too", live=True, interrupt=True) == {"ignored": True}
    again = talk.hear_text("laptop", "Nova, what about tomorrow", live=True, interrupt=True)
    assert again["say"] and again["more"] != first["more"]
    assert talk.more({"id": first["more"], "part": 9})["last"] is True      # the old one is over
    _rest(talk, again)
    assert " ".join(talk._speech[again["more"]]["texts"]) == REPLY           # and stole nothing from the new one


def test_a_pause_fits_its_punctuation():
    def secs(text):
        frames, rate = from_wav(T.shape(_wav(0.5), text))
        return len(frames) / rate

    assert secs("on Friday") < secs("on Friday,") < secs("on Friday.")
    assert secs("on Friday") < 0.58 and T.shape(b"junk", "x") == b"junk"


# --- the laptop: one stream for a whole reply --------------------------------------------------------------

class _Stream:
    opened: list = []

    def __init__(self, rate):
        self.rate, self.blocks, self.ended = rate, [], ""
        _Stream.opened.append(self)

    def write(self, frames):
        self.blocks.append(len(frames))
        time.sleep(0.001)

    def stop(self):
        self.ended = "played out"

    def abort(self):
        self.ended = "cut"

    def close(self):
        pass


@pytest.fixture
def streams():
    _Stream.opened = []
    return _Stream.opened


def _piece():
    return base64.b64encode(_wav()).decode()


def test_a_reply_of_many_pieces_opens_the_speaker_once_and_fills_the_waits(streams):
    answers = {1: [{"wait": True, "audio": "", "last": False}, {"audio": _piece(), "last": False}],
               2: [{"audio": _piece(), "last": True}]}
    told = []

    def more(sid, part):
        time.sleep(0.05)
        return answers[part].pop(0)

    ears = Ears(lambda pcm: {"audio": _piece(), "more": "job", "live": True}, more=more, speaker=lambda: Speaker(_Stream),
                playing=lambda *a: told.append(a))
    ears.handle(b"\x00\x00")
    until = time.monotonic() + 3
    while len(told) < 4 and time.monotonic() < until:
        time.sleep(0.01)
    assert len(streams) == 1 and streams[0].ended == "played out"
    assert sum(streams[0].blocks) > 3 * 0.3 * 24000                    # three pieces, and quiet in between
    assert [(t[0], t[1]) for t in told] == [("job", 0), ("job", 1), ("job", 2), ("job", -1)]
    assert told[0][2] == pytest.approx(0.3, abs=0.01) and told[3][3] is False


def test_cutting_in_stops_the_stream_at_once(streams):
    long = base64.b64encode(_wav(20)).decode()
    told = []
    ears = Ears(lambda pcm: {"audio": long, "more": "job", "live": True}, more=lambda s, p: {"audio": "", "last": True},
                speaker=lambda: Speaker(_Stream), playing=lambda *a: told.append(a))
    t = threading.Thread(target=ears.handle, args=(b"\x00\x00",), daemon=True)
    t.start()
    while not ears._speaking.is_set():
        time.sleep(0.005)
    ears._stop_play.set()
    t.join(2)
    assert not t.is_alive() and streams[0].ended == "cut" and ears._paused is not None
    time.sleep(0.1)
    assert told[-1][1] == -1 and told[-1][3] is True


def test_one_lost_request_is_not_the_end_of_the_sentence(streams):
    calls = []

    def more(sid, part):
        calls.append(part)
        if len(calls) == 1:
            raise OSError("wifi")
        return {"audio": _piece(), "last": True}

    ears = Ears(lambda pcm: {"audio": _piece(), "more": "job", "live": True}, more=more, speaker=lambda: Speaker(_Stream))
    ears.handle(b"\x00\x00")
    assert calls == [1, 1] and sum(streams[0].blocks) > 2 * 0.3 * 24000


# --- the screen keeps pace -----------------------------------------------------------------------------------

def test_the_screen_shows_the_piece_being_heard_and_the_whole_reply_after():
    face = Face()
    talk = _talk([("write", REPLY, 0.0)], face=face)
    out = talk.hear_text("laptop", "Nova, how's the weather", live=True)
    _rest(talk, out)
    assert face.state()["said"] == ""                                   # nothing is shown before it is heard
    talk.playing({"id": out["more"], "part": 0, "secs": 1.2})
    s = face.state()
    assert s["mode"] == "speaking" and s["pace"]["now"] == "It's sunny today." and s["pace"]["past"] == "" and s["pace"]["secs"] == 1.2
    talk.playing({"id": out["more"], "part": 1, "secs": 2.0})
    s = face.state()
    assert s["pace"]["past"] == "It's sunny today." and REPLY not in s["said"]
    talk.playing({"id": out["more"], "part": -1, "secs": 0})
    s = face.state()
    assert s["said"] == REPLY and "pace" not in s and s["mode"] != "speaking" and s["ago"] == 0
    assert talk.playing({"id": "unknown", "part": 3, "secs": 1}) == {"ok": True}
    with pytest.raises(T.HubError):
        talk.playing({"part": 1})


def test_the_conversation_stays_open_from_the_end_of_the_voice():
    face = Face()
    talk = _talk([("write", REPLY, 0.0)], face=face)
    out = talk.hear_text("laptop", "Nova, how's the weather", live=True)
    _rest(talk, out)
    session = talk._session("device-laptop")
    until = time.monotonic() + 3
    while not session.convo_until and time.monotonic() < until:
        time.sleep(0.01)
    session.convo_until -= 40                                           # a long reply: most of the minute went on speaking it
    talk.playing({"id": out["more"], "part": -1, "secs": 0})
    assert session.convo_until - time.monotonic() > talk._open_s() - 1
