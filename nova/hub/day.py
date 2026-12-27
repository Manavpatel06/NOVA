"""His day, for the hub's screen and for a word in time (ADR 0050).

Reads what NOVA is already connected to (Google Calendar, the Canvas feed, reminders, the task
list, the waiting tray), keeps today's part of it in memory, and says in one line whether
anything needs him: "Nothing needs you until 2:00." Ten minutes before something on his
calendar he hears about it once, on the phone (and out loud if he turned that on).

Titles are outside text: they are shown and said as titles, and never reach a tool.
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

_log = get_logger("hub.day")

REFRESH_S = 600.0
RETRY_S = 60.0            # after a read that failed
BLIND_S = 3 * 3600.0       # a calendar last read longer ago than this is not today's calendar any more
VIEW_S = 5.0
WARN_MIN = 10
MAX_SHOWN = 6
_LINE = re.compile(r'^- "(.*)" \(Starts: (\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d)?(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?)?)[^,)]*,? ?.*$')


class NeedsSignIn(LookupError):
    """Google wants him to sign in again."""


def parse_events(text: str) -> list[tuple[datetime, str, bool]]:
    """(when, title, all day) from the calendar connector's list."""
    out = []
    for line in (text or "").splitlines():
        m = _LINE.match(line.strip())
        if not m or "Status: cancelled" in line:
            continue
        try:
            at = datetime.fromisoformat(m.group(2).replace("Z", "+00:00"))
        except ValueError:
            continue
        title = " ".join(m.group(1).split())[:60]
        if title:
            out.append((at.astimezone() if at.tzinfo else at.astimezone(), title, "T" not in m.group(2)))
    return out


_SIGN_IN = re.compile(r"(?i)\b401\b|unauthori[sz]ed|invalid_grant|re-?auth|authenticat|credentials|sign.?in")


def clock(at: datetime) -> str:
    return at.strftime("%I:%M").lstrip("0")


def spoken(at: datetime) -> str:
    return clock(at) + (" am" if at.hour < 12 else " pm")


class Day:
    def __init__(self, path: Path, *, calendar: Callable[[datetime, datetime], list[str]] | None = None,
                 due: Callable[[], list[tuple[datetime, str, bool]]] | None = None,
                 reminders: Callable[[], list[dict[str, Any]]] = list, tasks: Callable[[], dict[str, int]] = dict,
                 waiting: Callable[[], int] = lambda: 0, warn: Callable[[str], Any] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now().astimezone()) -> None:
        self.path = Path(path)
        self._calendar, self._due, self._reminders = calendar, due, reminders
        self._tasks, self._waiting, self._warn, self._now = tasks, waiting, warn, now
        self._lock = threading.Lock()
        self._events: list[tuple[datetime, str, bool]] = []
        self._read_at: datetime | None = None
        self._calendar_at: datetime | None = None      # when the calendar itself last answered
        self._trouble = ""                             # why it doesn't: "", "away" or "signin"
        self.noticed: Callable[[], str] = lambda: ""   # what the look ahead found today (ADR 0052)
        self._told: set[str] = set()
        self._view: dict[str, Any] | None = None
        self._view_at: float | None = None
        self._view_now: Any = None

    # --- the switch -----------------------------------------------------------------

    def heads_up(self) -> bool:
        try:
            return json.loads(self.path.read_text(encoding="utf-8")).get("heads_up") is not False
        except (OSError, ValueError, AttributeError):
            return True

    def set_heads_up(self, on: bool) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"heads_up": bool(on)}, f)

    # --- reading --------------------------------------------------------------------------

    def refresh(self) -> None:
        now = self._now()
        start, end = now.replace(hour=0, minute=0, second=0, microsecond=0), now + timedelta(hours=36)
        got: list[tuple[datetime, str, bool]] = []
        ok = False
        if self._calendar is not None:
            try:
                for text in self._calendar(start, end):
                    got += parse_events(text)
                ok, self._calendar_at, self._trouble = True, now, ""
            except Exception as exc:  # noqa: BLE001
                trouble = "signin" if isinstance(exc, NeedsSignIn) else "away"
                if trouble != self._trouble:                # said once, not every ten minutes for two days
                    _log.warning("couldn't read the calendar for the day view (%s)", type(exc).__name__)
                self._trouble = trouble
        if self._due is not None:
            try:
                got += [(at, title[:60], False) for at, title, _all in self._due()]
                ok = True
            except Exception as exc:  # noqa: BLE001
                _log.warning("couldn't read the due dates for the day view (%s)", type(exc).__name__)
        with self._lock:
            self._read_at = now              # tried: not again for REFRESH_S, whatever came back
            if ok:                           # a failed read keeps what was known
                seen, keep = set(), []
                for e in sorted(got):
                    if (e[0], e[1]) not in seen:       # the same thing in two calendars
                        seen.add((e[0], e[1]))
                        keep.append(e)
                if self._trouble:                  # the due dates came, the calendar didn't: keep what was known of it
                    keep = sorted(keep + [e for e in self._events if (e[0], e[1]) not in seen])
                self._events = keep

    def stale(self) -> bool:
        return self._read_at is None or (self._now() - self._read_at).total_seconds() >= (RETRY_S if self._trouble else REFRESH_S)

    def again(self) -> None:
        """Read it all at the next look: a connected app just came back."""
        self._read_at = None

    def blind(self) -> str:
        """Why NOVA can't say what is on his calendar: "signin", "away", or "" when it can."""
        if self._calendar is None or not self._trouble:
            return ""
        if self._calendar_at is not None and (self._now() - self._calendar_at).total_seconds() < BLIND_S:
            return ""
        return self._trouble

    def _today(self) -> list[tuple[datetime, str, bool]]:
        now = self._now()
        with self._lock:
            events = list(self._events)
        try:
            events += [(datetime.fromtimestamp(float(r["due"])).astimezone(), str(r.get("text", ""))[:60], False) for r in self._reminders()]
        except Exception:  # noqa: BLE001
            pass
        return sorted(e for e in events if e[0].date() == now.date())

    # --- what the screen shows ----------------------------------------------------------------

    def view(self) -> dict[str, Any] | None:
        """What the screen shows, worked out at most every few seconds: the page asks several times a
        second, and each answer reads the reminders, the list and the tray from disk."""
        at = time.monotonic()
        if self._view_at is None or at - self._view_at > VIEW_S or self._view_now is not self._now:
            self._view, self._view_at, self._view_now = self._look(), at, self._now
        return self._view

    def _look(self) -> dict[str, Any] | None:
        """{"headline", "sub", "items": [{"at", "min", "title"}]}; None until something could be read."""
        now = self._now()
        today = self._today()
        if self._read_at is None or (not today and self._calendar is None and self._due is None):
            return None
        timed = [e for e in today if not e[2]]
        ahead = [e for e in timed if e[0] > now]
        if ahead:
            mins = int((ahead[0][0] - now).total_seconds() // 60) + 1
            head = (f"{ahead[0][1]} in {mins} minute{'' if mins == 1 else 's'}." if mins <= 30
                    else f"Nothing needs you until {clock(ahead[0][0])}.")
        else:
            head = "That's it for today." if timed else "Nothing on today."
        bits = []
        blind = self.blind()
        if blind:                       # never "nothing on" about a calendar it can't see
            cant = "Google needs you to sign in again" if blind == "signin" else "I can't see your calendar right now"
            if ahead:
                bits.append(cant)
                head = head if mins <= 30 else f"{ahead[0][1]} at {clock(ahead[0][0])}."
            else:
                head = cant + "."
        n = self._safe(self._waiting)
        if n:
            bits.append("one thing is waiting for you" if n == 1 else f"{n} things are waiting for you")
        t = self._safe(self._tasks) or {}
        if t.get("due_today"):
            bits.append(f"{t['due_today']} task{'' if t['due_today'] == 1 else 's'} due")
        elif t.get("open"):
            bits.append(f"{t['open']} task{'' if t['open'] == 1 else 's'} on your list")
        whole = [e[1] for e in today if e[2]]
        if whole:
            bits.append("today: " + ", ".join(whole[:2]))
        sub = "; ".join(bits)
        sub = sub[:1].upper() + sub[1:] + ("." if sub else "")
        found = " ".join(str(self._safe(self.noticed) or "").split())
        if found:
            sub = f"{sub} {found[:200]}".strip()
        recent = [e for e in timed if e[0] <= now][-1:]
        items = [{"at": clock(e[0]), "min": e[0].hour * 60 + e[0].minute, "title": e[1]} for e in (recent + ahead)[:MAX_SHOWN]]
        return {"headline": head, "sub": sub, "items": items}

    @staticmethod
    def _safe(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001 -- the screen never breaks over one part of the day
            return None

    # --- a word in time ----------------------------------------------------------------------------

    def tick(self) -> str | None:
        """Every minute. Ten minutes before a calendar entry: say so, once."""
        if self.stale():
            self.refresh()
        now = self._now()
        with self._lock:
            soon = [e for e in self._events if not e[2] and 0 < (e[0] - now).total_seconds() <= WARN_MIN * 60]
        for at, title, _ in soon:
            key = f"{at.isoformat()} {title}"
            if key in self._told:
                continue
            if len(self._told) > 300:
                self._told.clear()
            self._told.add(key)
            if self._warn is None or not self.heads_up():
                continue
            mins = max(1, round((at - now).total_seconds() / 60))
            line = f"{title} in {mins} minute{'' if mins == 1 else 's'}, at {spoken(at)}."
            try:
                self._warn(line)
            except Exception as exc:  # noqa: BLE001
                _log.warning("couldn't give a heads-up (%s)", type(exc).__name__)
            return line
        return None


def calendar_reader(connectors: Any) -> Callable[[datetime, datetime], list[str]] | None:
    """Every Google account's events, through the same skill NOVA uses (READ), or None without Google."""
    if connectors is None:
        return None

    def read(start: datetime, end: datetime) -> list[str]:
        import asyncio

        spec = connectors.skills().get("google_get_events")
        if spec is None:
            raise LookupError("Google isn't connected yet")
        prop = ((spec.input_schema or {}).get("properties") or {}).get("user_google_email") or {}
        out, signin = [], False
        for label in prop.get("enum") or [None]:
            params = {"time_min": start.isoformat(), "time_max": end.isoformat(), "max_results": 30}
            if label:
                params["user_google_email"] = label
            reply = asyncio.run(spec.handler(None, **params))
            if reply.success:
                out.append(reply.text)
            elif _SIGN_IN.search(reply.text or ""):
                signin = True
        if signin and not out:
            raise NeedsSignIn("Google needs signing in again")
        if not out:
            raise LookupError("no calendar could be read")
        return out

    return read


def make_skills(day: Day) -> dict[str, Any]:
    from nova.skills.registry import Reply, SkillSpec

    async def heads_up(ctx, on: str = "yes"):
        yes = str(on).strip().lower() not in ("no", "false", "off", "stop", "0")
        day.set_heads_up(yes)
        return Reply(text=f"Okay, I'll tell you {WARN_MIN} minutes before things on your calendar." if yes
                     else "Okay, no more heads-ups before calendar events.")

    return {"heads_up": SkillSpec(
        name="heads_up", tier=Tier.ACT,
        examples=("stop telling me before meetings", "warn me before my meetings"),
        description="Whether NOVA tells him ten minutes before something on his calendar. Parameter: on (str: 'yes' or 'no').",
        trusts_input=False, handler=heads_up, confirm_phrase="change the heads-ups before meetings ({on})")}
