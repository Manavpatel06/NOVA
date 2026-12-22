"""NOVA picks up lasting facts from what he says (ADR 0050).

The brain was asked to do this on the side and hardly ever did: one fact in three weeks. So after
a turn, when his sentence is about himself, a small separate question goes to Claude: "is there
something lasting in this?" Only his own sentence is sent (never a reply, an email or a page), at
least 60% of the fact's words must be his, sensitive subjects are left out, and the store refuses
anything like a password. He sees and removes them with "what do you know about me" and "forget".
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("hub.learn")

_ME = re.compile(r"(?i)\b(?:i|i'm|i've|my|mine|me|we|our)\b")
_ASKING = re.compile(r"(?i)^\s*(?:what|when|where|who|why|how|can|could|would|will|is|are|do|does|did|should|open|close|play|stop|set|turn|"
                     r"remind|add|show|read|tell|find|search|go|send|draft|reply|brief|start|focus)\b")
_PRIVATE = re.compile(r"(?i)\b(?:password|passcode|pin|ssn|account number|card|salary|debt|loan|rent|bank|visa|immigration|citizen\w*|"
                      r"diagnos\w*|therap\w*|depress\w*|anxi\w*|medic\w*|pills?|doctor|disease|illness|surgery|pregnan\w*|relig\w*|pray\w*|"
                      r"church|temple|mosque|caste|vot(?:e|ed|ing)|democrat|republican|gay|lesbian|sex\w*|drunk|drugs?|arrest\w*|police)\b")
PROMPT = ("Manav said one sentence to his assistant. If it states something about him that will still be true and useful in a "
          "month (a preference, a person in his life, a place, a routine, a project, how he likes things done), reply with JSON "
          '{"fact": "<one short third-person sentence starting with Manav, in his own words>"}. For a request, a question, '
          "something happening today, a guess, a mood, or anything about health, money, religion, politics, legal matters, "
          'passwords or another person\'s private life, reply {"fact": ""}. Reply with the JSON only.')


def worth_asking(said: str) -> bool:
    words = (said or "").split()
    return 5 <= len(words) <= 80 and bool(_ME.search(said)) and not _ASKING.match(said) and not _PRIVATE.search(said)


def learn(said: str, *, ask: Callable[[str, str], str], store: Any) -> str | None:
    """The fact that was kept, or None. `ask(system, text)` returns Claude's reply."""
    from nova.security.ownwords import share_said

    if not worth_asking(said):
        return None
    raw = ask(PROMPT, said)
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        fact = json.loads(m.group(0)).get("fact") if m else ""
    except (ValueError, AttributeError):
        return None
    fact = " ".join(str(fact or "").split())[:200]
    if not fact.lower().startswith("manav") or _PRIVATE.search(fact) or share_said({"fact": fact}, said) < 0.6:
        return None
    try:
        store.remember(fact, source="heard")
    except ValueError:
        return None
    return fact
