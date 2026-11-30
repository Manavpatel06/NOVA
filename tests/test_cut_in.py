"""Cutting in while NOVA speaks, and the voice starting sooner (ADR 0041)."""
from __future__ import annotations

import base64
import io
import threading
import time
import wave

import numpy as np
import pytest

from nova import ears as E
from nova.ears import RATE, EchoGuard, Ears
from nova.hub import talk as T
from nova.hub.conversation import is_stop


def _wav(seconds=1.0, level=0.2, rate=24000) -> bytes:
    t = np.arange(int(seconds * rate)) / rate
    pcm = (np.sin(2 * np.pi * 220 * t) * level * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _mic(level, ms=30):
    return np.full(int(RATE * ms / 1000), level, dtype=np.float32)


class _Vad:
    """Says "speech" for every frame at or above `speech_at`."""

    def __init__(self, speech_at=0.0):
        self.speech_at = speech_at

    def process(self, frame):
        return 1.0 if float(np.abs(frame).max()) >= self.speech_at else 0.0

    def reset(self):
        pass


# --- the echo guard -----------------------------------------------------------------

def _guard(speech_at=0.0):
    g = EchoGuard(_Vad(speech_at))
    g.begin(0.0)
    g.playing(E.piece_levels(_wav(60.0, level=0.2)), 0.0)        # NOVA at about -17 dB for a minute
    return g


def test_novas_own_voice_coming_back_never_counts_as_him():
    g = _guard()
    t = 0.0
    echo = 0.2 / np.sqrt(2) * 0.3                                 # the mic hears NOVA quite well
    while t < 8.0:
        assert g.frame(_mic(echo), t) is False, t                 # speech to the detector, but only as loud as the echo
        t += 0.03
    assert 0.25 < g.coupling < 0.35                               # and it learned how much comes back


def test_he_cuts_in_when_clearly_louder_than_the_echo_for_a_quarter_second():
    g = _guard()
    t = 0.0
    echo = 0.2 / np.sqrt(2) * 0.05
    while t < 3.0:
        g.frame(_mic(echo), t)
        t += 0.03
    fired = []
    for _ in range(12):
        fired.append(g.frame(_mic(echo * 6), t))                  # him, well above it
        t += 0.03
    assert fired.index(True) == 7                                 # 8 frames x 30 ms = 240 ms
    assert len(g.preroll()) * 30 <= EchoGuard.PREROLL_MS + 30 and len(g.preroll()) >= 8


def test_a_click_or_a_quiet_mumble_does_not_stop_nova():
    g = _guard()
    t = 0.0
    echo = 0.2 / np.sqrt(2) * 0.05
    while t < 3.0:
        g.frame(_mic(echo), t)
        t += 0.03
    for _ in range(40):                                           # three loud frames, then back to the echo: a click
        for level in (echo * 8,) * 3 + (echo,) * 5:
            assert g.frame(_mic(level), t) is False
            t += 0.03
    for _ in range(40):                                           # speech, but no louder than twice the echo
        assert g.frame(_mic(echo * 2), t) is False
        t += 0.03


def test_before_anything_is_learned_it_assumes_a_loud_echo():
    g = _guard()
    assert all(g.frame(_mic(0.05), 0.03 * i) is False for i in range(1, 15))    # -26 dB "speech" in the first half second
    quiet = _guard()
    assert any(quiet.frame(_mic(0.6), 0.03 * i) for i in range(1, 15))          # shouting still gets through


def test_a_mic_that_hears_nothing_of_nova_lets_any_speech_through():
    """His laptop, measured 2026-11-30: NOVA at -22 dB comes back at -88 dB."""
    g = _guard(speech_at=0.001)
    t = 0.0
    while t < 2.0:
        assert g.frame(_mic(4e-5), t) is False                    # the faint echo isn't speech to the detector
        t += 0.03
    assert g.coupling < 0.001
    fired = [g.frame(_mic(0.01), t + 0.03 * i) for i in range(10)]          # him at a quiet -40 dB
    assert True in fired


def test_a_false_alarm_raises_the_bar():
    g = _guard()
    t = 0.0
    echo = 0.2 / np.sqrt(2) * 0.05
    while t < 3.0:
        g.frame(_mic(echo), t)
        t += 0.03
    g.false_alarm()
    g.begin(t)
    assert not any(g.frame(_mic(echo * 5), t + 0.03 * i) for i in range(1, 15))  # 5x was enough before; not now
    assert any(g.frame(_mic(echo * 9), t + 1 + 0.03 * i) for i in range(1, 15))
    g.confirmed()                                                                # a real one eases it back
    assert g.strict == 1.0


# --- the ears: stop, take his sentence, carry on if it wasn't for NOVA ------------------

class _Player:
    """Plays "for" as long as the piece lasts, in 10 ms steps, unless stopped."""

    def __init__(self):
        self.played: list[tuple[int, bool]] = []     # (piece number, finished)
        self.started = threading.Event()

    def __call__(self, data, stop=None):
        n = data[0]
        self.started.set()
        for _ in range(60):
            if stop is not None and stop.wait(0.01):
                self.played.append((n, False))
                return False
        self.played.append((n, True))
        return True


class _Seg:
    def __init__(self):
        self.in_speech = False
        self.fed = 0
        self.give: np.ndarray | None = None

    def process(self, frame):
        self.fed += 1
        self.in_speech = True
        give, self.give = self.give, None
        if give is not None:
            self.in_speech = False
        return give

    def reset(self):
        self.in_speech = False


class _Guard:
    """An echo guard that fires when told to."""

    coupling = 0.0

    def __init__(self):
        self.fire = False
        self.alarms = 0
        self.right = 0

    def confirmed(self):
        self.right += 1

    def begin(self, now):
        pass

    def playing(self, levels, now):
        pass

    def frame(self, frame, now):
        return self.fire

    def preroll(self):
        return [_mic(0.1), _mic(0.1)]

    def false_alarm(self):
        self.alarms += 1


def _reply(n_pieces):
    return {"say": "x", "audio": base64.b64encode(bytes([0])).decode(), "more": "job", "parts": n_pieces - 1}


def _run(ears):
    stop = threading.Event()
    threading.Thread(target=ears._worker, args=(stop,), daemon=True).start()
    return stop


def _wait(cond, s=3.0):
    until = time.monotonic() + s
    while time.monotonic() < until:
        if cond():
            return True
        time.sleep(0.005)
    return False


def _setup(monkeypatch, answers, held=None):
    monkeypatch.setattr(E, "piece_levels", lambda data: np.ones(1, dtype=np.float32))
    player, guard, sent = _Player(), _Guard(), []

    def send(pcm, addressed=False, interrupt=False):
        sent.append((addressed, interrupt))
        return answers.pop(0)

    ears = Ears(send, play=player, guard=guard, held=held,
                more=lambda sid, part: {"audio": base64.b64encode(bytes([part + 1])).decode()})
    return ears, player, guard, sent, _run(ears)


def test_talking_over_nova_stops_it_and_his_sentence_goes_as_an_interruption(monkeypatch):
    ears, player, guard, sent, stop = _setup(monkeypatch, [_reply(3), {"say": "ok", "audio": base64.b64encode(bytes([9])).decode()}])
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert player.started.wait(3)
        ears.frame(_mic(0.0), seg)                    # NOVA is talking, he isn't
        assert ears._cut is None and seg.fed == 0
        guard.fire = True
        ears.frame(_mic(0.3), seg)                    # he talks over it
        assert ears._cut == "voice" and seg.fed == 2  # his first words (the pre-roll) are already in the segmenter
        assert _wait(lambda: player.played == [(0, False)])        # the voice stopped mid-piece
        guard.fire = False
        seg.give = np.zeros(1600, dtype=np.float32)   # ... and he finishes his sentence
        ears.frame(_mic(0.3), seg)
        assert _wait(lambda: sent == [(False, False), (False, True)])
        assert _wait(lambda: (9, True) in player.played)           # NOVA answers that instead
        assert [n for n, _ in player.played] == [0, 9]             # the rest of the old reply is never said
        assert guard.right == 1 and guard.alarms == 0
    finally:
        stop.set()


def test_if_it_was_not_for_nova_the_reply_carries_on_from_the_piece_it_was_cut_in(monkeypatch):
    ears, player, guard, sent, stop = _setup(monkeypatch, [_reply(2), {"ignored": True}])
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert player.started.wait(3)
        guard.fire = True
        ears.frame(_mic(0.3), seg)
        assert _wait(lambda: player.played == [(0, False)])
        guard.fire = False
        seg.give = np.zeros(1600, dtype=np.float32)
        ears.frame(_mic(0.3), seg)
        assert _wait(lambda: [n for n, done in player.played if done] == [0, 1])     # piece 0 again, then the rest
        assert guard.alarms == 1 and sent[1] == (False, True)
    finally:
        stop.set()


def test_a_noise_that_never_becomes_a_sentence_is_a_false_alarm(monkeypatch):
    ears, player, guard, sent, stop = _setup(monkeypatch, [_reply(1)])
    monkeypatch.setattr(E, "CUT_WAIT_S", 0.05)
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert player.started.wait(3)
        guard.fire = True
        ears.frame(_mic(0.3), seg)
        assert _wait(lambda: player.played == [(0, False)])
        guard.fire = False
        seg.reset()                                   # the segmenter found no sentence in it
        seg.process = lambda frame: None
        time.sleep(0.08)
        ears.frame(_mic(0.0), seg)
        assert _wait(lambda: player.played == [(0, False), (0, True)])   # NOVA says that piece again and finishes
        assert guard.alarms == 1 and len(sent) == 1                       # nothing was sent to the hub
    finally:
        stop.set()


def test_the_talk_key_stops_nova_and_takes_what_he_says(monkeypatch):
    held = {"down": False}
    ears, player, guard, sent, stop = _setup(monkeypatch, [_reply(2), {"say": "", "stopped": True}],
                                             held=lambda: held["down"])
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert player.started.wait(3)
        held["down"] = True
        ears.frame(_mic(0.3, 50), seg)                # the key goes down while NOVA talks
        assert ears._cut == "key" and _wait(lambda: player.played == [(0, False)])
        for _ in range(10):
            ears.frame(_mic(0.3, 50), seg)            # half a second of him
        held["down"] = False
        ears.frame(_mic(0.3, 50), seg)
        assert _wait(lambda: sent == [(False, False), (True, True)])     # addressed, and an interruption
        time.sleep(0.1)
        assert [n for n, done in player.played if done] == []            # "stopped": nothing more is said
        assert ears._paused is None and ears._cut is None
    finally:
        stop.set()


def test_a_tap_on_the_key_just_makes_nova_stop_talking(monkeypatch):
    held = {"down": False}
    ears, player, guard, sent, stop = _setup(monkeypatch, [_reply(2)], held=lambda: held["down"])
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert player.started.wait(3)
        held["down"] = True
        ears.frame(_mic(0.0, 50), seg)
        ears.frame(_mic(0.0, 50), seg)                # 50 ms held: a tap
        held["down"] = False
        ears.frame(_mic(0.0, 50), seg)
        assert _wait(lambda: player.played == [(0, False)])
        time.sleep(0.15)
        assert player.played == [(0, False)] and len(sent) == 1 and ears._cut is None and ears._paused is None
    finally:
        stop.set()


def test_with_cutting_in_switched_off_the_mic_is_ignored_while_nova_speaks(monkeypatch):
    monkeypatch.setattr(E, "piece_levels", lambda data: np.ones(1, dtype=np.float32))
    player, guard = _Player(), _Guard()
    guard.fire = True
    ears = Ears(lambda pcm: _reply(1), play=player, guard=guard, barge_in=False, more=lambda s, p: {"audio": ""})
    stop = _run(ears)
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert player.started.wait(3)
        ears.frame(_mic(0.3), seg)
        assert ears._cut is None and _wait(lambda: player.played == [(0, True)])
    finally:
        stop.set()


def test_a_player_that_cannot_stop_finishes_its_piece_then_gives_way(monkeypatch):
    monkeypatch.setattr(E, "piece_levels", lambda data: np.ones(1, dtype=np.float32))
    played = []
    answers = [_reply(3), {"say": "", "stopped": True}]
    ears = Ears(lambda pcm, a=False, i=False: answers.pop(0), play=lambda data: (time.sleep(0.2), played.append(data[0])),
                guard=_Guard(), more=lambda s, p: {"audio": base64.b64encode(bytes([p + 1])).decode()})
    ears._guard.fire = True
    stop = _run(ears)
    seg = _Seg()
    try:
        ears.feed(b"\x00\x00" * 100)
        assert _wait(ears._speaking.is_set)
        ears.frame(_mic(0.3), seg)
        assert _wait(lambda: played == [0]) and _wait(lambda: ears._paused is not None)
        assert played == [0]                           # pieces 1 and 2 were never started
    finally:
        stop.set()


# --- the hub's side -------------------------------------------------------------------

class _Voice:
    def __init__(self):
        self.spoken = []

    def missing(self):
        return []

    def ready(self):
        return True

    def warm_up(self):
        pass

    def transcribe_scored(self, pcm):
        return pcm.decode(), 0.0

    def speak(self, text):
        self.spoken.append(text)
        return b"RIFF" + text.encode()

    speak_later = speak


class _Assistant:
    def __init__(self, reply="Sure. It's sunny and seventy-two in Tempe right now. Tomorrow looks about the same, maybe a little cooler."):
        self.reply = reply
        self.heard = []
        from nova.config import Config

        self.config = Config()

    async def turn(self, text, channel):
        self.heard.append(text)
        return self.reply


def _talk(assistant=None, judge=None):
    talk = T.Talk(assistant or _Assistant(), _Voice(), None, judge)
    return talk


def _say(talk, words, **flags):
    return talk.hear({"device": "laptop", "audio": base64.b64encode(words.encode()).decode(), **flags})


class _Judge:
    def __init__(self, verdict):
        self.verdict = verdict
        self.asked = []

    def decide(self, heard, recent):
        self.asked.append(heard)
        return self.verdict


@pytest.mark.parametrize("said", ["stop", "Nova, stop", "okay, got it", "wait wait", "That's enough."])
def test_stop_said_over_nova_only_makes_it_quiet(said):
    assert is_stop(said)
    talk = _talk()
    assert _say(talk, "Nova, what's the weather")["say"].startswith("Sure.")
    out = _say(talk, said, interrupt=True)
    assert out == {"heard": said, "say": "", "stopped": True, "awaiting": False}
    assert talk.assistant.heard == ["what's the weather"]            # no new turn was started


def test_stop_words_mean_stop_only_when_said_over_nova():
    talk = _talk()
    _say(talk, "Nova, what's the weather")
    assert _say(talk, "Nova, stop")["say"].startswith("Sure.")       # not an interruption: an ordinary command
    assert talk.assistant.heard[-1] == "stop"


def test_a_sentence_said_over_nova_is_judged_like_the_rest_of_the_conversation():
    for_nova = _talk(judge=_Judge(True))
    _say(for_nova, "Nova, what's the weather")
    out = _say(for_nova, "no I meant in Phoenix", interrupt=True)
    assert out["say"].startswith("Sure.") and for_nova.assistant.heard[-1] == "no I meant in Phoenix"

    not_for_nova = _talk(judge=_Judge(False))
    _say(not_for_nova, "Nova, what's the weather")
    assert _say(not_for_nova, "I told him we'd leave around six", interrupt=True) == {"ignored": True}   # the device carries on


def test_cutting_in_counts_even_after_the_conversation_minute_ran_out():
    talk = _talk(judge=_Judge(True))
    _say(talk, "Nova, what's the weather")
    session = talk._session("device-laptop")
    session.convo_until = time.monotonic() - 1                       # a long reply: the minute is over
    assert _say(talk, "and on Friday", interrupt=True)["say"].startswith("Sure.")
    session.convo_until = time.monotonic() - 1
    assert _say(talk, "and on Friday") == {"ignored": True}          # without the interruption it would be nobody's


def test_novas_own_voice_heard_back_is_not_an_interruption():
    talk = _talk(judge=_Judge(True))
    _say(talk, "Nova, what's the weather")
    assert _say(talk, "it's sunny and seventy-two in Tempe right now", interrupt=True) == {"ignored": True}


def test_a_new_turn_stops_the_voice_being_made_for_the_old_reply():
    talk = _talk()
    out = _say(talk, "Nova, what's the weather")
    assert out["parts"] >= 1
    job = talk._speech[out["more"]]
    _say(talk, "stop", interrupt=True)
    assert job["cancelled"] is True
    t0 = time.monotonic()
    got = talk.more({"id": out["more"], "part": out["parts"] - 1})
    assert got["last"] is True and time.monotonic() - t0 < 2       # made already, or never: no waiting either way


# --- the voice starts sooner ------------------------------------------------------------

def test_the_first_piece_is_one_short_clause_and_later_pieces_grow():
    reply = ("Here's one: I told my laptop a joke about UDP, but I'm not sure it was listening. "
             "Want another one, or shall we get back to your 3:55 call?")
    assert T.split_speech(reply) == ["Here's one:", "I told my laptop a joke about UDP,", "but I'm not sure it was listening.",
                                     "Want another one, or shall we get back to your 3:55 call?"]
    long = ("Nothing on your calendar tomorrow. The 575 homework's due, though, and you said you'd call the bank, "
            "so maybe do that first thing. After lunch you're free, which is rare for a Tuesday. "
            "If you want I can block two hours for the lab report.")
    sizes = [len(p) for p in T.split_speech(long)]
    assert sizes[0] <= T.GROW[0] + T.TAIL_MAX + 1 and all(n <= T.PIECE_MAX + T.TAIL_MAX + 1 for n in sizes)
    assert " ".join(T.split_speech(long)) == long


@pytest.mark.parametrize("text,pieces", [
    ("It's 9:54 AM.", ["It's 9:54 AM."]),
    ("Yes. Done.", ["Yes. Done."]),                                              # too short to stand alone
    ("Sure, it's sunny and 72 in Tempe.", ["Sure, it's sunny and 72 in Tempe."]),
    ("You have class at 9 a.m. on Friday with Dr. Rao, in the lab.", ["You have class at 9 a.m. on Friday with Dr. Rao, in the lab."]),
    ("Canvas does show the homework due tomorrow, though.", ["Canvas does show the homework due tomorrow, though."]),
    ("That's 1,250 dollars.", ["That's 1,250 dollars."]),
    ("", [""]),
])
def test_pieces_break_only_where_a_person_would_pause(text, pieces):
    assert T.split_speech(text) == pieces


def test_every_piece_but_the_last_is_final_while_claude_is_still_writing():
    reply = ("Okay, so a vaccine shows your body a harmless piece of a germ. Your immune system practises on it, "
             "and it keeps memory cells afterwards - so the real thing gets hit fast. That's the whole trick, honestly.")
    final = T.split_speech(reply)
    for n in range(1, len(reply)):
        early = T.split_speech(reply[:n])[:-1]
        assert final[: len(early)] == early, reply[:n]


def test_the_voice_for_the_first_clause_is_made_before_claude_finishes():
    voice = _Voice()
    pre = T._Prespeak(voice)
    pre.feed("Nothing on your calendar tomorrow.")
    assert voice.spoken == []                                        # the sentence may still grow
    pre.feed("Nothing on your calendar tomorrow. The 575 homework's")
    assert pre.take("Nothing on your calendar tomorrow.") == b"RIFFNothing on your calendar tomorrow."
    assert voice.spoken == ["Nothing on your calendar tomorrow."]


def test_the_words_go_on_the_face_when_the_sound_is_ready():
    order = []

    class Face:
        def listening(self, who):
            pass

        def thinking(self, who, words):
            pass

        def speaking(self, words):
            order.append("face")

    class Voice(_Voice):
        def speak(self, text):
            order.append("voice")
            return super().speak(text)

    talk = T.Talk(_Assistant("It's half past nine."), Voice(), Face(), None)
    _say(talk, "Nova, what time is it")
    assert order == ["voice", "face"]


def test_a_long_opening_with_no_comma_is_cut_once_where_a_person_could_pause():
    reply = "Your calendar is clear tomorrow on both your personal and school accounts. Canvas has one thing due."
    pieces = T.split_speech(reply)
    assert pieces[:2] == ["Your calendar is clear tomorrow", "on both your personal and school accounts."]
    assert " ".join(pieces) == reply
    assert T.voiced(pieces[0], last=False) == "Your calendar is clear tomorrow,"        # said as something that carries on
    assert T.voiced(pieces[1], last=False) == pieces[1] and T.voiced("Done", last=True) == "Done"
    # not when the cut would leave a few words, and never after the opening clause
    assert T.split_speech("I couldn't find anything called quarterly report anywhere on the laptop.") == \
        ["I couldn't find anything called quarterly report anywhere on the laptop."]
    later = T.split_speech("Okay. Your calendar is clear tomorrow on both your personal and school accounts.")
    assert later == ["Okay. Your calendar is clear tomorrow on both your personal and school accounts."]


def test_the_cut_opening_is_voiced_with_its_comma_whichever_way_it_is_made():
    reply = "Your calendar is clear tomorrow on both your personal and school accounts. Canvas has one thing due."
    voice = _Voice()
    pre = T._Prespeak(voice)
    pre.feed(reply)
    assert pre.take("Your calendar is clear tomorrow") is not None
    assert voice.spoken[0] == "Your calendar is clear tomorrow,"
    talk = _talk(_Assistant(reply))
    _say(talk, "Nova, what's tomorrow like")
    assert talk.voice.spoken[0] == "Your calendar is clear tomorrow,"


def test_a_run_of_short_clauses_is_still_cut_into_pieces():
    reply = ", ".join(["one", "two", "three"] * 30) + "."
    assert max(len(p) for p in T.split_speech(reply)) <= T.PIECE_MAX + T.TAIL_MAX + 1
