"""How NOVA sounds (ADR 0042): which voice, and words it must say a certain way.

The Kokoro voice reads English with American spelling rules, so "Manav" came out as
"MAN-av" (measured: /mænæv/; it should be /mɑːnəv/). A different voice does not fix that:
the voice changes the accent and tone, the sounds still come from the spelling. So there
are two separate things here:

  * say-as: a word is swapped for a spelling that produces the right sounds, only on its way
    to the voice (the face, the journal and memory keep the real spelling). "Manav" ->
    "Mahnuv" is built in; "Nova, say Priya like pree-ya" adds more.
  * the voice: "Nova, use the Indian voice". Kokoro's Hindi voices reading English give an
    Indian accent; the American and British ones are there too.

Both are kept in data/saying.json on the hub and take effect at once.

A third thing lives here since ADR 0046: whether reminders and finished loops (the morning
briefing) are also said out loud on the laptop. Off until he asks ("Nova, say my reminders
out loud"): a laptop that speaks by itself in a lecture hall is not a favour.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from nova.security.tiers import Tier

#: what he can ask for -> (Kokoro voice, the language its sounds are worked out in)
VOICES: dict[str, tuple[str, str]] = {
    "american woman": ("af_heart", "en-us"),
    "american man": ("am_michael", "en-us"),
    "british woman": ("bf_emma", "en-gb"),
    "british man": ("bm_george", "en-gb"),
    "indian woman": ("hf_alpha", "en-us"),
    "second indian woman": ("hf_beta", "en-us"),
    "indian man": ("hm_omega", "en-us"),
    "second indian man": ("hm_psi", "en-us"),
}
VOICE_RE = re.compile(r"[a-z]{2}_[a-z]{2,20}")
LANGS = ("en-us", "en-gb")
#: built in; his own additions (and changes to these) live in data/saying.json
SAY_AS = {"manav": "Mahnuv"}
WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]{1,39}")
LIKE_RE = re.compile(r"[A-Za-z][A-Za-z' \-]{1,59}")
MAX_WORDS = 200


def lang_for(voice: str) -> str:
    """The language a Kokoro voice's sounds are worked out in: British voices read British English."""
    return "en-gb" if (voice or "").startswith("b") else "en-us"


def resolve_voice(said: str) -> tuple[str, str] | None:
    """A voice by what he calls it ("indian", "the British man", "hf_beta")."""
    s = " ".join(re.sub(r"[^a-z0-9_ ]+", " ", (said or "").lower()).split())
    s = re.sub(r"\b(the|a|an|voice|accent|one|please|your|use|switch|to|try)\b", " ", s)
    s = " ".join(s.replace("female", "woman").replace("male", "man").replace("girl", "woman").replace("guy", "man").split())
    if VOICE_RE.fullmatch(s) and s[0] in "abh" and s[1] in "fm":
        return s, lang_for(s)
    for alias, target in (("old", "american woman"), ("original", "american woman"), ("default", "american woman"),
                          ("first", "american woman"), ("normal", "american woman")):
        if s == alias:
            return VOICES[target]
    if s in VOICES:
        return VOICES[s]
    for name, voice in VOICES.items():             # "indian" -> the first Indian voice
        if s and all(w in name.split() for w in s.split()) and not name.startswith("second"):
            return voice
    return None


class Saying:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._cache: dict[str, Any] | None = None
        self._pattern: re.Pattern[str] | None = None

    def _load(self) -> dict[str, Any]:
        if self._cache is None:
            data: Any = {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            data = data if isinstance(data, dict) else {}
            words = {str(k).lower(): str(v) for k, v in (data.get("say_as") or {}).items()
                     if isinstance(k, str) and WORD_RE.fullmatch(k) and isinstance(v, str) and (v == "" or LIKE_RE.fullmatch(v))} \
                if isinstance(data.get("say_as"), dict) else {}
            voice, lang = data.get("voice"), data.get("lang")
            ok = isinstance(voice, str) and VOICE_RE.fullmatch(voice) and lang in LANGS
            self._cache = {"voice": voice if ok else None, "lang": lang if ok else None,
                           "say_as": dict(list(words.items())[:MAX_WORDS]), "aloud": data.get("aloud") is True}
        return self._cache

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in data.items() if v}, f, indent=1)
        self._cache, self._pattern = None, None

    # --- the voice --------------------------------------------------------------------

    def voice(self) -> tuple[str, str] | None:
        """(voice, language) he chose, or None for the configured one."""
        d = self._load()
        return (d["voice"], d["lang"]) if d["voice"] else None

    def set_voice(self, voice: str, lang: str) -> None:
        with self._lock:
            self._save({**self._load(), "voice": voice, "lang": lang})

    # --- reminders and loops out loud ----------------------------------------------------

    def aloud(self) -> bool:
        return self._load()["aloud"]

    def set_aloud(self, on: bool) -> None:
        with self._lock:
            self._save({**self._load(), "aloud": bool(on)})

    # --- say-as -------------------------------------------------------------------------

    def table(self) -> dict[str, str]:
        mine = self._load()["say_as"]
        return {k: v for k, v in {**SAY_AS, **mine}.items() if v}      # "" in his file switches a built-in one off

    def learn(self, word: str, like: str) -> None:
        # "mah-nuv" is how people write a sound, but the voice stresses each hyphenated part: join them
        word, like = (word or "").strip(), " ".join((like or "").replace("-", "").split())
        if not WORD_RE.fullmatch(word):
            raise ValueError("I need one word, in letters")
        if not LIKE_RE.fullmatch(like):
            raise ValueError("spell how it sounds in plain letters, like mah-nuv")
        with self._lock:
            d = self._load()
            if len(d["say_as"]) >= MAX_WORDS and word.lower() not in d["say_as"]:
                raise ValueError("that's as many as I keep")
            self._save({**d, "say_as": {**d["say_as"], word.lower(): like}})

    def unlearn(self, word: str) -> bool:
        key = (word or "").strip().lower()
        with self._lock:
            d = self._load()
            if key not in self.table():
                return False
            words = dict(d["say_as"])
            if key in SAY_AS:
                words[key] = ""           # switch the built-in one off
            else:
                words.pop(key, None)
            self._save({**d, "say_as": words})
        return True

    def say_as(self, text: str) -> str:
        """`text` as it goes to the voice: each known word swapped for how it sounds."""
        table = self.table()
        if not table or not text:
            return text
        if self._pattern is None:
            self._pattern = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted(map(re.escape, table), key=len, reverse=True))
                                       + r")(?![A-Za-z])", re.I)
        return self._pattern.sub(lambda m: table.get(m.group(1).lower(), m.group(1)), text)


def make_skills(saying: Saying, voice: Any) -> dict[str, Any]:
    """`voice`: the hub's HubVoice (its .voice and .lang are switched at once)."""
    from nova.skills.registry import Reply, SkillSpec

    async def change_voice(ctx, voice_name: str):
        picked = resolve_voice(voice_name)
        if picked is None:
            return Reply(text="I have these voices: " + ", ".join(VOICES) + ".", success=False)
        saying.set_voice(*picked)
        voice.voice, voice.lang = picked
        return Reply(text="Okay, this is how I sound now.")

    async def say_like(ctx, word: str, like: str = ""):
        if not like.strip():
            if saying.unlearn(word):
                return Reply(text=f"Okay, I'll say {word} the way it's spelled.")
            return Reply(text=f"I don't have a special way of saying {word}.", success=False)
        try:
            saying.learn(word, like)
        except ValueError as exc:
            return Reply(text=f"I couldn't learn that: {exc}.", success=False)
        return Reply(text=f"Got it: {word}.")

    async def speak_alerts(ctx, on: str = "yes"):
        yes = str(on).strip().lower() not in ("no", "false", "off", "stop", "0")
        saying.set_aloud(yes)
        return Reply(text="Okay. When the laptop is on, I'll say reminders and a finished briefing out loud there "
                          "as well as sending them to your phone." if yes
                     else "Okay, reminders go to your phone only.")

    return {
        "speak_alerts": SkillSpec(
            name="speak_alerts", tier=Tier.ACT,
            examples=("say my reminders out loud", "tell me reminders on the laptop too", "stop saying reminders out loud"),
            description="Whether NOVA also says reminders, timers and a finished morning briefing out loud on the "
                        "laptop (they always go to his phone). Parameter: on (str: 'yes' or 'no').",
            trusts_input=False, handler=speak_alerts, confirm_phrase="change whether I say reminders out loud ({on})"),
        "change_voice": SkillSpec(
            name="change_voice", tier=Tier.ACT,
            examples=("use the indian voice", "switch to a british accent", "go back to your old voice", "try the indian man voice"),
            description="Change the voice NOVA speaks with. Parameter: voice_name (str), one of: " + ", ".join(VOICES)
                        + "; 'old' goes back to the original. An accent he names ('Indian', 'British') is enough.",
            trusts_input=False, handler=change_voice, confirm_phrase="change my voice to {voice_name}"),
        "say_like": SkillSpec(
            name="say_like", tier=Tier.ACT,
            examples=("say my name like mah-nuv", "you're saying Priya wrong, it's pree-ya", "pronounce Tempe as tem-pee"),
            description="Teach NOVA how to pronounce a word or name it says wrong. Parameters: word (str, as it is "
                        "spelled), like (str, how it sounds written in plain letters with hyphens, e.g. 'mah-nuv'; "
                        "leave empty to go back to the spelling).",
            trusts_input=False, handler=say_like, confirm_phrase="say {word} like {like}"),
    }
