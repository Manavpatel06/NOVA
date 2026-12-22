"""Did Manav's own sentence ask for this? (ADR 0042)

After NOVA has read outside text (an email, a calendar entry, a web page) every action its
brain proposes needs "Nova, confirm" for the next few sentences, because that text could be
steering it (CLAUDE.md, security rule 2). That made NOVA ask before every reminder, task
and remembered fact for most of the day.

For a few small, undoable actions (a skill declares `own_words`), the question is now
narrower: did the sentence Manav just said ask for exactly this? Two ways to tell:

  * the words NOVA wants to store are his words: most of the fact, task or reminder (60%)
    appears in what he said;
  * or he asked for that kind of thing by name (a cue word: "remind", "timer", "list",
    "log") and at least a third of the words are his.

Then it is his own action and runs without a question. Anything else NOVA's brain proposes
after outside text still needs "Nova, confirm", exactly as before: an email that says
"remember that..." or "add a task..." fails both, because the words are the email's, not
his. So does "remind me about that" when "that" is an email: the reminder's words would
come from the email, and NOVA asks.
"""
from __future__ import annotations

import re
from typing import Any

_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")
#: words that say nothing about whose idea something was
STOP = frozenset("""a an the to of in on at for and or but so my me i i'm i've i'd we our you your he she his her
him it its they them their this that these those is are was were be been am do does did have has had will would
can could should shall may might must not no yes with by from about as if then than there here just also very
really please nova manav manav's mr ms am pm today tomorrow tonight morning afternoon evening night o'clock
minute minutes hour hours day days week weeks month months next every one two three four five six seven eight nine
ten eleven twelve half quarter past""".split())


def words(text: str) -> list[str]:
    return [w[:-2] if w.endswith("'s") else w for w in _WORD.findall((text or "").lower().replace("’", "'"))]


def _same(a: str, b: str) -> bool:
    """The same word allowing for an ending: prefer/prefers, name/named, peanut/peanuts."""
    if a == b:
        return True
    short = min(len(a), len(b))
    if short < 4:
        return False
    return a[: min(5, short)] == b[: min(5, short)]


def share_said(params: dict[str, Any], said: str) -> float:
    """How much of what the action would store or do is in what he said: 0.0 to 1.0."""
    heard = set(words(said))
    mine = [w for v in params.values() for w in words(str(v)) if w not in STOP and not w.isdigit()]
    if not mine:
        return 1.0      # only a time, a number or small words: nothing an outsider could have written
    return sum(1 for w in mine if any(_same(w, h) for h in heard)) / len(mine)


def his_own(spec: Any, params: dict[str, Any], said: str) -> bool:
    """True when the sentence Manav just said asked for this call to `spec`."""
    rule = getattr(spec, "own_words", None)
    if rule is None or not (said or "").strip():
        return False
    heard = set(words(said))
    if rule.cue_needed and not heard & rule.cues:
        return False
    for param, cues in rule.needs:               # "call me then", "it's urgent": only if he said so
        if str(params.get(param, "")).strip().lower() in ("yes", "true", "1") and not (heard & cues):
            return False
    # he asked for this kind of thing by name: a third of the words being his is enough ("add milk
    # to my list" -> "Buy milk"); otherwise most of them must be
    return share_said(params, said) >= (rule.cue_share if heard & rule.cues else rule.share)
