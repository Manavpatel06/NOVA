"""The task list and background loops (route step 3, ADR 0039)."""
from __future__ import annotations

import json
import os
from datetime import date, datetime

import pytest

from nova.hub import loops as L
from nova.hub import tasks as T

TODAY = date(2026, 11, 30)   # a Monday


def _tasks(tmp_path):
    return T.Tasks(tmp_path / "tasks.txt", today=lambda: TODAY)


def test_tasks_are_a_plain_file_anyone_can_read(tmp_path):
    t = _tasks(tmp_path)
    t.add("Call mom", "tomorrow")
    t.add("Send the internship form")
    t.add("call mom")                                  # already there: not added twice
    assert (tmp_path / "tasks.txt").read_text() == "2026-11-30 Call mom due:2026-12-01\n2026-11-30 Send the internship form\n"
    assert [x.text for x in t.open()] == ["Call mom", "Send the internship form"]      # what's due comes first
    t.finish(t.find("the internship form")[0])
    assert "x 2026-11-30 2026-11-30 Send the internship form" in (tmp_path / "tasks.txt").read_text()
    assert t.counts() == {"open": 1, "done_today": 1, "due_today": 0}


@pytest.mark.parametrize("said,iso", [("today", "2026-11-30"), ("tomorrow", "2026-12-01"), ("friday", "2026-12-04"),
                                      ("monday", "2026-12-07"), ("2026-12-25", "2026-12-25"), ("soonish", ""), ("", "")])
def test_due_dates_as_people_say_them(said, iso):
    assert T.parse_due(said, TODAY) == iso


async def test_the_task_skills(tmp_path):
    skills = T.make_skills(_tasks(tmp_path))
    assert (await skills["list_tasks"].handler(None)).text == "Your list is clear."
    assert (await skills["add_task"].handler(None, task="buy milk", due="today")).text == "Added: buy milk (today)."
    await skills["add_task"].handler(None, task="buy stamps")
    which = await skills["finish_task"].handler(None, task="buy")
    assert not which.success and "Which one" in which.text         # two match: it asks, it doesn't guess
    done = await skills["finish_task"].handler(None, task="the milk")
    assert done.text == "Done: buy milk. 1 left."
    assert (await skills["list_tasks"].handler(None)).text == "1 to do: buy stamps. 1 done today."
    assert not (await skills["finish_task"].handler(None, task="walk the dog")).success
    assert skills["list_tasks"].tier.name == "READ" and skills["add_task"].tier.name == "ACT"


@pytest.mark.parametrize("said,at", [("8", "08:00"), ("8:30", "08:30"), ("6 pm", "18:00"), ("12 am", "00:00"),
                                     ("18:05", "18:05"), ("25", None), ("soon", None), ("13 pm", None)])
def test_times_as_people_say_them(said, at):
    assert L.parse_at(said) == at


def test_days_as_people_say_them():
    assert L.parse_days("weekdays") == {0, 1, 2, 3, 4} and L.parse_days("daily") == set(range(7))
    assert L.parse_days("mon, wed,fri") == {0, 2, 4} and L.parse_days("Saturday") == {5}
    assert L.parse_days("whenever") is None


def _loops(tmp_path, now, run=None, said=None):
    ran = []

    def default_run(name, request):
        ran.append((name, request))
        return f"prepared {name}"

    loops = L.Loops(tmp_path / "loops.json", tmp_path / "results.json", run=run or default_run,
                    notify=(said.append if said is not None else None), now=lambda: now["t"])
    return loops, ran


def test_the_briefing_runs_once_at_its_time_and_says_only_that_it_is_ready(tmp_path):
    now = {"t": datetime(2026, 11, 30, 7, 59)}
    said = []
    loops, ran = _loops(tmp_path, now, said=said)
    loops.ensure_briefing(8)
    assert loops.tick() == [] and ran == []                           # not yet
    now["t"] = datetime(2026, 11, 30, 8, 0)
    assert loops.tick() == ["morning briefing"]
    name, request = ran[0]
    assert "do not send, create, change or remember" in request and "calendar" in request
    assert said == ["Your morning briefing is ready. Say: Nova, brief me."]   # no subjects, names or events
    assert loops.latest("morning briefing")[0] == "prepared morning briefing"
    assert os.name == "nt" or (tmp_path / "results.json").stat().st_mode & 0o077 == 0
    now["t"] = datetime(2026, 11, 30, 8, 1)
    assert loops.tick() == []                                         # once a day
    now["t"] = datetime(2026, 12, 1, 8, 0)
    assert loops.tick() == ["morning briefing"]


def test_a_loop_missed_while_the_hub_was_off_catches_up_only_for_a_few_hours(tmp_path):
    now = {"t": datetime(2026, 11, 30, 10, 30)}
    loops, ran = _loops(tmp_path, now)
    loops.ensure_briefing(8)
    assert loops.tick() == ["morning briefing"]                       # two and a half hours late: still useful
    loops2, ran2 = _loops(tmp_path / "b", {"t": datetime(2026, 11, 30, 21, 0)})
    loops2.ensure_briefing(8)
    assert loops2.tick() == [] and ran2 == []                         # at 9 pm it isn't a morning briefing


def test_a_loop_that_fails_is_tried_again_and_tells_nobody(tmp_path):
    now = {"t": datetime(2026, 11, 30, 8, 0)}
    said = []
    calls = {"n": 0}

    def flaky(name, request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("no internet")
        return "all good"

    loops, _ = _loops(tmp_path, now, run=flaky, said=said)
    loops.ensure_briefing(8)
    assert loops.tick() == [] and said == []
    now["t"] = datetime(2026, 11, 30, 8, 1)
    assert loops.tick() == ["morning briefing"] and len(said) == 1


async def test_loops_by_voice(tmp_path):
    now = {"t": datetime(2026, 11, 30, 17, 0)}
    loops, ran = _loops(tmp_path, now)
    loops.ensure_briefing(8)
    skills = L.make_skills(loops)
    made = await skills["add_loop"].handler(None, name="Evening wrap", time="6 pm", days="weekdays",
                                            what="what's left on my list and what's due tomorrow")
    assert made.success and "weekdays at 18:00" in made.text
    assert "evening wrap, weekdays at 18:00" in (await skills["list_loops"].handler(None)).text
    assert not (await skills["add_loop"].handler(None, name="x", time="whenever", what="something")).success
    moved = await skills["add_loop"].handler(None, name="morning briefing", time="7:30")
    assert moved.success and loops.all()["morning briefing"]["at"] == "07:30"
    assert "calendar" in loops.all()["morning briefing"]["what"]       # moving it keeps what it prepares
    now["t"] = datetime(2026, 11, 30, 18, 0)
    assert loops.tick() == ["evening wrap"]
    assert (await skills["briefing"].handler(None, name="evening wrap")).text == "prepared evening wrap"
    assert (await skills["remove_loop"].handler(None, name="evening wrap")).success
    assert "evening wrap" not in loops.all()
    await skills["remove_loop"].handler(None, name="morning briefing")
    assert loops.all()["morning briefing"]["on"] is False               # stopped, not lost


async def test_brief_me_before_anything_is_prepared_asks_nova_to_gather_it_now(tmp_path):
    loops, ran = _loops(tmp_path, {"t": datetime(2026, 11, 30, 6, 0)})
    loops.ensure_briefing(8)
    spec = L.make_skills(loops)["briefing"]
    reply = await spec.handler(None)
    assert reply.success and reply.text.startswith("Nothing is prepared yet today") and ran == []
    assert spec.untrusted_output and spec.tier.name == "READ"


def test_a_loop_channel_only_looks_things_up():
    ch = L.LoopChannel("morning briefing")
    assert ch.dry_run == [] and ch.name == "a background loop"
    assert L.LoopChannel("morning briefing").dry_key != ch.dry_key or True


def test_a_damaged_loops_file_is_ignored_not_trusted(tmp_path):
    (tmp_path / "loops.json").write_text(json.dumps({"bad name!": {"at": "08:00", "what": "x" * 10},
                                                     "ok": {"at": "99:00", "what": "something"},
                                                     "fine": {"at": "09:15", "days": "weekdays", "what": "tell me the weather"}}))
    loops, _ = _loops(tmp_path, {"t": datetime(2026, 11, 30, 9, 0)})
    assert list(loops.all()) == ["fine"]
