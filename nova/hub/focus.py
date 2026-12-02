"""Focus mode (route step 5, ADR 0043): "Nova, focus for 45 minutes on the lab report".

The hub keeps the session: how long, on what, how much of it was on task. The laptop
helper tells it, in each check-in, how many seconds the window in front was work, a
distraction, or nobody there (nova/focus_watch.py). That is all the hub ever learns:
three numbers. Window titles, sites and app names never leave the laptop, and the
laptop only looks while a session is on.

Drift for three minutes and NOVA says so, out loud on the laptop (a nudge, at most a
few a session, never twice in five minutes). At the end it says how it went and writes
the minutes in the habit log.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from nova.security.tiers import Tier

MIN_MINUTES, MAX_MINUTES, DEFAULT_MINUTES = 5, 240, 25
NUDGE_AFTER_S = 180.0      # this long off task in a row before NOVA says anything
NUDGE_GAP_S = 300.0        # and not again for this long
MAX_NUDGES = 4
OFF_SHOWN_S = 60.0         # the face turns red after a minute off task
ASK_BELOW_S = 60.0         # ending with more than this left: NOVA asks first (Manav, 2026-11-30)
ASK_KEPT_S = 90.0          # how long its "end it now?" waits for his yes
ASK_SAME_S = 8.0           # the same words again this much later count as a yes too
MAX_REPORT_S = 120.0       # one check-in never counts for more than this
KINDS = ("work", "off", "away", "video")
ASK_VIDEO_AFTER_S = 180.0  # this long watching a video NOVA can't place before it asks whether it's for the work
ASK_VIDEO_AGAIN_S = 600.0  # unanswered: asked once more after this long, then left alone
MAX_VIDEO_ASKS = 2
NEVER = -1e12              # "no nudge yet", as a time


def parse_minutes(said: Any) -> int | None:
    """"45", "45 minutes", "an hour", "an hour and a half", "2 hours" -> minutes."""
    s = str(said if said is not None else "").lower().strip()
    if not s:
        return DEFAULT_MINUTES
    m = re.search(r"\d+(?:\.\d+)?", s)
    n = float(m.group()) if m else None
    if "hour" in s:
        total = (n if n is not None else 1.0) * 60 + (30 if "half" in s else 0)
        if "half an hour" in s or "half hour" in s:
            total = 30
    elif n is not None:
        total = n
    elif "half" in s:
        total = 30
    elif "pomodoro" in s:
        total = 25
    else:
        return None
    return int(round(total)) if MIN_MINUTES <= total <= MAX_MINUTES else None


def _minutes(seconds: float) -> str:
    n = int(seconds / 60 + 0.5)
    return "a minute" if n == 1 else f"{n} minutes"


class Focus:
    def __init__(self, path: Path, *, say: Callable[[str], Any] | None = None,
                 log: Callable[[str, Any], Any] | None = None, now: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._say = say            # speak a line to him (best effort)
        self._log = log            # write minutes in the habit log (best effort)
        self._now = now
        self._lock = threading.Lock()
        self._s: dict[str, Any] | None = self._load()

    # --- the session --------------------------------------------------------------------

    def _load(self) -> dict[str, Any] | None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(d, dict) or not all(isinstance(d.get(k), (int, float)) for k in ("started", "until")):
            return None
        return {"started": float(d["started"]), "until": float(d["until"]), "what": str(d.get("what", ""))[:80],
                "work": float(d.get("work", 0) or 0), "off": float(d.get("off", 0) or 0),
                "away": float(d.get("away", 0) or 0), "streak": 0.0, "nudges": int(d.get("nudges", 0) or 0),
                "nudged_at": NEVER, "seen": False,
                "videos": d.get("videos") if d.get("videos") in ("ok", "off") else None,
                "vstreak": 0.0, "asked": int(d.get("asked", 0) or 0), "asked_at": NEVER}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._s is None:
            try:
                self.path.unlink()
            except OSError:
                pass
            return
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({k: self._s[k] for k in ("started", "until", "what", "work", "off", "away", "nudges", "videos", "asked")}, f)

    def active(self) -> bool:
        with self._lock:
            return self._s is not None and self._now() < self._s["until"]

    def start(self, minutes: int, what: str = "", videos: str | None = None) -> dict[str, Any]:
        """videos: "ok" when he says up front he'll be watching videos for it, else NOVA asks."""
        now = self._now()
        with self._lock:
            self._s = {"started": now, "until": now + minutes * 60, "what": " ".join((what or "").split())[:80],
                       "work": 0.0, "off": 0.0, "away": 0.0, "streak": 0.0, "nudges": 0, "nudged_at": NEVER, "seen": False,
                       "videos": videos if videos in ("ok", "off") else None, "vstreak": 0.0, "asked": 0,
                       "asked_at": NEVER}
            self._save()
            return dict(self._s)

    def stop(self) -> str | None:
        """End it now. What to say about how it went, or None if nothing was on."""
        with self._lock:
            s, self._s = self._s, None
            self._save()
        return self._wrap_up(s, early=True) if s is not None else None

    def state(self) -> dict[str, Any] | None:
        """For the face: seconds left, what on, and whether he has drifted."""
        with self._lock:
            s = self._s
            if s is None or self._now() >= s["until"]:
                return None
            return {"left": int(s["until"] - self._now()), "what": s["what"], "off": s["streak"] >= OFF_SHOWN_S}

    def set_videos(self, ok: bool) -> bool:
        """His answer to "is this video for your work?": videos count as work (ok) or as drifting."""
        with self._lock:
            if self._s is None or self._now() >= self._s["until"]:
                return False
            self._s["videos"] = "ok" if ok else "off"
            self._s["vstreak"] = 0.0
            self._save()
            return True

    def status(self) -> str:
        with self._lock:
            s = self._s
            if s is None or self._now() >= s["until"]:
                return "No focus session is on."
            left = s["until"] - self._now()
            on = f" on {s['what']}" if s["what"] else ""
            if not s["seen"]:
                return f"{_minutes(left).capitalize()} left{on}. I can't see the laptop, so I'm only keeping time."
            off = f" {_minutes(s['off']).capitalize()} off task so far." if s["off"] >= 60 else " On task so far."
            return f"{_minutes(left).capitalize()} left{on}.{off}"

    # --- what the laptop reports -------------------------------------------------------

    def report(self, seconds: Any) -> None:
        """{"work": s, "off": s, "away": s} since the laptop's last check-in."""
        if not isinstance(seconds, dict):
            return
        got: dict[str, float] = {}
        for k in KINDS:
            v = seconds.get(k, 0)
            got[k] = min(max(float(v), 0.0), MAX_REPORT_S) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
        if not any(got.values()):
            return
        nudge = None
        with self._lock:
            s = self._s
            now = self._now()
            if s is None or now >= s["until"]:
                return
            s["seen"] = True
            # a video counts as he said it does; until he says, it is neither work nor drifting
            if s["videos"] == "ok":
                got["work"] += got["video"]
            elif s["videos"] == "off":
                got["off"] += got["video"]
            else:
                if got["video"] > max(got["work"], got["off"]):
                    s["vstreak"] += got["video"]
                elif got["work"] > 0 or got["off"] > 0:
                    s["vstreak"] = 0.0
                if (s["vstreak"] >= ASK_VIDEO_AFTER_S and s["asked"] < MAX_VIDEO_ASKS
                        and now - s["asked_at"] >= ASK_VIDEO_AGAIN_S):
                    s["asked"] += 1
                    s["asked_at"] = now
                    nudge = (f"Quick one: is the video you're watching for {s['what'] or 'what you are working on'}? "
                             "If it is, I'll leave videos alone for this session.")
            got["video"] = 0.0
            for k in ("work", "off", "away"):
                s[k] += got[k]
            if got["off"] > got["work"]:
                s["streak"] += got["off"]
            elif got["work"] > 0:
                s["streak"] = 0.0                      # back on it (being away neither helps nor hurts)
            if (nudge is None and s["streak"] >= NUDGE_AFTER_S and s["nudges"] < MAX_NUDGES
                    and now - s["nudged_at"] >= NUDGE_GAP_S):
                s["nudges"] += 1
                s["nudged_at"] = now
                nudge = self._nudge(s, now)
            self._save()
        if nudge and self._say is not None:
            try:
                self._say(nudge)
            except Exception:  # noqa: BLE001 -- a nudge that can't be said is just not said
                pass

    @staticmethod
    def _nudge(s: dict[str, Any], now: float) -> str:
        what = s["what"] or "what you were doing"
        left = _minutes(s["until"] - now)
        return [f"Hey, that's {_minutes(s['streak'])} off {what}.",
                f"Still drifting. {left.capitalize()} left on {what}.",
                f"Drifting again. Back to {what}?",
                f"Last one from me: {left} left. Stop the session, or get back to {what}?"][min(s["nudges"], MAX_NUDGES) - 1]

    # --- time's up ----------------------------------------------------------------------

    def tick(self) -> str | None:
        """Called every few seconds. When the time is up: say how it went, log it."""
        with self._lock:
            s = self._s
            if s is None or self._now() < s["until"]:
                return None
            self._s = None
            self._save()
        text = self._wrap_up(s, early=False)
        if self._say is not None:
            try:
                self._say(text)
            except Exception:  # noqa: BLE001
                pass
        return text

    def _wrap_up(self, s: dict[str, Any], *, early: bool) -> str:
        length = min(self._now(), s["until"]) - s["started"]
        on_task = max(0.0, length - s["off"]) if s["seen"] else length
        if self._log is not None and on_task >= 60:
            try:
                self._log("focus", int(round(on_task / 60)))
            except Exception:  # noqa: BLE001 -- the log is best effort
                pass
        what = f" on {s['what']}" if s["what"] else ""
        head = "Stopped." if early else "That's time."
        if not s["seen"]:
            return f"{head} {_minutes(length).capitalize()}{what}."
        if s["off"] < 60:
            return f"{head} {_minutes(length).capitalize()}{what}, all of it on task."
        return f"{head} {_minutes(on_task).capitalize()} of {_minutes(length)}{what}; the rest wandered."


def make_skills(focus: Focus, *, watching: Callable[[], bool] = lambda: False,
                on_change: Callable[[], Any] | None = None) -> dict[str, Any]:
    """`watching`: is the laptop there to tell drift from work? `on_change`: called when a
    session starts or stops (the laptop is told at once instead of at its next check-in)."""
    from nova.skills.registry import OwnWords, Reply, SkillSpec

    asked: dict[str, Any] = {}      # the "end it now?" NOVA is waiting on: when, and the sentence that led to it

    def changed() -> None:
        if on_change is not None:
            try:
                on_change()
            except Exception:  # noqa: BLE001
                pass

    async def start_focus(ctx, minutes: str = "", on: str = "", videos: str = ""):
        n = parse_minutes(minutes)
        if n is None:
            return Reply(text=f"How long? Anything from {MIN_MINUTES} minutes to four hours.", success=False)
        s = focus.start(n, on, "ok" if str(videos).strip().lower() in ("yes", "true", "ok") else None)
        changed()
        what = f" on {s['what']}" if s["what"] else ""
        tail = " I'll say something if you drift." if watching() else " I can't see the laptop right now, so I'll just keep time."
        return Reply(text=f"Okay, {_minutes(n * 60)}{what}.{tail}")

    async def stop_focus(ctx):
        state = focus.state()
        if state is None:
            asked.clear()
            return Reply(text="No focus session is on.", success=False)
        now = focus._now()
        his = " ".join(str(getattr(ctx, "said", "") or "").lower().split())
        if state["left"] > ASK_BELOW_S:
            # ending early is asked about once, and only a new sentence from him is the answer:
            # NOVA calling this twice in one turn does not end his session
            waiting = asked and now - asked["at"] <= ASK_KEPT_S
            answered = waiting and (his != asked["said"] or now - asked["at"] >= ASK_SAME_S)
            if not answered:
                asked.update(at=now, said=his)
                what = f" on {state['what']}" if state["what"] else ""
                return Reply(text=f"You've got {_minutes(state['left'])} left{what}. End it now? "
                                  "(Ask him this. Call stop_focus again only after he says yes.)")
        asked.clear()
        said = focus.stop()
        changed()
        return Reply(text=said or "No focus session is on.")

    async def focus_status(ctx):
        return Reply(text=focus.status())

    async def focus_videos(ctx, ok: str = "yes"):
        yes = str(ok).strip().lower() not in ("no", "false", "nope", "0")
        if not focus.set_videos(yes):
            return Reply(text="No focus session is on.", success=False)
        changed()
        return Reply(text="Got it, videos count as work this session." if yes
                     else "Okay, videos count as drifting this session.")

    return {
        "start_focus": SkillSpec(
            name="start_focus", tier=Tier.ACT,
            examples=("focus for 45 minutes on the lab report", "start a focus session", "pomodoro", "help me focus for an hour"),
            description="Start a focus session: NOVA keeps time, notices when he drifts to distractions on the laptop "
                        "and says so, and tells him how it went at the end. Parameters: minutes (str, as he said it: "
                        "'45', 'an hour', 'an hour and a half'; default 25), on (str, optional: what he's working on, "
                        "in his words), videos (str, optional: 'yes' if he says he'll be watching videos or lectures "
                        "for it).",
            trusts_input=False, handler=start_focus, confirm_phrase="start a focus session ({minutes})",
            own_words=OwnWords(cues=frozenset({"focus", "focused", "focusing", "pomodoro", "concentrate"}))),
        "stop_focus": SkillSpec(
            name="stop_focus", tier=Tier.ACT, examples=("stop the focus session", "I'm done focusing", "end focus"),
            description="End the focus session before its time is up. With time still left it does not end it: it "
                        "gives you a question to ask him ('End it now?'); call it again only after he answers yes, "
                        "and not at all if he says no. No parameters.",
            trusts_input=False, handler=stop_focus, confirm_phrase="stop the focus session",
            own_words=OwnWords()),      # it asks him itself, in plain words; no "Nova, confirm" on top
        "focus_videos": SkillSpec(
            name="focus_videos", tier=Tier.ACT,
            examples=("yes it's for my class", "this video is for study", "no, it's just for fun", "youtube is fine"),
            description="During a focus session, whether the videos he watches are part of the work. Use when he "
                        "answers NOVA's question about the video he's watching, or says videos are or aren't for "
                        "study. Parameter: ok (str: 'yes' or 'no').",
            trusts_input=False, handler=focus_videos, confirm_phrase="count videos as {ok}",
            own_words=OwnWords(cues=frozenset({"video", "videos", "youtube", "lecture", "study", "class", "yes", "no"}))),
        "focus_status": SkillSpec(
            name="focus_status", tier=Tier.READ, examples=("how's my focus going", "how long is left", "am I on task"),
            description="How the current focus session is going: time left and time off task. No parameters.",
            trusts_input=False, handler=focus_status),
    }
