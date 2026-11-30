"""The laptop's side of focus mode (ADR 0043): is the window in front work or a distraction?

Runs inside NOVA Link, and only while the hub says a focus session is on. Every few
seconds it looks at the foreground window, decides here "work", "off" or "away", and adds
those seconds to three counters. Each check-in with the hub hands over the three numbers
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
#: YouTube is a distraction unless the video is plainly study (a lecture there is work)
VIDEO = re.compile(r"(?i)\byoutube\b")
STUDY = re.compile(r"(?i)\b(lecture|tutorial|course|lesson|explained|how to|documentation|walkthrough|crash course|"
                   r"cse|leetcode|khan academy|opencourseware|nptel)\b")


def classify(exe: str, title: str) -> str:
    """"work" or "off" for the window in front."""
    exe, title = (exe or "").lower(), title or ""
    if exe in OFF_APPS:
        return "off"
    if exe in BROWSERS and (OFF_SITES.search(title) or (VIDEO.search(title) and not STUDY.search(title))):
        return "off"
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
        self._seconds = {"work": 0.0, "off": 0.0, "away": 0.0}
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
                self._seconds = {"work": 0.0, "off": 0.0, "away": 0.0}
                self._stop = threading.Event()
                self._thread = threading.Thread(target=self._run, args=(self._stop,), name="focus-watch", daemon=True)
                self._thread.start()
            else:
                self._stop.set()

    def look(self) -> None:
        """One look at the screen: PERIOD_S more of whatever is in front."""
        try:
            if self._idle_s() >= AWAY_AFTER_S:
                kind = "away"
            else:
                front = self._front()
                kind = classify(*front) if front else "away"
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
        """Seconds of work / off / away since the last check-in ({} when there is nothing to say)."""
        with self._lock:
            got, self._seconds = self._seconds, {"work": 0.0, "off": 0.0, "away": 0.0}
        return {k: int(v) for k, v in got.items() if v >= 1} if self._on or any(got.values()) else {}
