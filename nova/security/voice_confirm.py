"""Approve actions by voice (Manav, 2026-10-15).

When an action needs approval, NOVA says what it is about to do and listens
for the next sentence:

* an ordinary approval ("Should I open Notepad?") -> a plain "yes", "yeah",
  "sure", "do it", "go ahead" approves. Anything else is a no.
* a serious action (sending, buying, deleting, signing in, shutting down) -> NOVA
  says what to answer: "Say 'send it'". Those words, or "confirm", approve
  (ADR 0049; "Nova, confirm" still works). A plain "yes" is asked about once more
  ("Really send it?"): one stray "yes" from the room must not send something.

The answer must be SHORT and contain nothing but approval words, so "yes,
but open Chrome instead" or "no wait" is a decline, never a guess. No answer
within the time limit is a timeout (audited separately from a decline).

When voice can't be used (mic muted from the window, no speech detector)
the request goes to the fallback channel (the Yes/No dialog) unchanged.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from nova.brain.address import strip_address
from nova.log import get_logger
from nova.security.ladder import ConfirmTimeout
from nova.security.tiers import Tier

if TYPE_CHECKING:
    from nova.skills.registry import SkillSpec

_log = get_logger("security.voice_confirm")

#: ask(prompt) -> what was said (str), None for no answer in time, or
#: VOICE_UNAVAILABLE when the mic can't be used right now.
Ask = Callable[[str], Awaitable["str | None | object"]]
VOICE_UNAVAILABLE = object()

_YES = {
    "yes", "yeah", "yep", "yup", "yes please", "sure", "ok", "okay", "do it", "go ahead",
    "yes do it", "yes go ahead", "go for it", "please do", "absolutely", "of course",
    "confirm", "confirmed", "yes confirm", "sure go ahead", "ok do it", "okay do it", "affirmative",
}
_WORD = re.compile(r"[a-z']+")


def _norm(text: str) -> str:
    return " ".join(_WORD.findall((text or "").lower()))


def describe(skill: "SkillSpec", params: dict[str, Any]) -> str:
    """What NOVA says it is about to do: the skill's confirm_phrase filled
    with params, else its name plus the param values."""
    phrase = getattr(skill, "confirm_phrase", None)
    params = {k: _cap(str(v)) for k, v in params.items()}
    if phrase:
        try:
            return phrase.format(**params)
        except (KeyError, IndexError, ValueError):
            pass
    words = skill.name.replace("_", " ")
    values = " ".join(str(v) for v in params.values() if str(v).strip())
    return f"{words} {values}".strip()


def _cap(text: str, limit: int = 60) -> str:
    """Model- or speech-supplied values are read aloud in the question; keep
    them short so they can't become a speech of their own."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


#: what he is asked to say for a serious action, found in the description of it. First match wins.
_SAYS = (
    ("build", r"start building"),
    ("send", r"send|e-?mail|repl(?:y|ies)|forward|press enter in .{0,60}(?:message|chat)"), ("post", r"post|publish|tweet|comment"), ("buy", r"buy|purchase"),
    ("pay", r"pay|donate|transfer"), ("order", r"order|check ?out"), ("book", r"book|reserve"),
    ("delete", r"delete|recycle bin|erase|trash|remove"), ("submit", r"submit|apply"), ("install", r"install|upgrade|update"),
    ("shut down", r"shut ?down|turn off the (?:computer|laptop)"), ("restart", r"restart|reboot"), ("sign out", r"sign out|log ?out"),
    ("sleep", r"sleep"), ("sign in", r"sign ?in|log ?in"), ("save", r"save"),
)
_PLAIN = frozenset({"shut down", "restart", "sign out", "sleep", "sign in"})


def words_for(what: str) -> str:
    """"click Send in brave" -> "send it": the answer that means yes to exactly this."""
    for verb, pat in _SAYS:
        if re.search(rf"\b(?:{pat})\b", what or "", re.I):
            return verb if verb in _PLAIN else f"{verb} it"
    return "confirm"


def approves(answer: str, say: str, names: "list[str] | tuple[str, ...]" = ("nova",)) -> "bool | None":
    """For a serious action: True (he said the words), None (a bare yes: ask once more), False."""
    if not answer:
        return False
    command = strip_address(answer, names)
    text = _norm(command if command is not None else answer)
    text = re.sub(r"^(?:yes|yeah|yep|yup|sure|okay|ok|please|go ahead and|just)\s+(?=\S)|\s+(?:please|now|then)$", "", text)
    text = re.sub(r"^(?:yes|yeah|sure|okay|ok|please)\s+(?=\S)", "", text)
    good = {say, say.removesuffix(" it"), "confirm", "confirmed", "confirm it", "i confirm"}
    if say in _PLAIN:
        first, _, rest = say.partition(" ")
        good |= {f"{first} it {rest}".strip(), f"{say} it"}
    if text in good:
        return True
    return None if text in _YES else False


def is_risky(skill: "SkillSpec") -> bool:
    return skill.tier is Tier.CONFIRM


def decide(answer: str, *, risky: bool, names: list[str] | tuple[str, ...] = ("nova",)) -> bool:
    """True only for an unambiguous approval (see module docstring)."""
    if not answer:
        return False
    if risky:
        return approves(answer, "confirm", names) is True
    command = strip_address(answer, names)
    text = _norm(command if command is not None else answer)
    return text in _YES


class VoiceConfirmChannel:
    """ConfirmChannel that asks out loud and listens for the answer."""

    def __init__(self, ask: Ask, *, fallback=None, names_provider: Callable[[], list[str]] | None = None,
                 strict_provider: Callable[[], bool] | None = None,
                 on_ask: Callable[["dict[str, str] | None"], None] | None = None) -> None:
        self._ask = ask
        self._on_ask = on_ask          # the hub's screen shows the question (None: it was answered)
        self.said = ""                 # his last answer, so "make it seven" isn't lost as a plain no
        # True while the action was proposed after web/outside content entered
        # the conversation: then even an ordinary action needs "Nova, confirm".
        self._strict = strict_provider or (lambda: False)
        self._fallback = fallback
        self._names = names_provider or (lambda: ["nova"])

    async def request(self, skill: "SkillSpec", params: dict[str, Any]) -> bool:
        risky = is_risky(skill) or bool(self._strict())
        what = describe(skill, params)
        self.said = ""
        say = words_for(what) if risky else "yes"
        about = " ".join(str(params.get("about") or "").split())[:300]    # the message itself, not only the button
        prompt = f"Should I {what}?" + (f" It says: {about}." if about else "")
        if risky:
            prompt += f" Say '{say}' to go ahead" + (", or tell me what to change." if about else ".")
        if self._on_ask is not None:
            self._on_ask({"what": what, "about": about, "say": say})
        try:
            answer = await self._ask(prompt)
            if risky and isinstance(answer, str) and approves(answer, say, self._names()) is None:
                again = await self._ask(f"Really {what}?")          # two clear yeses are not a stray one
                answer = "confirm" if isinstance(again, str) and (decide(again, risky=False, names=self._names())
                                                                  or approves(again, say, self._names())) else again
        finally:
            if self._on_ask is not None:
                self._on_ask(None)
        if answer is VOICE_UNAVAILABLE:
            if self._fallback is None:
                raise ConfirmTimeout("voice confirmation unavailable and no fallback channel")
            _log.info("Voice confirm unavailable (mic off); asking with the dialog instead")
            return await self._fallback.request(skill, params)
        if answer is None:
            _log.info("Voice confirm for %s: no answer in time", skill.name)
            raise ConfirmTimeout(f"no spoken answer for '{skill.name}'")
        self.said = str(answer)
        approved = approves(str(answer), say, self._names()) is True if risky else decide(str(answer), risky=False, names=self._names())
        _log.info("Voice confirm for %s (%s): %s", skill.name, "risky" if risky else "normal",
                  "approved" if approved else "declined")
        return approved
