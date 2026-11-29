"""Canvas without an access token (ADR 0038, 2026-11-29).

ASU doesn't let Manav create a Canvas access token, so the Canvas connector
(ADR 0030) can't sign in. Canvas still gives every student a private calendar
feed: Calendar -> "Calendar Feed" (bottom right) -> an address ending in .ics
that lists every assignment's due date and every course event. NOVA reads that.

  * Read-only by nature: a feed can't submit, message or change anything.
  * The address is itself the secret (anyone holding it can read his due
    dates), so it is typed hidden on the hub, kept in data/canvas_feed.json
    (0600), and never logged, shown or sent anywhere but to Canvas.
  * Fetched through NOVA's one network gate; only the feed's own host is
    added to the allowlist, and only while a feed is saved.
  * Titles are written by instructors, i.e. outside text: the skill is marked
    untrusted_output, so any action after it in the same exchange needs
    "Nova, confirm" (same rule as the connected apps).

What the feed doesn't have: grades, announcements, whether something was
submitted. Those need the token (or the school email, once Gmail is on).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from nova.log import get_logger
from nova.security.tiers import Tier

_log = get_logger("hub.canvas_feed")

FEED_RE = re.compile(r"https://([a-z0-9-]+(?:\.[a-z0-9-]+)+)/feeds/calendars/[A-Za-z0-9_]{8,200}\.ics")
MAX_BYTES = 2_000_000
MAX_SAID = 8
CACHE_S = 300.0


def feed_host(url: str) -> str | None:
    m = FEED_RE.fullmatch((url or "").strip())
    return m.group(1) if m else None


def load(path: Path) -> str | None:
    try:
        url = json.loads(Path(path).read_text(encoding="utf-8")).get("url")
    except (OSError, ValueError, AttributeError):
        return None
    return url if isinstance(url, str) and feed_host(url) else None


def save(path: Path, url: str) -> None:
    url = (url or "").strip()
    if not feed_host(url):
        raise ValueError("that isn't a Canvas calendar feed address (it starts with https:// and ends with .ics)")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"url": url}, f)


@dataclass(frozen=True)
class Item:
    title: str
    course: str
    due: datetime      # in the hub's local time
    all_day: bool


def _text(value: str) -> str:
    value = value.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
    return " ".join(value.split())[:160]


def _when(params: str, value: str) -> tuple[datetime, bool] | None:
    value = value.strip()
    try:
        if "VALUE=DATE" in params.upper() and "T" not in value:
            d = datetime.strptime(value[:8], "%Y%m%d")
            return d.replace(hour=23, minute=59).astimezone(), True
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).astimezone(), False
        return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").astimezone(), False
    except ValueError:
        return None


def parse(ics: str) -> list[Item]:
    """The events of an iCalendar feed (just what NOVA says: title, course, when)."""
    lines: list[str] = []
    for raw in (ics or "").replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]          # a long line folded onto the next
        else:
            lines.append(raw)
    items: list[Item] = []
    event: dict[str, tuple[str, str]] | None = None
    for line in lines:
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT":
            if event is not None and "DTSTART" in event and "SUMMARY" in event:
                when = _when(*event["DTSTART"])
                title = _text(event["SUMMARY"][1])
                course = ""
                m = re.fullmatch(r"(.*\S)\s*\[([^\[\]]{1,80})\]", title)
                if m:
                    title, course = m.group(1), m.group(2)
                if when and title:
                    items.append(Item(title=title, course=course, due=when[0], all_day=when[1]))
            event = None
        elif event is not None and ":" in line:
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            if name.upper() in ("DTSTART", "SUMMARY") and name.upper() not in event:
                event[name.upper()] = (params, value)
    return sorted(items, key=lambda i: i.due)


def upcoming(items: list[Item], now: datetime, days: int) -> list[Item]:
    end = now + timedelta(days=max(1, min(int(days), 60)))
    return [i for i in items if now <= i.due <= end]


def _day(due: datetime, today: date) -> str:
    gap = (due.date() - today).days
    if gap < 7:
        return "today" if gap == 0 else "tomorrow" if gap == 1 else due.strftime("%A")
    return f"{due.strftime('%A %B')} {due.day}"


def _clock(due: datetime) -> str:
    hour = due.hour % 12 or 12
    return f"{hour}{'' if due.minute == 0 else f':{due.minute:02d}'} {'AM' if due.hour < 12 else 'PM'}"


def say(items: list[Item], now: datetime, days: int) -> str:
    span = "today" if days <= 1 else f"in the next {days} days"
    if not items:
        return f"Nothing is due on Canvas {span}."
    parts = []
    for i in items[:MAX_SAID]:
        clock = "" if i.all_day else " at " + _clock(i.due)
        parts.append(f"{i.title}" + (f" for {i.course}" if i.course else "") + f", {_day(i.due, now.date())}{clock}")
    more = f"; and {len(items) - MAX_SAID} more" if len(items) > MAX_SAID else ""
    count = "One thing is" if len(items) == 1 else f"{len(items)} things are"
    return f"{count} due on Canvas {span}: " + "; ".join(parts) + more + "."


class Feed:
    def __init__(self, path: Path, fetch: Callable[[str], bytes], *, now: Callable[[], datetime] | None = None,
                 clock: Callable[[], float] | None = None) -> None:
        import time

        self.path = Path(path)
        self._fetch = fetch
        self._now = now or (lambda: datetime.now().astimezone())
        self._clock = clock or time.monotonic
        self._cache: tuple[float, list[Item]] | None = None

    def configured(self) -> bool:
        return load(self.path) is not None

    def items(self) -> list[Item]:
        if self._cache is not None and self._clock() - self._cache[0] < CACHE_S:
            return self._cache[1]
        url = load(self.path)
        if url is None:
            raise LookupError("no Canvas feed saved")
        data = self._fetch(url)
        if len(data) > MAX_BYTES:
            raise ValueError("the Canvas feed is larger than expected")
        items = parse(data.decode("utf-8", "replace"))
        self._cache = (self._clock(), items)
        return items

    def due(self, days: int = 7) -> list[Item]:
        return upcoming(self.items(), self._now(), days)

    def due_count(self, days: int) -> int | None:
        """For the morning heads-up: how many things are due, or None if the feed couldn't be read."""
        try:
            return len(self.due(days))
        except Exception as exc:  # noqa: BLE001
            _log.warning("Couldn't read the Canvas feed (%s)", type(exc).__name__)
            return None


def make_skill(feed: Feed) -> dict[str, Any]:
    from nova.skills.registry import Reply, SkillSpec

    async def canvas_due(ctx, days: int = 7):
        try:
            days = max(1, min(int(days), 60))
        except (TypeError, ValueError):
            days = 7
        try:
            items = await asyncio.to_thread(feed.due, days)
        except LookupError:
            return Reply(text="Canvas isn't connected. Run nova-hub connect canvas-feed on the hub.", success=False)
        except Exception as exc:  # noqa: BLE001 -- one honest refusal, never a guess
            _log.warning("canvas_due failed (%s)", type(exc).__name__)
            return Reply(text="I couldn't read your Canvas calendar just now.", success=False)
        return Reply(text=say(items, feed._now(), days))

    return {"canvas_due": SkillSpec(
        name="canvas_due", tier=Tier.READ,
        examples=("what's due on canvas this week", "do I have anything due tomorrow", "what assignments are coming up"),
        description="Manav's upcoming Canvas assignments and course events with their due dates, from his Canvas "
                    "calendar feed. One optional parameter: days (int, default 7; 1 = today, 2 = by tomorrow). "
                    "It has no grades, announcements or submission status.",
        trusts_input=False, handler=canvas_due, untrusted_output=True)}
