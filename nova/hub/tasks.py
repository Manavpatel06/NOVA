"""One task list NOVA owns (route step 3, ADR 0039).

"Nova, add buy milk", "what's left today?", "I finished the report". Kept as a
plain todo.txt file in NOVA's memory folder on the hub (data/memory/tasks.txt),
so it is backed up with the rest of the memory and readable in any editor:

    2026-11-29 Call mom due:2026-11-30
    x 2026-11-30 2026-11-29 Send the internship form

(open: added-date, text, optional due:date; done: "x", done-date, added-date, text)
"""
from __future__ import annotations

import os
import re
import tempfile
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

from nova.security.tiers import Tier

MAX_TASKS = 500
MAX_TEXT = 160
_LINE = re.compile(r"(?:(x) (\d{4}-\d{2}-\d{2}) )?(\d{4}-\d{2}-\d{2}) (.+?)(?: due:(\d{4}-\d{2}-\d{2}))?")
_WORD = re.compile(r"[a-z0-9']+")
_SMALL = frozenset("the a an my to of for and on in at it that this is i".split())


@dataclass(frozen=True)
class Task:
    text: str
    added: str
    due: str = ""
    done: str = ""


def parse_due(when: str, today: date) -> str:
    """"today", "Friday", "next week", "January 5th", 2026-12-01 -> an ISO date ("" if none or not understood)."""
    from nova.when import parse_day

    day = parse_day(when, today) if (when or "").strip() else None
    if day == today and re.fullmatch(r"\s*(?:on )?[a-z]+day\s*", when.lower()) and "today" not in when.lower():
        day = today + timedelta(days=7)         # "Friday", said on a Friday: the coming one
    return day.isoformat() if day else ""


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower())) - _SMALL


class Tasks:
    def __init__(self, path: Path, *, today: Callable[[], date] = date.today) -> None:
        self.path = Path(path)
        self._today = today
        self._lock = threading.Lock()

    def all(self) -> list[Task]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            m = _LINE.fullmatch(line.strip())
            if m:
                out.append(Task(text=m.group(4), added=m.group(3), due=m.group(5) or "", done=m.group(2) or ""))
        return out

    def open(self) -> list[Task]:
        """Not done yet: what is due soonest first, then the oldest."""
        return sorted((t for t in self.all() if not t.done), key=lambda t: (t.due or "9999", t.added))

    def _write(self, tasks: list[Task]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [(f"x {t.done} " if t.done else "") + f"{t.added} {t.text}" + (f" due:{t.due}" if t.due else "")
                 for t in tasks]
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".tasks-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
        os.replace(tmp, self.path)

    def add(self, text: str, due: str = "") -> Task:
        text = re.sub(r"\s+due:\S*", "", " ".join((text or "").split()))[:MAX_TEXT].strip()
        if not text:
            raise ValueError("no task to add")
        with self._lock:
            tasks = self.all()
            for t in tasks:
                if not t.done and t.text.lower() == text.lower():
                    return t                                   # already on the list
            if sum(1 for t in tasks if not t.done) >= MAX_TASKS:
                raise ValueError("the list is full")
            task = Task(text=text, added=self._today().isoformat(), due=parse_due(due, self._today()))
            self._write(tasks + [task])
            return task

    def find(self, query: str) -> list[Task]:
        """Open tasks that `query` could mean, best first."""
        q = _words(query)
        scored = [(len(q & _words(t.text)), t) for t in self.open()]
        best = max((s for s, _ in scored), default=0)
        return [t for s, t in scored if s == best and s > 0]

    def finish(self, task: Task) -> None:
        with self._lock:
            tasks = self.all()
            for n, t in enumerate(tasks):
                if t == task:
                    tasks[n] = Task(text=t.text, added=t.added, due=t.due, done=self._today().isoformat())
                    self._write(tasks)
                    return

    def change(self, task: Task, due: str | None = None) -> Task | None:
        """Another due date ("" for none), or None to take it off the list without doing it."""
        with self._lock:
            tasks = self.all()
            for n, t in enumerate(tasks):
                if t == task:
                    new = None if due is None else Task(text=t.text, added=t.added, due=due, done=t.done)
                    tasks[n:n + 1] = [new] if new else []
                    self._write(tasks)
                    return new
            return None

    def counts(self) -> dict[str, int]:
        today = self._today().isoformat()
        tasks = self.all()
        return {"open": sum(1 for t in tasks if not t.done), "done_today": sum(1 for t in tasks if t.done == today),
                "due_today": sum(1 for t in tasks if not t.done and t.due and t.due <= today)}


def _say_due(due: str, today: date) -> str:
    if not due:
        return ""
    gap = (date.fromisoformat(due) - today).days
    return (" (overdue)" if gap < 0 else " (today)" if gap == 0 else " (tomorrow)" if gap == 1
            else f" ({date.fromisoformat(due).strftime('%A')})" if gap < 7 else f" (due {due})")


def make_skills(tasks: Tasks, waiting: Any = None) -> dict[str, Any]:
    """`waiting`: how many things are in the tray (ADR 0040), if there is one."""
    from nova.skills.registry import OwnWords, Reply, SkillSpec

    async def what_now(ctx):
        todo = tasks.open()
        today = tasks._today()
        said = "; ".join(t.text + _say_due(t.due, today) for t in todo[:8]) if todo else "nothing on the list"
        n = 0
        try:
            n = int(waiting()) if waiting is not None else 0
        except Exception:  # noqa: BLE001
            pass
        tray = f" {n} prepared thing{'s are' if n != 1 else ' is'} waiting for his yes or no." if n else ""
        return Reply(text=f"Open tasks, most urgent first: {said}.{tray} Now look up what is left on his calendar "
                          "today and what is due on Canvas in the next two days, then name ONE thing to do now "
                          "and why, in two sentences. Don't read the lists out.")

    async def add_task(ctx, task: str, due: str = ""):
        try:
            t = tasks.add(task, due)
        except (ValueError, OSError) as exc:
            return Reply(text=f"I couldn't add that: {exc}.", success=False)
        lost = "" if t.due or not (due or "").strip() else f" No day set: I couldn't make one out of \"{due[:40]}\"."
        return Reply(text=f"Added: {t.text}{_say_due(t.due, tasks._today())}.{lost}")

    async def list_tasks(ctx):
        todo = tasks.open()
        c = tasks.counts()
        if not todo:
            return Reply(text="Your list is clear." + (f" {c['done_today']} done today." if c["done_today"] else ""))
        said = "; ".join(t.text + _say_due(t.due, tasks._today()) for t in todo[:10])
        more = f"; and {len(todo) - 10} more" if len(todo) > 10 else ""
        done = f" {c['done_today']} done today." if c["done_today"] else ""
        return Reply(text=f"{len(todo)} to do: {said}{more}.{done}")

    async def finish_task(ctx, task: str):
        hits = tasks.find(task)
        if not hits:
            return Reply(text=f"I don't see {task} on your list.", success=False)
        if len(hits) > 1:
            return Reply(text="Which one: " + "; ".join(t.text for t in hits[:4]) + "?", success=False)
        tasks.finish(hits[0])
        left = tasks.counts()["open"]
        return Reply(text=f"Done: {hits[0].text}. {left} left." if left else f"Done: {hits[0].text}. Your list is clear.")

    async def change_task(ctx, task: str, due: str = "", drop: str = ""):
        hits = tasks.find(task)
        if not hits:
            return Reply(text=f"I don't see {task} on your list.", success=False)
        if len(hits) > 1:
            return Reply(text="Which one: " + "; ".join(t.text for t in hits[:4]) + "?", success=False)
        if str(drop).strip().lower() in ("yes", "true", "1"):
            tasks.change(hits[0])
            return Reply(text=f"Took {hits[0].text} off your list.")
        if not str(due).strip():
            return Reply(text=f"What should change about {hits[0].text}: the day, or off the list?", success=False)
        whenever = str(due).strip().lower() in ("none", "no date", "whenever", "someday")
        day = "" if whenever else parse_due(due, tasks._today())
        if not day and not whenever:
            return Reply(text=f"I couldn't make a day out of \"{due}\"; one like 2026-12-28 always works.", success=False)
        tasks.change(hits[0], day)
        return Reply(text=f"Okay: {hits[0].text}{_say_due(day, tasks._today()) or ', no date'}.")

    return {
        "change_task": SkillSpec(
            name="change_task", tier=Tier.ACT, examples=("push the resume task to next week", "take buy milk off my list"),
            description="Change one task on Manav's list, instead of adding a second one: a new due day, or off the list "
                        "undone. Parameters: task (str, a few words of it), due (str: a day, or 'none'), drop (str: 'yes' "
                        "only when he no longer wants it; finished ones go to finish_task).",
            trusts_input=False, handler=change_task, confirm_phrase="change {task} on your list"),
        "what_now": SkillSpec(
            name="what_now", tier=Tier.READ, examples=("what should I do now", "what's next", "what should I work on"),
            description="When Manav asks what to do now or next: his open tasks and how many prepared things are "
                        "waiting, with what else to check before answering. No parameters.",
            trusts_input=False, handler=what_now),
        "add_task": SkillSpec(
            name="add_task", tier=Tier.ACT, examples=("add buy milk to my list", "put call the bank on my tasks for tomorrow"),
            description="Add one thing to Manav's task list. Parameters: task (str, short), due (str, optional: "
                        "today, Friday, next week, January 5th, or YYYY-MM-DD). For a timed nudge use remind_me instead.",
            trusts_input=False, handler=add_task, confirm_phrase="add {task} to your list",
            own_words=OwnWords(cues=frozenset({"list", "task", "tasks", "todo", "todos"}))),
        "list_tasks": SkillSpec(
            name="list_tasks", tier=Tier.READ, examples=("what's on my list", "what's left today", "read me my tasks"),
            description="Manav's open tasks (soonest due first) and how many he finished today.",
            trusts_input=False, handler=list_tasks),
        "finish_task": SkillSpec(
            name="finish_task", tier=Tier.ACT, examples=("I finished the report", "tick off buy milk", "mark call the bank done"),
            description="Mark one task on Manav's list as done. Parameter: task (str, a few words of it).",
            trusts_input=False, handler=finish_task, confirm_phrase="mark {task} as done",
            own_words=OwnWords(cues=frozenset({"done", "finished", "finish", "tick", "ticked", "cross", "crossed",
                                               "completed", "complete"}))),
    }
