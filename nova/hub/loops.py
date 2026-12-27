"""Background loops (route step 3, ADR 0039): things NOVA does by itself on a
schedule -- the morning briefing first.

"The products don't make the agent, the loops do." A loop is a time, the days
it runs, and what to prepare, in one small JSON file (data/loops.json) that
Manav can also change by voice ("Nova, every weekday at 6 pm tell me what's
left on my list").

When a loop is due NOVA runs one ordinary turn of its own brain with that
request, with one difference: **only read-only skills really run** (calendar,
Canvas, searching mail, weather, the task list). Anything that would change
something is written down instead of done, exactly like the command check's
dry run. A loop gathers and prepares; it never acts for him.

What it prepared stays on the hub (data/loop_results.json, 0600). The iPhone
alert says only that it is ready -- no subjects, names or events go through
Apple's servers. He hears it by asking: "Nova, brief me".

Checked once a minute on the hub's existing watcher; no scheduler library.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from nova.log import get_logger
from nova.security.tiers import Tier

_log = get_logger("hub.loops")

LATE_S = 4 * 3600          # a loop missed by more than this (hub was off) waits for tomorrow
FRESH_S = 6 * 3600         # how long a prepared briefing is still "this morning's"
MAX_LOOPS = 20
MAX_WHAT = 2000
NAME_RE = re.compile(r"[a-z][a-z0-9 ]{1,30}")
AT_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
BRIEFING = "morning briefing"
_BRIEFING_V1 = (
    "Prepare Manav's morning briefing. Look up, with your tools: today's calendar events on both his accounts; "
    "what is due on Canvas in the next two days; unread email from the last day that looks important or is from a "
    "person (who and what about, not the body) on both accounts; today's weather in Tempe; and his open tasks. "
    "Then write what you will say to him: most urgent first, under 130 words, plain spoken sentences, no lists. "
    "If a source can't be reached, say so in a few words and carry on.")
BRIEFING_WHAT = (
    "Prepare Manav's morning briefing. Look up, with your tools: today's calendar events on both his accounts; "
    "what is due on Canvas in the next two days; unread email from the last day that looks important or is from a "
    "person (who and what about, not the body) on both accounts; today's weather in Tempe; his open tasks; and how "
    "many things are waiting in his tray (whats_waiting; the count only). "
    "Then write what you will say to him: most urgent first, under 130 words, plain spoken sentences, no lists. "
    "If a source can't be reached, say so in a few words and carry on.")
WRAP = "evening wrap"
WRAP_WHAT = (
    "Prepare Manav's evening wrap. Look up, with your tools: his task list (what he finished today and what is "
    "still open); what he logged today (show_log, days 1); tomorrow's calendar events on both accounts; and what is "
    "due on Canvas tomorrow. Then write what you will say to him: what got done, what is left, and the first thing "
    "tomorrow; under 90 words, plain spoken sentences, no lists.")
REVIEW = "weekly review"
REVIEW_WHAT = (
    "Prepare Manav's weekly review. Look up, with your tools: his open tasks and which are overdue; what he logged "
    "in the last 7 days (show_log, days 7); next week's calendar events on both accounts; and what is due on Canvas "
    "in the next 7 days. Then write what you will say to him: how the week went going by the log, what slipped, and "
    "the three things that matter most next week; under 130 words, plain spoken sentences, no lists.")
TRIAGE = "inbox triage"
TRIAGE_WHAT = (
    "Go through Manav's unread email from the last day on both accounts. For each message from a real person that "
    "needs a reply from him, prepare a short, polite draft reply in his voice (make a Gmail draft on the account it "
    "came to). For each thing he has to do by a date, add a task with its due date. At most five things in all; "
    "skip newsletters, receipts and anything automatic. Then write two sentences on what you prepared.")
AHEAD = "look ahead"
NOTHING = "NOTHING"
AHEAD_WHAT = (
    "Look over the next three days for Manav, like a sharp friend with his calendar in hand. Look up, with your tools: his "
    "calendar on both accounts, what is due on Canvas, his open tasks, his reminders, and unread email from people in the last "
    "two days. Think about them together, with what he has told you lately. Is there ONE thing he would thank you for bringing "
    "up now, that he may not have seen himself? For example: two things at the same time; something due with no free time left "
    "before it; something he said he would do that has no reminder and is getting late; an email that changes a plan; a trip or "
    "an early start that needs something done tonight. Not a list, not a summary, nothing the morning briefing simply reads out, "
    "and nothing you already told him. If there is one, write what you will say to him: one or two plain spoken sentences, under "
    "40 words, with the fact and what you would do about it. If nothing is clearly worth interrupting him for, or you could not "
    f"see enough to be sure, write only the word {NOTHING}. Most days it is {NOTHING}.")
#: loops that can be turned on by name alone: name -> (what, default time, default days)
READY_MADE = {BRIEFING: (BRIEFING_WHAT, None, "daily"), WRAP: (WRAP_WHAT, "21:00", "daily"),
              REVIEW: (REVIEW_WHAT, "18:00", "sunday"), AHEAD: (AHEAD_WHAT, "13:00", "daily")}
#: what the assistant says when it couldn't think at all
FAILED = ("I can't think right now: Claude isn't reachable from the hub. Simple commands still work.",
          "Something went wrong partway through that.", "I got partway through that and then lost my connection. Ask me again?")
PREFIX = ("[Background loop \"{name}\": Manav is not here right now. Use only tools that look things up; do not "
          "send, create, change or remember anything. Write what NOVA will say to him when he asks.]\n")
PREFIX_STAGE = ("[Background loop \"{name}\": Manav is not here right now. Look things up freely. When something "
                "needs a draft reply, a task or a reminder, call that tool: it will NOT run. It is put in his "
                "waiting tray and nothing happens until he says so. Never try to send anything.]\n")


def parse_days(days: str) -> set[int] | None:
    """"daily", "weekdays", "weekends", "mon,wed,fri" -> weekday numbers (Mon=0); None if not understood."""
    d = (days or "daily").strip().lower()
    if d in ("daily", "every day", "everyday", "all"):
        return set(range(7))
    if d in ("weekdays", "weekday"):
        return set(range(5))
    if d in ("weekends", "weekend"):
        return {5, 6}
    out = set()
    for part in re.split(r"[,\s]+", d):
        if part[:3] in DAY_NAMES:
            out.add(DAY_NAMES.index(part[:3]))
        elif part:
            return None
    return out or None


def parse_at(at: str) -> str | None:
    """"8", "8:30", "6 pm", "18:05" -> "HH:MM"; None if not a time."""
    m = re.fullmatch(r"\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\s*", (at or "").lower())
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3):
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if m.group(3).startswith("p") else 0)
    return f"{hour:02d}:{minute:02d}" if hour < 24 and minute < 60 else None


class Loops:
    def __init__(self, path: Path, results_path: Path, *, run: Callable[[str, str], str],
                 notify: Callable[[str], Any] | None = None, now: Callable[[], datetime] = datetime.now) -> None:
        self.path = Path(path)
        self.results_path = Path(results_path)
        self._run = run
        self._notify = notify
        self.speak: Callable[[str], Any] | None = None     # out loud, if he turned that on
        self._now = now
        self._lock = threading.Lock()
        self._busy = False

    # --- the list ----------------------------------------------------------------------

    def all(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            return {}
        out = {}
        for name, e in data.items():
            if (isinstance(e, dict) and NAME_RE.fullmatch(str(name)) and AT_RE.fullmatch(str(e.get("at", "")))
                    and parse_days(str(e.get("days", "daily"))) and isinstance(e.get("what"), str) and e["what"].strip()):
                out[name] = {"at": e["at"], "days": str(e.get("days", "daily")), "what": e["what"][:MAX_WHAT],
                             "on": e.get("on", True) is not False, "stage": e.get("stage") is True}
        return out

    def _save(self, loops: dict[str, dict[str, Any]]) -> None:
        self._write(self.path, loops)

    @staticmethod
    def _write(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)

    def ensure_briefing(self, hour: int) -> None:
        """The morning briefing exists from the first start (he can move or stop it by voice)."""
        with self._lock:
            loops = self.all()
            if BRIEFING not in loops and not self.path.exists():
                loops[BRIEFING] = {"at": f"{max(0, min(hour, 23)):02d}:00", "days": "daily", "what": BRIEFING_WHAT, "on": True}
                self._save(loops)
            elif loops.get(BRIEFING, {}).get("what") == _BRIEFING_V1:      # the first wording: bring it up to date
                loops[BRIEFING]["what"] = BRIEFING_WHAT
                self._save(loops)

    def ensure_triage(self, hour: int) -> None:
        """Inbox triage, a quarter of an hour before the briefing, made once (ADR 0040). It prepares
        drafts and tasks into the waiting tray. Removing it by voice keeps it removed."""
        with self._lock:
            results = self._results()
            made = list((results.get("_made") or {}).get("names", [])) if isinstance(results.get("_made"), dict) else []
            if TRIAGE in made:
                return
            loops = self.all()
            if TRIAGE not in loops:
                before = (max(0, min(hour, 23)) * 60 - 15) % (24 * 60)
                loops[TRIAGE] = {"at": f"{before // 60:02d}:{before % 60:02d}", "days": "daily", "what": TRIAGE_WHAT,
                                 "on": True, "stage": True}
                self._save(loops)
            results["_made"] = {"names": [*made, TRIAGE]}
            self._write(self.results_path, results)

    def ensure_ahead(self) -> None:
        """The look ahead, made once (ADR 0052). Removing it by voice keeps it removed."""
        with self._lock:
            results = self._results()
            made = list((results.get("_made") or {}).get("names", [])) if isinstance(results.get("_made"), dict) else []
            if AHEAD in made:
                return
            loops = self.all()
            if AHEAD not in loops:
                loops[AHEAD] = {"at": "13:00", "days": "daily", "what": AHEAD_WHAT, "on": True}
                self._save(loops)
            results["_made"] = {"names": [*made, AHEAD]}
            self._write(self.results_path, results)

    def noticed(self) -> str:
        """What the look ahead found, while it is still today's news; "" if nothing."""
        got = self.latest(AHEAD)
        return got[0] if got is not None and time.time() - got[1] < FRESH_S else ""

    def add(self, name: str, at: str, days: str, what: str) -> dict[str, Any]:
        name = " ".join((name or "").lower().split())
        ready = READY_MADE.get(name)          # (what, time, days): said by name alone, it uses these
        when = parse_at(at) if (at or "").strip() or ready is None else ready[1]
        if not NAME_RE.fullmatch(name):
            raise ValueError("give it a short name in plain words")
        if when is None:
            raise ValueError("I need a time like 8, 8:30 or 6 pm")
        days = (days or "").strip() or (ready[2] if ready else "daily")
        if parse_days(days) is None:
            raise ValueError("the days are daily, weekdays, weekends, or names like mon,wed,fri")
        what = " ".join((what or "").split())
        if ready and not what:
            what = ready[0]
        if len(what) < 5:
            raise ValueError("say what to prepare")
        with self._lock:
            loops = self.all()
            if name not in loops and len(loops) >= MAX_LOOPS:
                raise ValueError("that's as many as I keep; remove one first")
            loops[name] = {"at": when, "days": days.lower(), "what": what[:MAX_WHAT], "on": True,
                           "stage": bool(loops.get(name, {}).get("stage"))}   # only the built-in triage prepares
            self._save(loops)
            return loops[name]

    def remove(self, name: str) -> bool:
        name = " ".join((name or "").lower().split())
        with self._lock:
            loops = self.all()
            if name not in loops:
                return False
            if name == BRIEFING:
                loops[name]["on"] = False     # stopped, not lost: "Nova, brief me every day at 8" turns it back on
            else:
                del loops[name]
            self._save(loops)
            return True

    # --- what they prepared ------------------------------------------------------------

    def _results(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.results_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def latest(self, name: str) -> tuple[str, float] | None:
        r = self._results().get(name)
        if isinstance(r, dict) and isinstance(r.get("text"), str) and r["text"]:
            return r["text"], float(r.get("at", 0))
        return None

    def prepare(self, name: str) -> str:
        """Run one loop now and keep what it prepared."""
        loop = self.all().get(name)
        if loop is None:
            raise LookupError(name)
        prefix = PREFIX_STAGE if loop.get("stage") else PREFIX
        told = [str(t) for t in (self._results().get(name) or {}).get("told", [])][-5:] if name == AHEAD else []
        already = "\nAlready told him, so not again: " + " / ".join(told) if told else ""
        text = (self._run(name, prefix.format(name=name) + loop["what"] + already) or "").strip()
        if not text:
            raise RuntimeError("nothing came back")
        if name == AHEAD:
            if text in FAILED:             # the brain wasn't there: that is not news about his day
                raise RuntimeError("nobody to think it over")
            # "NOTHING", or an explanation that ends or starts with it, is silence
            text = "" if NOTHING in re.findall(r"[A-Z]{3,}", text) else text[:400]
        with self._lock:
            results = self._results()
            results[name] = {**({"told": (told + [text] if text else told)[-5:]} if name == AHEAD else {}), "text": text[:4000], "at": time.time(), "day": self._now().strftime("%Y-%m-%d")}
            self._write(self.results_path, results)
        return text

    # --- once a minute -----------------------------------------------------------------

    def due(self) -> list[str]:
        now = self._now()
        today = now.strftime("%Y-%m-%d")
        results = self._results()
        out = []
        for name, loop in self.all().items():
            if not loop["on"] or now.weekday() not in (parse_days(loop["days"]) or set()):
                continue
            hour, minute = map(int, loop["at"].split(":"))
            start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if start <= now < start + timedelta(seconds=LATE_S) and results.get(name, {}).get("day") != today:
                out.append(name)
        return out

    def tick(self) -> list[str]:
        if self._busy:
            return []
        self._busy = True
        ran = []
        try:
            for name in self.due():
                try:
                    self.prepare(name)
                except Exception as exc:  # noqa: BLE001 -- tried again next minute, for up to LATE_S
                    _log.warning("Loop %s couldn't finish (%s)", name, type(exc).__name__)
                    continue
                ran.append(name)
                if name == AHEAD:           # silent unless it found something
                    if self.noticed() and self._notify is not None:
                        self._notify("I noticed something about the next few days. Say: Nova, what did you notice?")
                        if self.speak is not None:
                            self.speak(self.noticed())
                    continue
                if self._notify is not None and not self.all().get(name, {}).get("stage"):
                    # a loop that only prepares things for the tray stays quiet: the briefing counts them
                    ask = "brief me" if name == BRIEFING else f"what did {name} find"
                    self._notify(f"Your {name} is ready. Say: Nova, {ask}.")
        finally:
            self._busy = False
        return ran


class LoopChannel:
    """Who a loop's turn is "talking to": nobody. Read-only skills run; anything else is only
    written down (the same switch the command check uses); a question gets no answer."""

    def __init__(self, loop_name: str) -> None:
        from nova.security.tiers import ArmedBy

        self.name = "a background loop"
        self.armed_by = ArmedBy.VOICE
        self.dry_run: list[dict[str, Any]] = []
        self.dry_key = f"loop:{loop_name}:{time.time()}"     # its own empty conversation every time

    async def ask(self, prompt: str) -> "str | None":
        return None


def make_skills(loops: Loops) -> dict[str, Any]:
    from nova.skills.registry import OwnWords, Reply, SkillSpec

    async def briefing(ctx, name: str = ""):
        name = " ".join((name or BRIEFING).lower().split())
        if name not in loops.all():
            return Reply(text=f"I don't have a loop called {name}.", success=False)
        if name == AHEAD:
            found = loops.noticed()
            return Reply(text=found or "Nothing that needs him: say so in a few words.")
        got = loops.latest(name)
        if got is not None and time.time() - got[1] < FRESH_S:
            return Reply(text=got[0])
        # nothing prepared yet today (asked before its time, or the hub was off): NOVA is already in
        # a turn, so it gathers it itself right now instead of starting a second one
        return Reply(text="Nothing is prepared yet today. Put it together now with your look-up tools and say it: "
                          + loops.all()[name]["what"])

    async def add_loop(ctx, name: str, time: str = "", what: str = "", days: str = ""):
        try:
            loop = loops.add(name, time, days, what)
        except ValueError as exc:
            return Reply(text=f"I couldn't set that up: {exc}.", success=False)
        name = " ".join((name or "").lower().split())
        return Reply(text=f"Okay: {name}, {loop['days']} at {loop['at']}. I'll tell your iPhone when it's ready.")

    async def list_loops(ctx):
        every = loops.all()
        if not every:
            return Reply(text="Nothing is scheduled.")
        return Reply(text="Scheduled: " + "; ".join(
            f"{n}, {e['days']} at {e['at']}" + ("" if e["on"] else " (stopped)") for n, e in every.items()) + ".")

    async def remove_loop(ctx, name: str):
        if not loops.remove(name):
            return Reply(text=f"I don't have a loop called {name}.", success=False)
        return Reply(text=f"Stopped {name}.")

    return {
        "briefing": SkillSpec(
            name="briefing", tier=Tier.READ, examples=("brief me", "good morning", "what's my morning briefing", "what did you notice"),
            description="What a background loop prepared, read out: by default this morning's briefing (calendar, "
                        "Canvas, important email, weather, tasks). Optional parameter: name (str) of another loop; 'look ahead' for "
                        "\"what did you notice?\". "
                        "Say its text as it is; do not look things up again.",
            trusts_input=False, handler=briefing, untrusted_output=True),
        "add_loop": SkillSpec(
            name="add_loop", tier=Tier.ACT,
            examples=("every weekday at 6 pm tell me what's left on my list", "move my morning briefing to 7:30"),
            description="Schedule something NOVA prepares by itself and tells Manav is ready. Parameters: name (str, "
                        "short, e.g. 'evening wrap'; 'morning briefing' changes the briefing), time (str: 8, 8:30, "
                        "6 pm), what (str: what to look up and say; not needed for the morning briefing), days (str: "
                        "daily, weekdays, weekends or mon,wed,fri). Ready-made, needing only the name: 'evening wrap' "
                        "(9 pm daily: done, left, tomorrow) and 'weekly review' (Sunday 6 pm). Loops only look things "
                        "up; they never send or change.",
            trusts_input=False, handler=add_loop, confirm_phrase="schedule {name} at {time}", lasting=True,
            own_words=OwnWords(cues=frozenset({"every", "daily", "weekdays", "briefing", "schedule", "wrap", "review", "loop"}))),
        "list_loops": SkillSpec(
            name="list_loops", tier=Tier.READ, examples=("what do you do by yourself", "what's scheduled"),
            description="The things NOVA prepares by itself on a schedule.", trusts_input=False, handler=list_loops),
        "remove_loop": SkillSpec(
            name="remove_loop", tier=Tier.ACT, examples=("stop the evening wrap", "stop my morning briefing"),
            description="Stop a scheduled loop. Parameter: name (str).",
            trusts_input=False, handler=remove_loop, confirm_phrase="stop {name}"),
    }
