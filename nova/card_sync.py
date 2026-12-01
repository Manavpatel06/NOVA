"""Keeps NOVA on the hub up to date with the note about Manav's work in Claude (ADR 0044).

Claude (in Cowork) rewrites one small file on this laptop, data/memory/from_chat.md, when
something NOVA should know changes. NOVA used to read it here; since NOVA moved to the hub
(ADR 0024) the hub only ever had the copy from the day it moved, so NOVA knew nothing newer.
This sends the file to the hub when it changes: at start, then a look once a minute.

Only this one file, only its text, only to the hub.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("card")

PERIOD_S = 60.0
MAX_CHARS = 4000        # the hub refuses more (nova.memory.store.MAX_CARD_CHARS)


class CardSync:
    def __init__(self, path: Path, post: Callable[[str, dict, float], Any], *,
                 connected: Callable[[], bool] = lambda: True) -> None:
        self.path = Path(path)
        self._post = post
        self._connected = connected
        self._sent: tuple[int, int] | None = None     # (changed at, size) of what the hub has
        self._warned = False
        self._tried = False

    def check(self) -> bool:
        """Send the note if it changed since the hub last got it. True when something was sent."""
        try:
            st = self.path.stat()
            mark = (st.st_mtime_ns, st.st_size)
        except OSError:
            return False                                # no note here: nothing to say
        if mark == self._sent or not self._connected():
            return False
        self._tried = True
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")[:MAX_CHARS]
            self._post("/v1/memory/card", {"text": text}, 20.0)
        except Exception as exc:  # noqa: BLE001 -- the hub is away or not updated yet: try again next minute
            if not self._warned:
                self._warned = True
                _log.warning("Couldn't give NOVA the note about your Claude work yet (%s); will keep trying", type(exc).__name__)
            return False
        self._sent, self._warned = mark, False
        _log.info("Gave NOVA the note about your Claude work (%d characters)", len(text))
        return True

    def run(self, stop: threading.Event, period_s: float = PERIOD_S) -> None:
        while not stop.wait(period_s if self._tried else 5.0):   # promptly at start, then once a minute
            self.check()
