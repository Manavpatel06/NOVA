"""Canvas through its calendar feed, for a school that doesn't allow access tokens (ADR 0038)."""
from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest

from nova.hub.canvas_feed import Feed, feed_host, load, make_skill, parse, save, say, upcoming

URL = "https://canvas.asu.edu/feeds/calendars/user_AbCdEf0123456789abcdef0123456789abcdef01.ics"
ICS = "\r\n".join([
    "BEGIN:VCALENDAR", "VERSION:2.0",
    "BEGIN:VEVENT", "DTSTAMP:20261128T000000Z", "UID:event-assignment-1",
    "DTSTART:20261201T065900Z", "SUMMARY:Homework 4\\, part B [CSE 576: Topics in Natural",
    "  Language Processing]", "URL:https://canvas.asu.edu/calendar?include_contexts=course_1", "END:VEVENT",
    "BEGIN:VEVENT", "UID:event-assignment-2", "DTSTART;VALUE=DATE:20261203", "SUMMARY:Project report [CSE 598]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:old", "DTSTART:20261101T065900Z", "SUMMARY:Old quiz [CSE 576]", "END:VEVENT",
    "BEGIN:VEVENT", "UID:far", "DTSTART:20270115T065900Z", "SUMMARY:Next term kickoff", "END:VEVENT",
    "BEGIN:VEVENT", "UID:broken", "DTSTART:not-a-date", "SUMMARY:Broken", "END:VEVENT",
    "END:VCALENDAR"])
NOW = datetime(2026, 11, 29, 18, 0, tzinfo=timezone.utc)


def test_only_a_real_feed_address_is_accepted_and_it_is_kept_private(tmp_path):
    assert feed_host(URL) == "canvas.asu.edu"
    for bad in ("http://canvas.asu.edu/feeds/calendars/user_abcdefgh.ics", "https://canvas.asu.edu/courses/1",
                "https://evil.example/feeds/calendars/../x.ics", "", "canvas feed"):
        assert feed_host(bad) is None
        with pytest.raises(ValueError):
            save(tmp_path / "f.json", bad)
    save(tmp_path / "f.json", URL)
    assert load(tmp_path / "f.json") == URL
    assert os.name == "nt" or (tmp_path / "f.json").stat().st_mode & 0o077 == 0
    assert load(tmp_path / "missing.json") is None


def test_the_feed_is_read_into_titles_courses_and_times():
    items = parse(ICS)
    assert [i.title for i in items] == ["Old quiz", "Homework 4, part B", "Project report", "Next term kickoff"]
    hw = items[1]
    assert hw.course == "CSE 576: Topics in Natural Language Processing" and not hw.all_day
    assert hw.due.astimezone(timezone.utc) == datetime(2026, 12, 1, 6, 59, tzinfo=timezone.utc)
    assert items[2].all_day and items[2].course == "CSE 598"
    week = upcoming(items, NOW, 7)
    assert [i.title for i in week] == ["Homework 4, part B", "Project report"]
    assert upcoming(items, NOW, 1) == []


def test_what_nova_says():
    items = upcoming(parse(ICS), NOW, 7)
    text = say(items, NOW.astimezone(), 7)
    assert text.startswith("2 things are due on Canvas in the next 7 days: Homework 4, part B for CSE 576")
    assert "Project report for CSE 598" in text
    assert say([], NOW, 1) == "Nothing is due on Canvas today."


async def test_the_skill_reads_through_the_gate_and_is_marked_as_outside_text(tmp_path):
    fetched = []
    save(tmp_path / "f.json", URL)
    feed = Feed(tmp_path / "f.json", lambda url: fetched.append(url) or ICS.encode(), now=lambda: NOW.astimezone())
    spec = make_skill(feed)["canvas_due"]
    assert spec.untrusted_output and spec.tier.name == "READ"
    reply = await spec.handler(None, days=7)
    assert reply.success and "Homework 4" in reply.text and fetched == [URL]
    await spec.handler(None, days=2)
    assert fetched == [URL]                         # read once, kept for a few minutes
    assert feed.due_count(7) == 2


async def test_no_feed_or_a_failing_feed_is_one_honest_answer(tmp_path):
    none = make_skill(Feed(tmp_path / "none.json", lambda url: b""))["canvas_due"]
    reply = await none.handler(None)
    assert not reply.success and "connect canvas-feed" in reply.text

    def boom(url):
        raise OSError("unreachable")

    save(tmp_path / "f.json", URL)
    feed = Feed(tmp_path / "f.json", boom)
    reply = await make_skill(feed)["canvas_due"].handler(None)
    assert not reply.success and URL not in reply.text and "Canvas" in reply.text
    assert feed.due_count(2) is None
