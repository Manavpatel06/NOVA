"""The laptop's side of focus mode (ADR 0043): is the window in front work or a distraction?

Runs inside NOVA Link, and only while the hub says a focus session is on. Every few
seconds it looks at the foreground window, decides here "work", "off", "video" or "away", and adds
those seconds to four counters. Each check-in with the hub hands over the four numbers
and nothing else: no window title, site or app name ever leaves this machine.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("focus")

PERIOD_S = 5.0
AWAY_AFTER_S = 120.0    # no key or mouse for this long: nobody is there
BROWSERS = frozenset({"brave.exe", "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "vivaldi.exe", "arc.exe"})
OFF_APPS = frozenset({"discord.exe", "whatsapp.exe", "whatsapp.root.exe", "telegram.exe", "steam.exe", "netflix.exe",
                      "instagram.exe", "tiktok.exe", "epicgameslauncher.exe", "riotclientux.exe"})
#: in a browser tab's title (browsers put the page title in the window title)
OFF_SITES = re.compile(r"(?i)\b(instagram|reddit|twitter|tiktok|netflix|prime video|twitch|facebook|hotstar|"
                       r"9gag|pinterest|snapchat|whatsapp|discord|hulu|disney\+|crunchyroll)\b|/ X(?: |$)")
#: A YouTube video can be study or not, and the title often can't tell (2026-12-02: an education
#: video counted as drifting). It is its own kind, "video", and NOVA asks him once (ADR 0043).
VIDEO = re.compile(r"(?i)\b(youtube|vimeo)\b")
#: ... but plainly study is work straight away
STUDY = re.compile(r"(?i)\b(lecture|lectures|tutorial|course|lesson|explained|explanation|how to|documentation|"
                   r"walkthrough|crash course|cse|leetcode|khan academy|opencourseware|nptel|3blue1brown|statquest|"
                   r"machine learning|deep learning|neural network|algorithm|algorithms|calculus|linear algebra|"
                   r"statistics|probability|physics|chemistry|python|java|javascript|programming|interview prep|"
                   r"system design|exam|revision|study with me|full course|for beginners)\b")


def classify(exe: str, title: str) -> str:
    """"work", "off" or "video" (a video that may or may not be study) for the window in front."""
    exe, title = (exe or "").lower(), title or ""
    if exe in OFF_APPS:
        return "off"
    if exe in BROWSERS:
        if OFF_SITES.search(title):
            return "off"
        if VIDEO.search(title):
            return "work" if STUDY.search(title) else "video"
    return "work"


def _front() -> tuple[str, str] | None:
    from nova.skills.windows_apps import _foreground_window

    w = _foreground_window()
    return (w.exe, w.title) if w is not None else None


def _idle_s() -> float:
    import ctypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return max(0.0, ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0)


class FocusWatch:
    def __init__(self, *, front: Callable[[], Any] = _front, idle_s: Callable[[], float] = _idle_s,
                 period_s: float = PERIOD_S) -> None:
        self._front = front
        self._idle_s = idle_s
        self._period = period_s
        self._lock = threading.Lock()
        self._seconds = {"work": 0.0, "off": 0.0, "away": 0.0, "video": 0.0}
        self._on = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._broken = False

    def set(self, on: bool) -> None:
        """The hub says a focus session is on (or over)."""
        with self._lock:
            if on == self._on:
                return
            self._on = on
            if on:
                self._seconds = {"work": 0.0, "off": 0.0, "away": 0.0, "video": 0.0}
                self._stop = threading.Event()
                self._thread = threading.Thread(target=self._run, args=(self._stop,), name="focus-watch", daemon=True)
                self._thread.start()
            else:
                self._stop.set()

    def look(self) -> None:
        """One look at the screen: PERIOD_S more of whatever is in front."""
        try:
            front = self._front()
            kind = classify(*front) if front else "away"
            # no key or mouse for two minutes is someone gone -- unless he is watching or reading in a
            # browser, which needs neither (2026-12-02: a video he was watching counted as "away")
            if kind == "work" and front and front[0].lower() not in BROWSERS and self._idle_s() >= AWAY_AFTER_S:
                kind = "away"
        except Exception as exc:  # noqa: BLE001 -- not Windows, or a window closing mid-look
            if not self._broken:
                self._broken = True
                _log.warning("Focus can't see the front window here (%s); keeping time only", type(exc).__name__)
            return
        with self._lock:
            self._seconds[kind] += self._period

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(self._period):
            self.look()

    def take(self) -> dict[str, int]:
        """Seconds of work / off / away / video since the last check-in ({} when there is nothing to say)."""
        with self._lock:
            got, self._seconds = self._seconds, {"work": 0.0, "off": 0.0, "away": 0.0, "video": 0.0}
        return {k: int(v) for k, v in got.items() if v >= 1} if self._on or any(got.values()) else {}
