"""Focus mode and NOVA speaking first (route step 5, ADR 0043)."""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time

import pytest

from nova import focus_watch as W
from nova.ears import Ears
from nova.hub import focus as F
from nova.hub import talk as T
from nova.hub.devices import Devices
from nova.hub.face import Face
from nova.security.tiers import Tier


# --- the laptop decides work / off / away, and only numbers leave --------------------------

@pytest.mark.parametrize("exe,title,kind", [
    ("code.exe", "focus.py - NOVA - Visual Studio Code", "work"),
    ("brave.exe", "CSE 575 HW03 - Canvas - Brave", "work"),
    ("brave.exe", "(3) Funny cat fails - YouTube - Brave", "video"),            # a video: NOVA asks him (ADR 0043)
    ("brave.exe", "But what is a neural network? | 3Blue1Brown - YouTube - Brave", "work"),
    ("brave.exe", "Bayes theorem, the geometry of changing beliefs - YouTube - Brave", "video"),
    ("brave.exe", "Gradient descent explained - YouTube - Brave", "work"),          # a lecture is work
    ("brave.exe", "CSE 575 Lecture 12 - YouTube - Brave", "work"),
    ("chrome.exe", "Instagram - Google Chrome", "off"),
    ("brave.exe", "r/ASU - Reddit - Brave", "off"),
    ("brave.exe", "Home / X - Brave", "off"),
    ("brave.exe", "Xcode tips - Brave", "work"),
    ("discord.exe", "#general | Friends", "off"),
    ("winword.exe", "My YouTube essay.docx - Word", "work"),                         # the word in a document isn't the site
    ("", "", "work"),
])
def test_what_counts_as_drifting(exe, title, kind):
    assert W.classify(exe, title) == kind


def test_the_watcher_hands_over_numbers_and_nothing_else():
    front = {"w": ("brave.exe", "Secret project plan - Brave"), "idle": 0.0}
    watch = W.FocusWatch(front=lambda: front["w"], idle_s=lambda: front["idle"], period_s=5.0)
    assert watch.take() == {}                           # not watching: nothing to say
    watch._on = True                                    # (no thread in the test: look() by hand)
    for _ in range(6):
        watch.look()
    front["w"] = ("brave.exe", "Reels - Instagram - Brave")
    for _ in range(3):
        watch.look()
    front["w"] = ("brave.exe", "Something long - YouTube - Brave")
    front["idle"] = 500.0                               # watching a video: no keys or mouse, but he is there
    watch.look()
    front["w"] = ("code.exe", "focus.py - Visual Studio Code")
    watch.look()                                        # an editor nobody has touched for minutes: he walked away
    got = watch.take()
    assert got == {"work": 30, "off": 15, "video": 5, "away": 5}
    assert "Secret" not in json.dumps(got) and "Instagram" not in json.dumps(got)
    assert watch.take() == {}                           # counted once


def test_a_laptop_that_cannot_see_its_windows_counts_nothing():
    def broken():
        raise OSError("no window system")

    watch = W.FocusWatch(front=broken, idle_s=lambda: 0.0)
    watch._on = True
    watch.look()
    watch.look()
    assert watch.take() == {}


def test_it_only_looks_while_a_session_is_on():
    looks = []
    watch = W.FocusWatch(front=lambda: looks.append(1) or ("code.exe", "x"), idle_s=lambda: 0.0, period_s=0.01)
    time.sleep(0.05)
    assert looks == []
    watch.set(True)
    time.sleep(0.08)
    watch.set(False)
    seen = len(looks)
    assert seen >= 2
    time.sleep(0.05)
    assert len(looks) <= seen + 1                       # stopped


# --- the session on the hub ---------------------------------------------------------------

def _focus(tmp_path, now, said=None, logged=None):
    return F.Focus(tmp_path / "focus.json", now=lambda: now["t"], say=(said.append if said is not None else None),
                   log=(lambda what, n: logged.append((what, n))) if logged is not None else None)


@pytest.mark.parametrize("said,minutes", [("", 25), ("45", 45), ("45 minutes", 45), ("an hour", 60), ("an hour and a half", 90),
                                          ("2 hours", 120), ("half an hour", 30), ("a pomodoro", 25), ("3", None),
                                          ("900", None), ("a while", None)])
def test_how_long_as_people_say_it(said, minutes):
    assert F.parse_minutes(said) == minutes


def test_a_session_that_stays_on_task(tmp_path):
    now, said, logged = {"t": 1000.0}, [], []
    f = _focus(tmp_path, now, said, logged)
    f.start(25, "the lab report")
    assert f.active() and f.state() == {"left": 1500, "what": "the lab report", "off": False}
    for _ in range(50):
        now["t"] += 30
        f.report({"work": 30})
    assert f.tick() == "That's time. 25 minutes on the lab report, all of it on task."
    assert said == ["That's time. 25 minutes on the lab report, all of it on task."] and logged == [("focus", 25)]
    assert not f.active() and f.state() is None and f.tick() is None
    assert not (tmp_path / "focus.json").exists()


def test_three_minutes_of_drifting_gets_one_nudge_and_not_another_for_five(tmp_path):
    now, said = {"t": 0.0}, []
    f = _focus(tmp_path, now, said)
    f.start(60, "the lab report")
    for _ in range(5):                                  # 2.5 minutes off: nothing yet
        now["t"] += 30
        f.report({"off": 30})
    assert said == [] and f.state()["off"] is True      # but the face already shows it
    now["t"] += 30
    f.report({"off": 30})
    assert said == ["Hey, that's 3 minutes off the lab report."]
    for _ in range(8):                                  # four more minutes off: quiet (said less than five minutes ago)
        now["t"] += 30
        f.report({"off": 30})
    assert len(said) == 1
    for _ in range(3):
        now["t"] += 30
        f.report({"off": 30})
    assert len(said) == 2 and said[1].startswith("Still drifting.")


def test_getting_back_to_work_resets_it_and_being_away_is_neither(tmp_path):
    now, said = {"t": 0.0}, []
    f = _focus(tmp_path, now, said)
    f.start(60, "")
    for seconds in ({"off": 30}, {"off": 30}, {"off": 30}, {"off": 30}, {"away": 30}, {"away": 30}, {"work": 30},
                    {"off": 30}, {"off": 30}, {"off": 30}, {"off": 30}, {"off": 30}):
        now["t"] += 30
        f.report(seconds)
    assert said == []                                   # never three minutes in a row
    assert f.status() == "54 minutes left. 5 minutes off task so far."
    assert f.state()["off"] is True


def test_nudges_stop_after_a_few(tmp_path):
    now, said = {"t": 0.0}, []
    f = _focus(tmp_path, now, said)
    f.start(240, "thesis")
    for _ in range(400):
        now["t"] += 30
        f.report({"off": 30})
    assert len(said) == F.MAX_NUDGES and said[-1].startswith("Last one from me")


def test_stopping_early_and_a_session_with_no_laptop(tmp_path):
    now, logged = {"t": 0.0}, []
    f = _focus(tmp_path, now, logged=logged)
    assert f.stop() is None
    f.start(45, "reading")
    assert f.status() == "45 minutes left on reading. I can't see the laptop, so I'm only keeping time."
    now["t"] += 600
    assert f.stop() == "Stopped. 10 minutes on reading."
    assert logged == [("focus", 10)]
    f.start(30, "")
    for _ in range(20):
        now["t"] += 30
        f.report({"work": 15, "off": 15} if _ % 2 else {"off": 30})
    assert f.stop() == "Stopped. 3 minutes of 10 minutes; the rest wandered."


def test_a_session_survives_a_restart_and_bad_reports_are_ignored(tmp_path):
    now = {"t": 5000.0}
    f = _focus(tmp_path, now)
    f.start(30, "the essay")
    f.report({"work": 30, "off": "lots", "title": "Secret - Brave", "away": -5})
    f.report("nonsense")
    f.report({"work": 99999})                           # one check-in never counts for more than two minutes
    if sys.platform != "win32":
        assert oct(os.stat(tmp_path / "focus.json").st_mode & 0o777) == "0o600"
    assert "Secret" not in (tmp_path / "focus.json").read_text()
    again = _focus(tmp_path, now)
    assert again.active() and again.state()["what"] == "the essay"
    assert again._s["work"] == 150.0
    (tmp_path / "focus.json").write_text("{broken")
    assert not _focus(tmp_path, now).active()


async def test_the_focus_skills(tmp_path):
    now, kicked = {"t": 0.0}, []
    f = _focus(tmp_path, now)
    skills = F.make_skills(f, watching=lambda: True, on_change=lambda: kicked.append(1))
    assert skills["start_focus"].tier is Tier.ACT and skills["focus_status"].tier is Tier.READ
    assert (await skills["focus_status"].handler(None)).text == "No focus session is on."
    out = await skills["start_focus"].handler(None, minutes="45 minutes", on="the lab report")
    assert out.text == "Okay, 45 minutes on the lab report. I'll say something if you drift." and kicked == [1]
    assert not (await skills["start_focus"].handler(None, minutes="two")).success
    now["t"] += 44 * 60 + 30                              # half a minute left: ending it needs no question
    assert (await skills["stop_focus"].handler(None)).text.startswith("Stopped.") and kicked == [1, 1]
    assert not (await skills["stop_focus"].handler(None)).success
    blind = F.make_skills(f, watching=lambda: False)
    assert "can't see the laptop" in (await blind["start_focus"].handler(None)).text


# --- the link: the laptop is told when to look, and tells back three numbers ---------------

def test_the_check_in_carries_the_report_one_way_and_the_flag_the_other(tmp_path):
    now = {"t": 0.0}
    f = _focus(tmp_path, now)
    devices = Devices()
    devices.on_poll = lambda name, body: f.report(body.get("focus")) if name == "laptop" else None
    devices.extra = lambda name: {"focus": f.active()} if name == "laptop" else {}
    assert devices.poll({"device": "laptop", "wait": 0}) == {"jobs": [], "focus": False}
    f.start(25, "x")
    assert devices.poll({"device": "laptop", "wait": 0, "focus": {"work": 20, "off": 5}}) == {"jobs": [], "focus": True}
    assert f._s["work"] == 20.0 and f._s["off"] == 5.0
    assert devices.poll({"device": "tablet", "wait": 0, "focus": {"off": 60}}) == {"jobs": []}     # only the laptop counts
    assert f._s["off"] == 5.0
    devices.on_poll = lambda name, body: 1 / 0                                       # a broken hook never breaks the link
    assert devices.poll({"device": "laptop", "wait": 0})["jobs"] == []


def test_a_waiting_check_in_is_answered_at_once_when_a_session_starts():
    devices = Devices()
    devices.extra = lambda name: {"focus": True}
    devices.poll({"device": "laptop", "wait": 0})
    got = {}
    t = threading.Thread(target=lambda: got.update(devices.poll({"device": "laptop", "wait": 20})))
    t0 = time.monotonic()
    t.start()
    time.sleep(0.1)
    devices.kick("laptop")
    t.join(5)
    assert got == {"jobs": [], "focus": True} and time.monotonic() - t0 < 3


# --- NOVA speaks first ----------------------------------------------------------------------

class _Voice:
    def __init__(self):
        self.spoken = []

    def missing(self):
        return []

    def ready(self):
        return True

    def warm_up(self):
        pass

    def transcribe_scored(self, pcm):
        return pcm.decode(), 0.0

    def speak(self, text):
        self.spoken.append(text)
        return b"RIFF" + text.encode()

    speak_later = speak


class _Assistant:
    def __init__(self):
        from nova.config import Config

        self.config = Config()
        self.heard = []

    async def turn(self, text, channel):
        self.heard.append(text)
        return "Okay."


def _laptop(devices, talk, played, take=True):
    """A stand-in for NOVA Link: checks in, plays what it is told to say."""
    stop = threading.Event()
    ears = Ears(lambda pcm: {}, play=lambda data: played.append(data), more=lambda sid, part: talk.more({"id": sid, "part": part}))
    threading.Thread(target=ears._worker, args=(stop,), daemon=True).start()

    def run():
        while not stop.is_set():
            out = devices.poll({"device": "laptop", "wait": 0.2})
            for job in out["jobs"]:
                ok = job["kind"] == "say" and take and ears.say(job["params"]["id"], job["params"]["parts"])
                devices.result({"device": "laptop", "id": job["id"], "text": "", "success": bool(ok)})

    threading.Thread(target=run, daemon=True).start()
    return stop, ears


def _wait(cond, s=10.0):
    until = time.monotonic() + s
    while time.monotonic() < until:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_nova_says_a_line_first_on_the_laptop_and_he_can_answer_without_its_name():
    devices, played = Devices(), []
    face = Face()
    talk = T.Talk(_Assistant(), _Voice(), face, None)
    talk.devices = devices
    stop, _ = _laptop(devices, talk, played)
    try:
        assert _wait(lambda: devices.online("laptop"))
        line = "Hey, that's 3 minutes off the lab report."
        assert talk.announce("laptop", line) is True
        assert _wait(lambda: b"".join(played) == b"RIFFHey, that's 3 minutes off the lab report." or len(played) >= 1)
        assert _wait(lambda: b"".join(p[4:] + b" " for p in played).decode().strip() == line)   # every piece, in order
        assert face.state()["said"] == line
        session = talk._session("device-laptop")
        assert session.convo_until > time.monotonic() and session.recent[-1] == ("NOVA", line)
        # its own line coming back through the mic is still not a command
        assert talk.hear({"device": "laptop", "audio": base64.b64encode(line.encode()).decode()}) == {"ignored": True}
    finally:
        stop.set()


def test_a_line_nobody_can_take_is_not_said_and_its_voice_is_not_made():
    devices = Devices()
    talk = T.Talk(_Assistant(), _Voice(), None, None)
    talk.devices = devices
    assert talk.announce("laptop", "hello") is False                  # no laptop
    stop, _ = _laptop(devices, talk, [], take=False)                  # a laptop that says "not now"
    try:
        assert _wait(lambda: devices.online("laptop"))
        assert talk.announce("laptop", "Still drifting. Ten minutes left.", wait_s=3) is False
        assert all(job["cancelled"] for job in talk._speech.values())
        assert talk.announce("laptop", "") is False
    finally:
        stop.set()


def test_the_ears_do_not_talk_over_him():
    ears = Ears(lambda pcm: {}, play=lambda data: None, more=lambda s, p: {"audio": ""})
    ears._busy.set()                                                  # he is being heard or answered
    assert ears.say("job", 2) is False
    ears._busy.clear()
    ears._cut = "voice"                                               # he just cut NOVA off
    assert ears.say("job", 2) is False
    ears._cut = None
    assert Ears(lambda pcm: {}, play=lambda data: None).say("job", 2) is False     # no way to fetch the sound
    assert ears.say("job", 0) is False and ears.say("job", 2) is True


# --- end to end: drift on the laptop -> the hub -> a line said on the laptop ------------------

def test_drifting_for_three_minutes_is_said_out_loud_on_the_laptop(tmp_path):
    devices, played = Devices(), []
    talk = T.Talk(_Assistant(), _Voice(), Face(), None)
    talk.devices = devices
    now = {"t": 0.0}

    def say_first(text):
        threading.Thread(target=lambda: talk.announce("laptop", text), daemon=True).start()

    f = F.Focus(tmp_path / "focus.json", now=lambda: now["t"], say=say_first)
    devices.on_poll = lambda name, body: f.report(body.get("focus"))
    devices.extra = lambda name: {"focus": f.active()}
    talk.face.focus = f.state
    stop, _ = _laptop(devices, talk, played)
    try:
        assert _wait(lambda: devices.online("laptop"))
        f.start(45, "the lab report")
        for _ in range(6):                                            # the laptop's own check-ins carry the numbers
            now["t"] += 30
            assert devices.poll({"device": "laptop", "wait": 0, "focus": {"off": 30}})["focus"] is True
        assert _wait(lambda: b"lab report." in b"".join(played))
        assert talk.face.state()["focus"] == {"left": 45 * 60 - 180, "what": "the lab report", "off": True}
    finally:
        stop.set()


# --- ending early is asked about; starting is his own words (Manav, 2026-11-30) ---------------

class _Ctx:
    def __init__(self, said):
        self.said = said


async def test_ending_a_session_early_asks_first_and_only_his_next_sentence_answers(tmp_path):
    now, kicked = {"t": 0.0}, []
    f = _focus(tmp_path, now)
    stop = F.make_skills(f, on_change=lambda: kicked.append(1))["stop_focus"]
    f.start(45, "the lab report")
    now["t"] += 25 * 60
    first = await stop.handler(_Ctx("stop the focus session"))
    assert first.success and first.text.startswith("You've got 20 minutes left on the lab report. End it now?")
    assert f.active() and kicked == []                              # nothing ended
    again = await stop.handler(_Ctx("stop the focus session"))      # NOVA's brain calling twice in the same turn
    assert again.text.startswith("You've got 20 minutes left") and f.active()
    now["t"] += 3
    done = await stop.handler(_Ctx("yes"))                          # his answer
    assert done.text == "Stopped. 25 minutes on the lab report." and not f.active() and kicked == [1]


async def test_no_answer_or_a_no_leaves_the_session_running(tmp_path):
    now = {"t": 0.0}
    f = _focus(tmp_path, now)
    stop = F.make_skills(f)["stop_focus"]
    f.start(45, "")
    await stop.handler(_Ctx("end focus"))
    now["t"] += 200                                                 # he said no (nothing is called), minutes pass
    late = await stop.handler(_Ctx("okay end it"))
    assert late.text.startswith("You've got 42 minutes left. End it now?") and f.active()      # the old question had lapsed
    now["t"] += 5
    assert (await stop.handler(_Ctx("okay end it"))).text.startswith("You've got") and f.active()   # the same words at once: not an answer
    now["t"] += 9
    assert (await stop.handler(_Ctx("okay end it"))).text.startswith("Stopped.")                    # the same words again, later: a yes


def test_starting_focus_is_his_own_words_and_stopping_never_needs_nova_confirm(tmp_path):
    from nova.security.ownwords import his_own

    skills = F.make_skills(_focus(tmp_path, {"t": 0.0}))
    start, stop = skills["start_focus"], skills["stop_focus"]
    assert his_own(start, {"minutes": "45", "on": "the lab report"}, "focus for 45 minutes on the lab report")
    assert his_own(start, {"minutes": "25", "on": ""}, "let's do a pomodoro")
    assert not his_own(start, {"minutes": "240", "on": "replying to the vendor about the invoice"}, "anything from my professor")
    assert his_own(stop, {}, "I'm done") and not his_own(stop, {}, "")


def test_the_face_page_reloads_itself_after_the_hub_restarts():
    """2026-12-02: the focus ring never showed: the hub's screen had kept the page from before the update."""
    from pathlib import Path

    first, again = Face(), Face()
    assert first.state()["build"] == first.state()["build"]          # steady while the hub runs
    assert first.state()["build"] != again.state()["build"]          # new after a restart
    page = (Path(T.__file__).parent / "face.html").read_text(encoding="utf-8")
    assert "s.build !== pageBuild" in page and "location.reload()" in page


def test_the_face_pages_script_parses(tmp_path):
    """2026-12-02: a variable named like a function already in the page ("build") stopped the whole
    script, and the hub's screen went blank. Any browser would refuse it; node says why."""
    import re
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if node is None:
        pytest.skip("node isn't installed here")
    page = (Path(T.__file__).parent / "face.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", page, re.S)
    assert scripts
    for n, code in enumerate(scripts):
        f = tmp_path / f"face{n}.js"
        f.write_text(code, encoding="utf-8")
        out = subprocess.run([node, "--check", str(f)], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr


# --- videos: NOVA asks instead of guessing (2026-12-02) ---------------------------------------

def test_a_video_it_cannot_place_gets_a_question_not_a_nudge(tmp_path):
    now, said = {"t": 0.0}, []
    f = _focus(tmp_path, now, said)
    f.start(60, "the lab report")
    for _ in range(12):                                 # six minutes of a video
        now["t"] += 30
        f.report({"video": 30})
    assert said == ["Quick one: is the video you're watching for the lab report? If it is, I'll leave videos alone for this session."]
    assert f.state()["off"] is False and f._s["off"] == 0.0 and f._s["work"] == 0.0     # neither, until he says
    for _ in range(20):                                 # unanswered: asked once more after ten minutes, then left alone
        now["t"] += 30
        f.report({"video": 30})
    for _ in range(60):
        now["t"] += 30
        f.report({"video": 30})
    assert len(said) == 2


def test_his_answer_decides_how_videos_count(tmp_path):
    now, said = {"t": 0.0}, []
    f = _focus(tmp_path, now, said)
    f.start(60, "the lab report")
    assert f.set_videos(True)
    for _ in range(20):
        now["t"] += 30
        f.report({"video": 30})
    assert said == [] and f._s["work"] == 600.0 and f.state()["off"] is False
    assert f.set_videos(False)
    for _ in range(6):
        now["t"] += 30
        f.report({"video": 30})
    assert said == ["Hey, that's 3 minutes off the lab report."]
    again = _focus(tmp_path, now)
    assert again._s["videos"] == "off"                 # kept across a restart
    f.stop()
    assert not f.set_videos(True)


async def test_he_can_say_so_up_front_or_answer_by_voice(tmp_path):
    from nova.security.ownwords import his_own

    now = {"t": 0.0}
    f = _focus(tmp_path, now)
    skills = F.make_skills(f)
    await skills["start_focus"].handler(None, minutes="an hour", on="statistics", videos="yes")
    assert f._s["videos"] == "ok"
    await skills["start_focus"].handler(None, minutes="an hour", on="statistics")
    assert f._s["videos"] is None
    out = await skills["focus_videos"].handler(None, ok="yes")
    assert out.text == "Got it, videos count as work this session." and f._s["videos"] == "ok"
    assert (await skills["focus_videos"].handler(None, ok="no")).text == "Okay, videos count as drifting this session."
    assert skills["focus_videos"].tier is Tier.ACT
    assert his_own(skills["focus_videos"], {"ok": "yes"}, "yes it's for my class")          # no "Nova, confirm"


def test_novas_question_is_in_the_brains_history_so_a_plain_yes_has_context():
    noted = []

    class _Brain:
        def note(self, said, reply):
            noted.append((said, reply))

    devices, played = Devices(), []
    assistant = _Assistant()
    assistant.brain = _Brain()
    talk = T.Talk(assistant, _Voice(), Face(), None)
    talk.devices = devices
    stop, _ = _laptop(devices, talk, played)
    try:
        assert _wait(lambda: devices.online("laptop"))
        assert talk.announce("laptop", "Quick one: is the video you're watching for statistics?")
        assert noted == [("(NOVA said this to Manav by itself)", "Quick one: is the video you're watching for statistics?")]
    finally:
        stop.set()


def test_the_face_has_a_countdown_that_ticks_between_the_hubs_updates():
    """2026-12-03: "a live counter near the ring". The page counts down by its own clock every second
    (the hub only says how many seconds are left), beside the ring, and goes away with the session."""
    from pathlib import Path

    page = (Path(T.__file__).parent / "face.html").read_text(encoding="utf-8")
    assert 'id="count"' in page and "function clockText" in page
    assert "focusEnd - now" in page                                   # ticks from the page's own clock
    assert 'countEl.style.display = "none"' in page                   # hidden when no session is on
    assert "tabular-nums" in page                                     # digits don't jiggle as they change
