"""Spoken times -> datetimes, for reminders and timers (2026-11-24).

    parse_when("in 10 minutes", now)       -> now + 10 min
    parse_when("at 5:30 pm", now)          -> today 17:30 (tomorrow if that's passed)
    parse_when("at 7", now)                -> the next 7:00 (am or pm, whichever is sooner)
    parse_when("tomorrow at 9am", now)     -> tomorrow 09:00
    parse_when("tomorrow", now)            -> tomorrow 09:00
    parse_when("tonight at 8", now)        -> today 20:00
    parse_when("Friday", now)              -> the coming Friday 09:00
    parse_when("next Tuesday evening", now), "January 5th at 10", "in two weeks", "2026-12-28 10:00" ...
    parse_duration("an hour and a half")   -> 5400

Local time on the machine NOVA runs on (Manav's laptop, in Tempe) -- no
time-zone database needed. Anything it doesn't understand is None, and the
caller asks "when?" rather than guessing (CLAUDE.md: confidence honesty). A day
without a time gets a usual one (09:00), and the reply always says which time was set.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

_UNITS = {
    "second": 1, "seconds": 1, "sec": 1, "secs": 1,
    "minute": 60, "minutes": 60, "min": 60, "mins": 60,
    "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600,
    "day": 86400, "days": 86400,
}
_SMALL = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90, "a couple of": 2, "a couple": 2,
    "a few": 3, "few": 3,
}
_HOUR_WORDS = {k: v for k, v in _SMALL.items() if isinstance(v, int) and 1 <= v <= 12 and " " not in k
               and k not in ("a", "an", "few")}
MAX_AHEAD = timedelta(days=366)

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_DAY = "(?:" + "|".join(sorted([d for x in DAYS for d in (x, x[:3])] + ["tues", "thur", "thurs"], key=len, reverse=True)) + ")"
_MONTH = "(?:" + "|".join(sorted([m for x in _MONTHS for m in (x, x[:3])] + ["sept"], key=len, reverse=True)) + ")"
_NTH = r"(\d{1,2})(?:st|nd|rd|th)?"
#: what a part of the day means when he gives no clock time
_PARTS = {"first thing": (8, 0), "morning": (9, 0), "lunchtime": (12, 0), "lunch": (12, 0), "afternoon": (14, 0), "end of the day": (17, 0),
          "end of day": (17, 0), "evening": (18, 0), "tonight": (20, 0), "night": (20, 0)}
USUAL = (9, 0)


def _number(text: str) -> float | None:
    text = text.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    if text in _SMALL:
        return float(_SMALL[text])
    m = re.fullmatch(r"(twenty|thirty|forty|fifty)[ -](one|two|three|four|five|six|seven|eight|nine)", text)
    if m:
        return float(_SMALL[m.group(1)] + _SMALL[m.group(2)])
    return None


def parse_duration(text: str) -> int | None:
    """Seconds in "10 minutes", "an hour and a half", "half an hour",
    "1 hour 30 minutes", "90 secs". None if it isn't a duration."""
    t = " ".join((text or "").lower().replace(",", " ").split())
    t = re.sub(r"^(?:for|in)\s+", "", t)
    if not t:
        return None
    if t in ("half an hour", "a half hour", "half hour"):
        return 1800
    m = re.fullmatch(r"(.+?) and a half (\w+)", t)  # "an hour and a half" -> "an hour" + half of it
    half = False
    if m:
        t, half = f"{m.group(1)} {m.group(2)}", True
    elif t.endswith(" and a half"):
        t, half = t[: -len(" and a half")], True
    total = 0.0
    found = False
    last_unit = 0
    for part in re.split(r"\s+and\s+|(?<=[a-z])\s+(?=\d)", t):
        m = re.fullmatch(r"(.+?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)", part.strip())
        if not m:
            return None
        n = _number(m.group(1))
        if n is None or n <= 0:
            return None
        last_unit = _UNITS[m.group(2)]
        total += n * last_unit
        found = True
    if not found:
        return None
    if half:
        total += last_unit / 2
    return int(total) if 0 < total <= MAX_AHEAD.total_seconds() else None


def _clock(text: str) -> tuple[int, int, str | None] | None:
    """(hour, minute, am/pm or None) from "5", "5:30", "5 30 pm", "17:30", "noon", "five"."""
    t = text.strip().replace(".", "")
    if t in ("noon", "midday"):
        return 12, 0, "pm"
    if t == "midnight":
        return 12, 0, "am"
    m = re.fullmatch(r"(\d{1,2})(?:[: ](\d{2}))?\s*(am|pm|a m|p m)?(?: o'?clock)?", t)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        ap = (m.group(3) or "").replace(" ", "") or None
    else:
        m = re.fullmatch(r"([a-z]+)(?: o'?clock)?\s*(am|pm|a m|p m)?", t)
        if not m or m.group(1) not in _HOUR_WORDS:
            return None
        h, mi, ap = _HOUR_WORDS[m.group(1)], 0, (m.group(2) or "").replace(" ", "") or None
    if mi > 59 or h > 23 or (ap and not 1 <= h <= 12):
        return None
    return h, mi, ap


def _at(day: datetime, h: int, mi: int, ap: str | None) -> datetime:
    if ap == "pm" and h != 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    return day.replace(hour=h, minute=mi, second=0, microsecond=0)


def _month(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _next_date(m: int, d: int, today: date) -> date | None:
    """The next time that day of that month comes round (29 February included)."""
    return next((x for y in range(today.year, today.year + 2) if (x := _month(y, m, d)) and x >= today), None)


def find_day(text: str, today: date) -> tuple[date, str] | None:
    """The day named in `text`, and the text without it; None if it names none (or a wrong one)."""
    t = " ".join((text or "").lower().replace(",", " ").split())
    monday = today - timedelta(days=today.weekday())

    def after(n: int, unit: str) -> date | None:
        if unit.startswith("day"):
            return today + timedelta(days=n)
        if unit.startswith("week"):
            return today + timedelta(weeks=n)
        y, m = divmod(today.month - 1 + n, 12)
        return next((x for d in range(today.day, 27, -1) if (x := _month(today.year + y, m + 1, d))), None) \
            if today.day > 27 else _month(today.year + y, m + 1, today.day)

    def weekday(m: re.Match) -> date:
        n = [d[:3] for d in DAYS].index(m.group(2)[:3])
        if (m.group(1) or "").strip() == "next":              # "next Tuesday": the one in the week after this one
            return monday + timedelta(days=7 + n)
        return today + timedelta(days=(n - today.weekday()) % 7)

    def number(s: str) -> int:
        n = _number(s)
        return int(n) if n and n == int(n) else 0

    count = r"(\d+|a couple of|a few|[a-z]+)"
    rules: list[tuple[str, object]] = [
        (r"(\d{4})-(\d{2})-(\d{2})", lambda m: _month(int(m[1]), int(m[2]), int(m[3]))),
        (r"(?:the )?day after tomorrow", lambda m: today + timedelta(days=2)),
        (r"tomorrow", lambda m: today + timedelta(days=1)),
        (rf"(?:a week from |a week on )({_DAY})", lambda m: today + timedelta(days=7 + ([d[:3] for d in DAYS].index(m[1][:3]) - today.weekday()) % 7)),
        (rf"(?:in )?{count} (days?|weeks?|months?)(?: from (?:now|today)| later)", lambda m: after(number(m[1]), m[2]) if number(m[1]) else None),
        (rf"in {count} (days?|weeks?|months?)(?:'? time)?", lambda m: after(number(m[1]), m[2]) if number(m[1]) else None),
        (rf"({_MONTH})\.? (?:the )?{_NTH}(?: (\d{{4}}))?(?![\d:])",
         lambda m: _month(int(m[3]), _mon(m[1]), int(m[2])) if m[3] else _next_date(_mon(m[1]), int(m[2]), today)),
        (rf"(?:the )?{_NTH} (?:of )?({_MONTH})(?: (\d{{4}}))?",
         lambda m: _month(int(m[3]), _mon(m[2]), int(m[1])) if m[3] else _next_date(_mon(m[2]), int(m[1]), today)),
        (r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?", lambda m: _month(int(m[3]), int(m[1]), int(m[2])) if m[3] else _next_date(int(m[1]), int(m[2]), today)),
        (r"the (\d{1,2})(?:st|nd|rd|th)", lambda m: next((x for k in range(3) if (x := _month(
            today.year + (today.month - 1 + k) // 12, (today.month - 1 + k) % 12 + 1, int(m[1]))) and x >= today), None)),
        (r"(?:the )?end of (?:the|this) week", lambda m: today + timedelta(days=(4 - today.weekday()) % 7)),
        (r"next weekend", lambda m: monday + timedelta(days=12)),
        (r"(?:this|the|on the) weekend", lambda m: today if today.weekday() >= 5 else monday + timedelta(days=5)),
        (rf"((?:next|this|coming|this coming) )?({_DAY})(?: next week)", lambda m: monday + timedelta(days=7 + [d[:3] for d in DAYS].index(m[2][:3]))),
        (rf"((?:next|this|coming|this coming) )?({_DAY})", weekday),
        (r"next week", lambda m: monday + timedelta(days=7)),
        (r"next month", lambda m: _month(today.year + today.month // 12, today.month % 12 + 1, 1)),
        (r"today|(?=\b(?:tonight|this (?:morning|afternoon|evening))\b)", lambda m: today),
    ]
    for pat, make in rules:
        m = re.search(rf"\b(?:{pat})" + ("" if pat.startswith("today|") else "(?![a-z0-9])"), t)
        if m:
            day = make(m)  # type: ignore[operator]
            return None if day is None else (day, " ".join((t[: m.start()] + " " + t[m.end():]).split()))
    return None


def _mon(name: str) -> int:
    return [x[:3] for x in _MONTHS].index(name[:3]) + 1


def parse_day(text: str, today: date) -> date | None:
    """A day by itself ("Friday", "in two weeks", "January 5th"), today or later; None if anything is left over."""
    got = find_day(text, today)
    if got is None:
        return None
    day, rest = got
    rest = re.sub(r"\b(?:on|by|at|due|before|sometime|" + "|".join(_PARTS) + r")\b", " ", rest)
    return day if day >= today and not rest.strip() else None


def _plain(t: str) -> str:
    """"half past nine" -> "9:30", "quarter to six" -> "5:45"."""
    def hour(w: str) -> int:
        return int(w) if w.isdigit() else _HOUR_WORDS.get(w, 0)

    def fix(m: re.Match) -> str:
        h = hour(m[2])
        if not 1 <= h <= 12:
            return m[0]
        return {"half past": f"{h}:30", "quarter past": f"{h}:15"}.get(m[1], f"{(h - 2) % 12 + 1}:45")

    return re.sub(r"\b(?:a )?(half past|quarter past|quarter to) (\w+)", fix, t)


def _dated(t: str, now: datetime) -> datetime | None:
    """A named day, a part of the day and a clock time, in any order, each optional but one."""
    got = find_day(t, now.date())
    named = got is not None
    day, rest = got if got is not None else (now.date(), t)
    part = next((p for p in _PARTS if re.search(rf"\b{p}\b", rest)), None)
    if part:
        rest = re.sub(rf"\b(?:in the |this |at the |at |by the |by |late |early )?{part}\b", " ", rest, count=1)
    rest = re.sub(r"^(?:(?:on|at|by|around|about|the|sometime)\b\s*)+|\s*\b(?:on|at|by|around|in the|in)$", "", " ".join(rest.split())).strip()
    if rest:
        c = _clock(rest)
        if c is None:
            return None
        h, mi, ap = c
        if ap is None and 1 <= h <= 12 and part != "night" and not re.match(r"0\d", rest):
            late = part in ("afternoon", "evening", "tonight", "end of the day", "end of day", "lunch", "lunchtime")
            ap = "pm" if late or (part not in ("morning", "first thing") and (h == 12 or h <= 6)) else "am"
        elif ap is None and part == "night" and h <= 12:
            ap = "pm" if h != 12 else None
    elif named or part:
        h, mi = _PARTS[part] if part else USUAL
        ap = None
        if named and day == now.date() and not part and "today" in t:
            return None                                       # only "today": ask for a time
    else:
        return None
    base = datetime(day.year, day.month, day.day, tzinfo=now.tzinfo)
    when = _at(base, h, mi, ap)
    if when <= now and day == now.date():
        if not named or (now.weekday() == 5 and "weekend" in t):
            when += timedelta(days=1)                         # "in the morning", said at night
        elif re.search(rf"\b{_DAY}\b", t):
            when += timedelta(days=7)                         # "Sunday at 9", said on Sunday at noon
    return when if now < when <= now + MAX_AHEAD else None


def parse_when(text: str, now: datetime) -> datetime | None:
    """When a reminder is for, in `now`'s clock; None if unclear or past."""
    t = _plain(" ".join(re.sub(r"(\d{4}-\d\d-\d\d)[tT]", r"\1 ", text or "").lower().replace(",", " ").split()))
    if t == "later today":
        soon = now + timedelta(hours=3)
        return soon.replace(second=0, microsecond=0) if soon.date() == now.date() and soon.hour < 22 else None
    return _simple(t, now) or _dated(re.sub(r"^remind me\s+", "", t), now)


def _simple(text: str, now: datetime) -> datetime | None:
    t = " ".join((text or "").lower().replace(",", " ").split())
    t = re.sub(r"^(?:remind me\s+)?", "", t)
    if not t:
        return None
    if t.startswith("in "):
        secs = parse_duration(t[3:])
        return now + timedelta(seconds=secs) if secs else None

    m = re.fullmatch(r"(tomorrow|today|tonight|this evening|this afternoon|this morning)"
                     r"(?:\s+(morning|evening|afternoon|night))?(?:\s+at\s+(.+))?", t)
    if m:
        word, part, clock_text = m.group(1), m.group(2), m.group(3)
    else:
        m = re.fullmatch(r"(?:at\s+)?(.+?)\s+(tomorrow|today|tonight)(?:\s+(morning|evening|afternoon|night))?", t)
        if m:
            clock_text, word, part = m.group(1), m.group(2), m.group(3)
    if m:
        day = now + timedelta(days=1) if word == "tomorrow" else now
        if clock_text is None:
            if word == "tomorrow" and part in (None, "morning"):
                return _at(day, 9, 0, "am")
            return None  # "tonight" alone: ask for a time
        c = _clock(clock_text)
        if c is None:
            return None
        h, mi, ap = c
        if ap is None and h <= 12:
            if word in ("tonight", "this evening", "this afternoon") or part in ("evening", "afternoon", "night"):
                ap = "pm"
            elif word == "this morning" or part == "morning":
                ap = "am"
            elif word == "tomorrow":
                ap = "am" if 7 <= h <= 11 else "pm"  # "tomorrow at 9" = 9 am, "at 3" = 3 pm
        if ap is not None or h > 12:
            when = _at(day, h, mi, ap)
        else:  # "today at 7": whichever 7 o'clock is next
            when = min((w for w in (_at(day, h % 12, mi, None), _at(day, h % 12 + 12, mi, None)) if w > now),
                       default=_at(day, h, mi, None))
        return when if now < when <= now + MAX_AHEAD else None

    m = re.fullmatch(r"(?:at\s+)?(.+)", t)
    c = _clock(m.group(1)) if m else None
    if c is None:
        return None
    h, mi, ap = c
    candidates = []
    if ap or h > 12 or h == 0:
        candidates.append(_at(now, h, mi, ap))
    elif 1 <= h <= 5:  # "at 3": 3 pm -- nobody means 3 am without saying so
        candidates.append(_at(now, h + 12, mi, None))
    else:  # "at 7": the next 7 o'clock, am or pm
        candidates += [_at(now, h % 12, mi, None), _at(now, h % 12 + 12, mi, None)]
    upcoming = sorted(c if c > now else c + timedelta(days=1) for c in candidates)
    return upcoming[0]


def say_when(when: datetime, now: datetime) -> str:
    """ "at 5:30 PM", "tomorrow at 9:00 AM", "on Friday at 9:00 AM", "in 10 minutes"."""
    delta = when - now
    if delta < timedelta(hours=1):
        mins = max(1, round(delta.total_seconds() / 60))
        return f"in {mins} minute{'s' if mins != 1 else ''}"
    clock = when.strftime("%I:%M %p").lstrip("0")
    if when.date() == now.date():
        return f"at {clock}"
    if when.date() == (now + timedelta(days=1)).date():
        return f"tomorrow at {clock}"
    if delta < timedelta(days=7):
        return f"on {when.strftime('%A')} at {clock}"
    return f"on {when.strftime('%B')} {when.day} at {clock}"
