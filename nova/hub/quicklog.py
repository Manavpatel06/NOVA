"""Quick logs (route step 4, ADR 0040): "Nova, log gym", "log three glasses of water".

One line per entry in data/memory/log.jsonl on the hub: when, what, and a number
if he gave one. "How's my gym this week" counts them back.

Habits and counts only. Money is refused unless Manav turns it on himself
(hub.log_money in config/nova.yaml); passwords, PINs and long numbers are refused
always (the same check memory uses). The file never leaves the hub.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from nova.security.tiers import Tier

MAX_WHAT = 80
MAX_LINES = 5000
MONEY_RE = re.compile(r"[$₹€£]|\b(dollars?|bucks|rupees?|rs|usd|inr|spent|spend|spending|paid|pay|cost|costs|"
                      r"expenses?|salary|rent|bill|bills)\b", re.I)


def _key(what: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (what or "").lower()).split())


def parse_amount(said: Any) -> float | None:
    m = re.search(r"-?\d+(?:\.\d+)?", str(said if said is not None else ""))
    return float(m.group()) if m else None


class QuickLog:
    def __init__(self, path: Path, *, money: bool = False, now: Callable[[], datetime] = datetime.now) -> None:
        self.path = Path(path)
        self.money = money
        self._now = now
        self._lock = threading.Lock()

    def add(self, what: str, amount: Any = None) -> dict[str, Any]:
        from nova.memory.store import MemoryStore

        what = " ".join(str(what or "").split())[:MAX_WHAT]
        if not _key(what):
            raise ValueError("I need to know what to log")
        if MemoryStore.looks_secret(f"{what} {amount or ''}"):
            raise ValueError("that looks like a password or a private number, so I won't keep it")
        if not self.money and MONEY_RE.search(f"{what} {amount or ''}"):
            raise PermissionError("I don't keep money logs unless you turn that on")
        entry: dict[str, Any] = {"at": self._now().isoformat(timespec="seconds"), "what": what}
        n = parse_amount(amount)
        if n is not None:
            entry["n"] = n
        with self._lock:
            lines = self._lines()
            lines.append(json.dumps(entry, ensure_ascii=False))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("\n".join(lines[-MAX_LINES:]) + "\n")
        return entry

    def _lines(self) -> list[str]:
        try:
            return [ln for ln in self.path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        except OSError:
            return []

    def entries(self, days: int = 7, what: str = "") -> list[dict[str, Any]]:
        """Entries from the last `days` days (today counts as one), oldest first."""
        start = (self._now() - timedelta(days=max(1, days) - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        want = _key(what)
        out = []
        for line in self._lines():
            try:
                e = json.loads(line)
                at = datetime.fromisoformat(e["at"])
            except (ValueError, KeyError, TypeError):
                continue
            if at >= start and (not want or want in _key(str(e.get("what", ""))) or _key(str(e.get("what", ""))) in want):
                out.append(e)
        return out

    def summary(self, days: int = 7, what: str = "") -> str:
        got = self.entries(days, what)
        span = "today" if days <= 1 else f"in the last {days} days"
        if not got:
            return f"Nothing logged for {what} {span}." if what else f"Nothing logged {span}."
        groups: dict[str, list[dict[str, Any]]] = {}
        for e in got:
            groups.setdefault(_key(str(e["what"])), []).append(e)
        parts = []
        for key, es in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:8]:
            day_count = len({str(e["at"])[:10] for e in es})
            total = sum(float(e["n"]) for e in es if isinstance(e.get("n"), (int, float)))
            says = f"{key}: {len(es)} time{'s' if len(es) != 1 else ''}"
            if days > 1:
                says += f" on {day_count} day{'s' if day_count != 1 else ''}"
            if total:
                says += f", {total:g} in total"
            parts.append(says)
        return f"Logged {span}: " + "; ".join(parts) + "."


def make_skills(log: QuickLog) -> dict[str, Any]:
    from nova.skills.registry import OwnWords, Reply, SkillSpec

    async def log_it(ctx, what: str, amount: str = ""):
        try:
            e = log.add(what, amount)
        except PermissionError as exc:
            return Reply(text=f"{exc}.", success=False)
        except (ValueError, OSError) as exc:
            return Reply(text=f"I couldn't log that: {exc}.", success=False)
        n = len(log.entries(7, e["what"]))
        return Reply(text=f"Logged {e['what']}." + (f" That's {n} this week." if n > 1 else ""))

    async def show_log(ctx, what: str = "", days: str = "7"):
        n = parse_amount(days)
        return Reply(text=log.summary(int(min(max(n or 7, 1), 366)), " ".join(str(what or "").split())[:MAX_WHAT]))

    return {
        "log_it": SkillSpec(
            name="log_it", tier=Tier.ACT, examples=("log gym", "log three glasses of water", "log that I read twenty pages"),
            description="Write one line in Manav's habit log when he says 'log ...' (gym, water, pages read, hours of "
                        "sleep, a practice session). Habits and counts only: never money, health conditions or "
                        "medication, passwords. Parameters: what (str, two or three plain words, the same words each "
                        "time: 'gym', 'water', 'pages read'), amount (str, optional number: '3').",
            trusts_input=False, handler=log_it, confirm_phrase="log {what}",
            own_words=OwnWords(cues=frozenset({"log", "logged", "track"}))),
        "show_log": SkillSpec(
            name="show_log", tier=Tier.READ, examples=("how's my gym this week", "how much water did I log today", "show my log"),
            description="Count back what Manav logged with log_it. Parameters: what (str, optional, e.g. 'gym'), "
                        "days (str, optional, how far back: '1' for today, '7' this week, '30').",
            trusts_input=False, handler=show_log),
    }
