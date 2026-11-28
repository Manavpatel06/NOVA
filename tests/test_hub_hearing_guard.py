"""NOVA picks up random things (2026-11-27): unsure hearing, its own echo, and
a record of what it acted on and why (ADR 0035)."""
from __future__ import annotations

import base64

import numpy as np

from nova.config import Config
from nova.hub.talk import MIN_CONFIDENCE, Talk
from nova.hub.voice import _parrots


class _Echo:
    config = Config()

    def __init__(self):
        self.turns = []

    async def turn(self, text, channel):
        self.turns.append(text)
        return "NOVA here. I'm still here if you need anything."

    async def warm_up(self):
        pass


class _Voice:
    def __init__(self, text, confidence):
        self.text, self.confidence = text, confidence

    def ready(self):
        return True

    def transcribe(self, pcm):
        return self.text

    def transcribe_scored(self, pcm):
        return self.text, self.confidence

    def speak(self, text):
        return b"RIFF"


AUDIO = base64.b64encode((np.ones(16000, dtype="<i2") * 500).tobytes()).decode()


def test_unsure_hearing_is_dropped_even_with_novas_name():
    a = _Echo()
    talk = Talk(a, _Voice("Nova, what's up", MIN_CONFIDENCE - 0.2), None)
    assert talk.hear({"device": "laptop", "audio": AUDIO, "speak": False}) == {"ignored": True}
    assert a.turns == [] and list(talk.heard_log) == []


def test_sure_hearing_is_acted_on_and_logged_with_why():
    a = _Echo()
    talk = Talk(a, _Voice("Nova, what's up", -0.2), None)
    out = talk.hear({"device": "laptop", "audio": AUDIO, "speak": False})
    assert a.turns == ["what's up"] and out["say"].startswith("NOVA here")
    (entry,) = talk.heard_log
    assert entry["why"] == "said 'Nova'" and entry["heard"] == "Nova, what's up" and entry["confidence"] == -0.2


def test_novas_own_voice_coming_back_is_ignored():
    a = _Echo()
    talk = Talk(a, None, None)
    talk.hear_text("laptop", "Nova, hello", want_audio=False)
    # the laptop mic catches the tail of NOVA's reply -- which even starts with its name
    assert talk.hear_text("hub", "NOVA here.", want_audio=False) == {"ignored": True}
    assert talk.hear_text("laptop", "still here if you need anything", want_audio=False) == {"ignored": True}
    assert a.turns == ["hello"]


def test_manav_repeating_a_word_nova_said_is_still_heard():
    a = _Echo()
    talk = Talk(a, None, None)
    talk.hear_text("laptop", "Nova, hello", want_audio=False)
    out = talk.hear_text("laptop", "Nova, open Spotify", want_audio=False)
    assert a.turns == ["hello", "open Spotify"] and out["say"]


def test_ignored_speech_never_reaches_the_log():
    talk = Talk(_Echo(), None, None)
    talk.hear_text("laptop", "so anyway I told him the password", want_audio=False)
    assert list(talk.heard_log) == []


def test_the_word_list_read_back_is_not_speech():
    prompt = "Words: Nova, Manav, Tempe, ASU, Canvas, Gmail."
    assert _parrots("Canvas, Tempe, Canvas, Canvas, Canvas.", prompt)
    assert _parrots("okay okay okay okay", prompt)
    assert not _parrots("Nova, what's due on Canvas", prompt)
    assert not _parrots("Nova, open Canvas.", prompt)


def test_the_heard_route_is_owner_only_and_returns_the_log(tmp_path):
    from nova.hub.service import HubService

    class _M:
        model = "m"

    talk = Talk(_Echo(), None, None)
    talk.hear_text("laptop", "Nova, hello", want_audio=False)
    svc = HubService(model=_M(), data_dir=tmp_path, talk=talk)
    assert svc.call("/v1/heard", {})["heard"][0]["heard"] == "Nova, hello"
