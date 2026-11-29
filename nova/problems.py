"""The last things that went wrong, kept in memory so `nova-hub doctor` and
/v1/health can say why something failed without anyone reading the log
(2026-11-29: a brain that stopped answering and skills that weren't offered
both looked like "NOVA can't do that" from the outside).

Each entry is a kind, a short reason and a time. Reasons are names and
error types -- never what was said, a number, a path or a key: long runs of
digits and anything that looks like a secret are masked, and the text is
cut short.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

KEPT = 20
_MAX = 140
_lock = threading.Lock()
_items: list[dict[str, Any]] = []
# long runs that mix letters and digits (keys, tokens), anything starting sk-, and long numbers;
# a long plain name such as google_search_gmail_messages is not a secret and stays readable
_SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{6,}|(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{28,}|[0-9]{6,})")


def clean(text: Any) -> str:
    return _SECRET.sub("…", " ".join(str(text or "").split()))[:_MAX]


def note(kind: str, what: Any) -> None:
    entry = {"kind": str(kind)[:20], "what": clean(what), "at": int(time.time())}
    with _lock:
        if _items and _items[-1]["kind"] == entry["kind"] and _items[-1]["what"] == entry["what"]:
            _items[-1]["at"] = entry["at"]
            _items[-1]["times"] = _items[-1].get("times", 1) + 1
            return
        _items.append(entry)
        del _items[:-KEPT]


def recent() -> list[dict[str, Any]]:
    with _lock:
        return [dict(e) for e in _items]


def clear() -> None:
    with _lock:
        _items.clear()


def watch_log(root: str = "nova") -> None:
    """Keep every warning and error NOVA logs (same masking and cut)."""
    import logging

    class _Keep(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                note(record.name.removeprefix(root + "."), record.getMessage())
            except Exception:  # noqa: BLE001 -- never let this break logging
                pass

    logger = logging.getLogger(root)
    if not any(type(h).__name__ == "_Keep" for h in logger.handlers):
        logger.addHandler(_Keep(level=logging.WARNING))
