"""NOVA's live face on the hub's screen (ADR 0028): what the page at
http://127.0.0.1:8765/face draws, kept here as a small state machine.

Talk tells it when someone is talking to NOVA (from the phone, the laptop's
mic, the hub's own mic), when NOVA is thinking, and what it says back; the
page polls /v1/face/state a few times a second and animates the star.

Only sentences addressed to NOVA ever reach it: speech that wasn't for NOVA
is dropped before this (talk.hear_text), so the screen never shows the room.
The state is served to the hub itself (loopback) and to Manav's own devices.
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Callable

MAX_TEXT = 600
SAY_RATE = 14.0      # characters a second, when the reply wasn't spoken here


class Face:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._mode = "idle"
        self._until = 0.0
        self._heard = ""
        self._said = ""
        self._source = ""
        self._seq = 0
        self._open_until = 0.0   # conversation mode (ADR 0029): still listening without the name
        self.devices: Any = None
        #: Different every time the hub starts. The page reloads itself when it changes, so a
        #: screen left open across `nova-hub update` picks up the new page (2026-12-02: the focus
        #: ring never showed because the face had kept the page from before the update).
        self.build = secrets.token_hex(6)
        #: () -> {"left": seconds, "what": str, "off": bool} while a focus session is on (ADR 0043), else None
        self.focus: Any = None

    def _set(self, mode: str, **fields: Any) -> None:
        with self._lock:
            self._mode = mode
            self._seq += 1
            for k, v in fields.items():
                setattr(self, f"_{k}", v)

    def listening(self, source: str) -> None:
        self._set("listening", source=source, until=self._clock() + 30)

    def thinking(self, source: str, heard: str) -> None:
        self._set("thinking", source=source, heard=_cap(heard), until=self._clock() + 180)

    def speaking(self, said: str, seconds: float | None = None) -> None:
        said = _cap(said)
        secs = seconds if seconds is not None else max(1.5, len(said) / SAY_RATE)
        self._set("speaking", said=said, until=self._clock() + min(secs, 120))

    def conversation(self, seconds: float) -> None:
        """A conversation is open for this long: between replies the face
        shows it's still listening. 0 closes it."""
        with self._lock:
            self._open_until = self._clock() + seconds if seconds > 0 else 0.0
            self._seq += 1

    def idle(self) -> None:
        self._set("idle", until=0.0)

    def state(self) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            mode = self._mode if (self._mode == "idle" or now < self._until) else "idle"
            if mode == "idle" and now < self._open_until:
                mode = "listening"
            out = {"mode": mode, "heard": self._heard, "said": self._said, "source": self._source,
                   "seq": self._seq, "build": self.build}
        devices = self.devices
        out["laptop"] = bool(devices is not None and devices.online("laptop"))
        if self.focus is not None:
            try:
                f = self.focus()
            except Exception:  # noqa: BLE001 -- the screen never breaks over a session it can't read
                f = None
            if f:
                out["focus"] = {"left": int(f.get("left", 0)), "what": _cap(str(f.get("what", "")))[:60],
                                "off": f.get("off") is True}
        return out


def _cap(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT].rsplit(" ", 1)[0] + "..."
