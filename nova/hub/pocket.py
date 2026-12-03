"""The iPhone's side of focus (route step 5, ADR 0046).

A Shortcuts automation on his phone ("when Instagram is opened") asks the hub one thing:
POST /v1/iphone/opened {"app": "instagram"}. The hub answers {"say": "..."}; when there is
a line, the shortcut shows it and sends him back to the home screen. When there is
nothing to say the app just opens.

There are two reasons for a line:
  * a focus session is on ("Instagram can wait. 20 minutes left on the lab report.");
  * the morning rule, which is off until he turns it on by voice: in the morning, until one
    task from his list is done today, the apps he picked wait.

What the hub learns is what he chose to send: the name he typed into the shortcut, and
when. It keeps a count per app per day for two weeks ("how many times did I open Instagram
today?") in data/pocket.json. Only his own devices on his tailnet can call this (the owner
check every /v1 call has); deleting the automation on the phone is the off switch.
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from nova.security.tiers import Tier

APP_RE = re.compile(r"[a-z0-9][a-z0-9 +&'\-]{0,23}")
KEEP_DAYS = 14
MAX_APPS = 20                  # different names counted in one day
MORNING_FROM, MORNING_UNTIL = 4, 12     # the morning rule's hours: 4 am to noon


def app_name(said: Any) -> str:
    """The name the shortcut sent, tidied; "" for anything that isn't a short plain name."""
    s = " ".join(str(said if isinstance(said, str) else "").lower().split())
    return s if APP_RE.fullmatch(s) else ""


class Pocket:
    def __init__(self, path: Path, *, focus: Any = None, done_today: Callable[[], int] = lambda: 0,
                 open_tasks: Callable[[], int] = lambda: 0, now: Callable[[], datetime] = datetime.now) -> None:
        self.path = Path(path)
        self._focus = focus
        self._done_today = done_today
        self._open_tasks = open_tasks
        self._now = now
        self._lock = threading.Lock()

    # --- the file ---------------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        d = d if isinstance(d, dict) else {}
        days: dict[str, dict[str, int]] = {}
        for day, apps in (d.get("days") if isinstance(d.get("days"), dict) else {}).items():
            try:
                date.fromisoformat(day)
            except (TypeError, ValueError):
                continue
            if isinstance(apps, dict):
                days[day] = {a: int(n) for a, n in apps.items()
                             if isinstance(a, str) and (a == "" or APP_RE.fullmatch(a))
                             and isinstance(n, int) and not isinstance(n, bool) and n > 0}
        skip = d.get("skip") if isinstance(d.get("skip"), str) else ""
        return {"rule": d.get("rule") is True, "skip": skip, "days": days}

    def _save(self, d: dict[str, Any]) -> None:
        oldest = (self._now().date() - timedelta(days=KEEP_DAYS)).isoformat()
        d["days"] = {day: apps for day, apps in d["days"].items() if day > oldest and apps}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)

    # --- the phone says: he opened this -------------------------------------------------------

    def opened(self, body: Any) -> dict[str, Any]:
        """One app opening on the iPhone. {"say": line or "", "count": times today}."""
        app = app_name(body.get("app")) if isinstance(body, dict) else ""
        now = self._now()
        today = now.date().isoformat()
        with self._lock:
            d = self._load()
            apps = d["days"].setdefault(today, {})
            if app in apps or len(apps) < MAX_APPS:
                apps[app] = apps.get(app, 0) + 1
            self._save(d)
            count = apps.get(app, 0)
            rule = d["rule"] and d["skip"] != today
        say = ""
        if self._focus is not None:
            say = self._focus.phone(app) or ""
        if not say and rule and MORNING_FROM <= now.hour < MORNING_UNTIL:
            try:
                waiting = self._done_today() == 0 and self._open_tasks() > 0
            except Exception:  # noqa: BLE001 -- a task list that can't be read never locks him out
                waiting = False
            if waiting:
                n = self._open_tasks()
                tasks = "one task" if n == 1 else f"{n} tasks"
                say = f"Morning rule: one task first. You have {tasks} open. {app.title() or 'This'} after that."
        return {"say": say, "count": count}

    # --- the morning rule -----------------------------------------------------------------------

    def rule(self) -> bool:
        return self._load()["rule"]

    def set_rule(self, on: bool) -> None:
        with self._lock:
            d = self._load()
            d["rule"], d["skip"] = bool(on), ""
            self._save(d)

    def skip_today(self) -> None:
        with self._lock:
            d = self._load()
            d["skip"] = self._now().date().isoformat()
            self._save(d)

    # --- how often ------------------------------------------------------------------------------

    def today_total(self) -> int:
        """For `nova-hub doctor`: has the phone's automation reached the hub today?"""
        return sum(self._load()["days"].get(self._now().date().isoformat(), {}).values())

    def counts(self, app: str = "") -> str:
        d = self._load()
        today = d["days"].get(self._now().date().isoformat(), {})
        week = [d["days"].get((self._now().date() - timedelta(days=n)).isoformat(), {}) for n in range(7)]
        if not any(week):
            return ("Your phone hasn't told me about any app yet. It needs the Shortcuts automation: "
                    "docs/IPHONE_SHORTCUT.md has the steps.")

        def times(n: int) -> str:
            return "once" if n == 1 else "twice" if n == 2 else f"{n} times"

        if app:
            t, w = today.get(app, 0), sum(day.get(app, 0) for day in week)
            if w == 0:
                return f"I have nothing for {app} this week."
            head = f"You've opened {app.title()} {times(t)} today" if t else f"You haven't opened {app.title()} today"
            return f"{head}, {times(w)} in the last seven days."
        total = sum(today.values())
        if total == 0:
            return f"Nothing today. {times(sum(sum(day.values()) for day in week)).capitalize()} in the last seven days."
        top = sorted(today.items(), key=lambda kv: -kv[1])[:4]
        parts = ", ".join(f"{(a.title() or 'an unnamed app')} {times(n)}" for a, n in top)
        return f"{times(total).capitalize()} today: {parts}."


def make_skills(pocket: Pocket) -> dict[str, Any]:
    from nova.skills.registry import Reply, SkillSpec

    async def morning_rule(ctx, state: str = "on"):
        s = str(state).strip().lower()
        if s in ("skip", "today", "skip today", "not today", "pause"):
            if not pocket.rule():
                return Reply(text="The morning rule isn't on.", success=False)
            pocket.skip_today()
            return Reply(text="Okay, no morning rule today. It's back tomorrow.")
        if s in ("off", "no", "false", "stop", "0"):
            pocket.set_rule(False)
            return Reply(text="Okay, the morning rule is off.")
        if s in ("on", "yes", "true", "start", "1"):
            pocket.set_rule(True)
            return Reply(text="Okay. In the morning, until one task from your list is done, the apps you picked on "
                              "your phone will wait. It needs the Shortcuts automation on the phone to work.")
        return Reply(text="On, off, or skip it today?", success=False)

    async def phone_opens(ctx, app: str = ""):
        return Reply(text=pocket.counts(app_name(app)))

    return {
        "morning_rule": SkillSpec(
            name="morning_rule", tier=Tier.ACT,
            examples=("turn on the morning rule", "tasks first in the morning", "skip the morning rule today",
                      "turn off the morning rule"),
            description="The morning rule for his iPhone: between 4 am and noon, until one task from his list is "
                        "done that day, the distracting apps he picked on the phone show a line and send him back. "
                        "Parameter: state (str: 'on', 'off', or 'skip' for today only).",
            trusts_input=False, handler=morning_rule, confirm_phrase="set the morning rule to {state}"),
        "phone_opens": SkillSpec(
            name="phone_opens", tier=Tier.READ,
            examples=("how many times did I open instagram today", "how often did I pick up my phone today",
                      "what apps did I open on my phone"),
            description="How many times he opened the distracting apps on his iPhone today and this week, as his "
                        "phone's Shortcuts automation reported them. Parameter: app (str, optional: one app's name).",
            trusts_input=False, handler=phone_opens),
    }
