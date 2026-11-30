"""Which voice NOVA uses and how it says names (ADR 0042)."""
from __future__ import annotations

import json
import os
import sys

import pytest

from nova.hub import saying as S
from nova.hub.voice import HubVoice
from nova.security.tiers import Tier


def test_his_name_is_swapped_for_how_it_sounds_only_as_a_whole_word(tmp_path):
    s = S.Saying(tmp_path / "saying.json")
    assert s.say_as("Morning, Manav.") == "Morning, Mahnuv."
    assert s.say_as("Manav's lab, MANAV, manav") == "Mahnuv's lab, Mahnuv, Mahnuv"
    assert s.say_as("a humanavatar and Manavi") == "a humanavatar and Manavi"        # not inside other words
    assert s.say_as("") == "" and s.say_as("nothing to change") == "nothing to change"


def test_he_can_teach_and_unteach_a_word(tmp_path):
    s = S.Saying(tmp_path / "saying.json")
    s.learn("Priya", "pree-ya")
    assert s.say_as("Priya and Manav") == "preeya and Mahnuv"          # hyphens joined: the voice would stress each part
    assert S.Saying(tmp_path / "saying.json").say_as("priya") == "preeya"              # kept across a restart
    if sys.platform != "win32":
        assert oct(os.stat(tmp_path / "saying.json").st_mode & 0o777) == "0o600"
    assert s.unlearn("priya") and s.say_as("Priya") == "Priya"
    assert s.unlearn("Manav") and s.say_as("Manav") == "Manav"         # a built-in one can be switched off too
    assert not s.unlearn("nobody")
    s.learn("Manav", "maa-nav")
    assert s.say_as("Manav") == "maanav"                               # ... or changed
    for word, like in (("two words", "x"), ("ok", "<script>"), ("", "x"), ("Priya", "")):
        with pytest.raises(ValueError):
            s.learn(word, like)


@pytest.mark.parametrize("said,voice", [
    ("the British voice", ("bf_emma", "en-gb")), ("british woman", ("bf_emma", "en-gb")), ("British man", ("bm_george", "en-gb")),
    ("indian", ("hf_alpha", "en-us")), ("an Indian accent please", ("hf_alpha", "en-us")), ("indian man", ("hm_omega", "en-us")),
    ("second indian woman", ("hf_beta", "en-us")), ("american male", ("am_michael", "en-us")),
    ("your old voice", ("af_heart", "en-us")), ("hm_psi", ("hm_psi", "en-us")), ("bf_lily", ("bf_lily", "en-gb")),
    ("klingon", None), ("zf_xiaobei", None), ("", None), ("../../etc", None),
])
def test_voices_by_what_he_calls_them(said, voice):
    assert S.resolve_voice(said) == voice


def test_a_damaged_or_edited_file_is_not_trusted(tmp_path):
    path = tmp_path / "saying.json"
    path.write_text("{broken")
    assert S.Saying(path).voice() is None and S.Saying(path).say_as("Manav") == "Mahnuv"
    path.write_text(json.dumps({"voice": "../x", "lang": "en-us", "say_as": {"Priya": "pree ya", "bad word": "x", "ok": 5,
                                                                              "Tempe": "tem; rm -rf"}}))
    s = S.Saying(path)
    assert s.voice() is None and s.table() == {"manav": "Mahnuv", "priya": "pree ya"}
    path.write_text(json.dumps({"voice": "bf_emma", "lang": "klingon"}))
    assert S.Saying(path).voice() is None


class _Kokoro:
    def __init__(self):
        self.calls = []

    def create(self, text, voice, lang):
        self.calls.append((text, voice, lang))
        return [0.0] * 240, 24000


def _voice(tmp_path, **kw):
    saying = S.Saying(tmp_path / "saying.json")
    chosen = saying.voice() or ("bf_emma", S.lang_for("bf_emma"))
    v = HubVoice(voice=chosen[0], lang=chosen[1], say_as=saying.say_as, **kw)
    v._tts = _Kokoro()
    return saying, v


def test_the_voice_gets_the_sound_spelling_and_the_british_voice_reads_british(tmp_path):
    saying, v = _voice(tmp_path)
    assert v.speak("Hey Manav, you're free.").startswith(b"RIFF")
    assert v._tts.calls == [("Hey Mahnuv, you're free.", "bf_emma", "en-gb")]
    assert S.lang_for("af_heart") == "en-us" and S.lang_for("hf_alpha") == "en-us"


async def test_changing_the_voice_by_voice_takes_effect_at_once_and_is_kept(tmp_path):
    saying, v = _voice(tmp_path)
    skills = S.make_skills(saying, v)
    assert skills["change_voice"].tier is Tier.ACT and skills["say_like"].tier is Tier.ACT
    assert (await skills["change_voice"].handler(None, voice_name="the Indian man")).success
    v.speak("Hello.")
    assert v._tts.calls[-1] == ("Hello.", "hm_omega", "en-us")
    assert S.Saying(tmp_path / "saying.json").voice() == ("hm_omega", "en-us")        # after a restart too
    bad = await skills["change_voice"].handler(None, voice_name="a robot")
    assert not bad.success and "british woman" in bad.text and v.voice == "hm_omega"
    assert (await skills["say_like"].handler(None, word="Tempe", like="tem-pee")).success
    v.speak("It's sunny in Tempe.")
    assert v._tts.calls[-1][0] == "It's sunny in tempee."
    assert (await skills["say_like"].handler(None, word="Tempe")).text == "Okay, I'll say Tempe the way it's spelled."
    assert not (await skills["say_like"].handler(None, word="Tempe")).success


def test_a_broken_word_list_never_silences_nova(tmp_path):
    v = HubVoice(say_as=lambda text: 1 / 0)
    v._tts = _Kokoro()
    assert v.speak("Still talking.").startswith(b"RIFF") and v._tts.calls[0][0] == "Still talking."
