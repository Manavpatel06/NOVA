"""The "what's waiting?" tray (route step 4, ADR 0040).

A loop may look things up but never act. When a loop that is allowed to
*prepare* (inbox triage) tries to make a draft or add a task, that call is
written down instead of done -- and lands here: data/tray.json (0600), on the
hub only.

"Nova, what's waiting?" reads the tray out. Nothing in it has happened. To do
one, Manav says so and NOVA makes the same call again in his own live turn --
and because the tray's contents came from outside text (an email decided what
the draft says), that call needs "Nova, confirm" like any action after outside
text. There is no separate "approve" path that could skip the ladder: the tray
only remembers what was proposed.

Only a few kinds of proposal are kept: drafts (never sends -- NOVA has no send
tool), tasks and reminders. Anything else a loop tried is dropped.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from nova.security.tiers import Tier

MAX_ITEMS = 12
MAX_FIELD = 600
KEPT_DAYS = 7
ALLOWED = ("add_task", "remind_me")


def stageable(skill: str) -> bool:
    return skill in ALLOWED or "draft" in skill.lower()


def _trim(value: Any) -> Any:
    if isinstance(value, str):
        return value[:MAX_FIELD]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_trim(v) for v in value[:10]]
    if isinstance(value, dict):
        return {str(k)[:40]: _trim(v) for k, v in list(value.items())[:12]}
    return str(value)[:MAX_FIELD]


def describe(item: dict[str, Any]) -> str:
    """One spoken line for an item."""
    p = item.get("params") or {}
    skill = str(item.get("skill", ""))
    if skill == "add_task":
        return f"a task: {p.get('task', '')}" + (f", due {p['due']}" if p.get("due") else "")
    if skill == "remind_me":
        return f"a reminder: {p.get('text', '')}" + (f" at {p['when']}" if p.get("when") else "")
    to = p.get("to") or p.get("recipient") or p.get("to_email") or ""
    about = p.get("subject") or ""
    return "a draft" + (f" to {to}" if to else "") + (f" about {about}" if about else "")


class Tray:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def items(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        cutoff = time.time() - KEPT_DAYS * 86400
        return [i for i in data if isinstance(i, dict) and stageable(str(i.get("skill", "")))
                and isinstance(i.get("params"), dict) and float(i.get("at", 0)) >= cutoff] if isinstance(data, list) else []

    def _write(self, items: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=1)

    def stage(self, source: str, calls: list[dict[str, Any]]) -> int:
        """Keep what a loop proposed (the calls it tried that were not run). Returns how many were added."""
        added = 0
        with self._lock:
            items = self.items()
            seen = {json.dumps([i["skill"], i["params"]], sort_keys=True) for i in items}
            for call in calls or []:
                skill, params = str(call.get("skill", "")), call.get("params")
                if not stageable(skill) or not isinstance(params, dict) or len(items) >= MAX_ITEMS:
                    continue
                params = _trim(params)
                key = json.dumps([skill, params], sort_keys=True)
                if key in seen:
                    continue
                seen.add(key)
                items.append({"skill": skill, "params": params, "from": str(source)[:40], "at": time.time()})
                added += 1
            if added:
                self._write(items)
        return added

    def clear(self, number: int | None = None) -> int:
        """Remove item `number` (1-based), or everything. Returns how many went."""
        with self._lock:
            items = self.items()
            if number is None:
                gone = len(items)
                items = []
            elif 1 <= number <= len(items):
                items.pop(number - 1)
                gone = 1
            else:
                return 0
            self._write(items)
            return gone


def make_skills(tray: Tray) -> dict[str, Any]:
    from nova.skills.registry import Reply, SkillSpec

    async def whats_waiting(ctx):
        items = tray.items()
        if not items:
            return Reply(text="Nothing is waiting for you.")
        lines = [f"{n}. {describe(i)} [to do it, call {i['skill']} with {json.dumps(i['params'], ensure_ascii=False)}]"
                 for n, i in enumerate(items, 1)]
        count = "One thing is" if len(items) == 1 else f"{len(items)} things are"
        return Reply(text=f"{count} waiting, none of it done yet: " + " ".join(lines)
                          + " Say only the short descriptions. If Manav asks for one to be done, make that call, then "
                            "call clear_waiting with its number. Never do one he didn't ask for.")

    async def clear_waiting(ctx, number: str = "all"):
        n = None
        if str(number).strip().lower() not in ("all", "everything", ""):
            try:
                n = int(str(number).strip())
            except ValueError:
                return Reply(text="Which one? Give me its number, or say all.", success=False)
        gone = tray.clear(n)
        if not gone:
            return Reply(text="There's nothing with that number.", success=False)
        return Reply(text="Cleared." if n is None else f"Removed number {n}.")

    return {
        "whats_waiting": SkillSpec(
            name="whats_waiting", tier=Tier.READ, examples=("what's waiting", "what's waiting for me", "anything for me to approve"),
            description="What NOVA's background loops prepared for Manav to decide on (draft replies, tasks, reminders). "
                        "Nothing in it has been done. When he asks for one of them to be done ('do the first one'), "
                        "call this first to get its details, make the call it shows, then clear_waiting with its number.",
            trusts_input=False, handler=whats_waiting, untrusted_output=True),
        "clear_waiting": SkillSpec(
            name="clear_waiting", tier=Tier.ACT, examples=("clear what's waiting", "dismiss number two", "forget the second one"),
            description="Remove one waiting item (number, as listed by whats_waiting) or all of them, after doing it "
                        "or when Manav doesn't want it. Parameter: number (str: '2' or 'all').",
            trusts_input=False, handler=clear_waiting, confirm_phrase="clear what's waiting ({number})"),
    }
