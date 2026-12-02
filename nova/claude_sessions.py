"""What Manav has been doing in Claude on this laptop, for NOVA on the hub (ADR 0045).

Claude Code and Cowork's local sessions keep a transcript per session under
~/.claude/projects/<folder>/<session>.jsonl. NOVA cannot reach Claude's cloud, but it
can read these. Only three things are taken from each recent session:

  * its title (the one he gave it, or the one Claude wrote for it),
  * the name of the project folder it ran in ("Hydrawav3 / Kinetic_chain"; a Cowork task
    that ran in a scratch folder is just "Cowork"),
  * when it was last used.

Nothing he typed and nothing Claude answered leaves the laptop. The list (at most eight
sessions from the last week, at most 1,500 characters) goes to the hub when it changes;
NOVA's brain sees it as information, never as instructions.

The file format is Claude's own and may change; a session this can't read is skipped.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("claude-sessions")

ROOT = Path.home() / ".claude" / "projects"
DAYS = 7
MAX_SESSIONS = 8
MAX_TITLE = 100
MAX_CHARS = 1500
MAX_FILE_BYTES = 200_000_000   # a transcript bigger than this is skipped, not read
PERIOD_S = 300.0
_CTRL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x1f\x7f]+")   # terminal colour codes, then other control characters
_SCRATCH = re.compile(r"(?i)scratch|claude-data|local-agent-mode|\\temp\\|/tmp/")


def _clean(text: Any, limit: int) -> str:
    s = " ".join(_CTRL.sub(" ", str(text or "")).split())
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def project_name(cwd: str) -> str:
    """The folder a session ran in, as he would name it."""
    if not cwd:
        return ""
    if _SCRATCH.search(cwd):
        return "Cowork"
    parts = [p for p in re.split(r"[\\/]+", cwd) if p and not re.fullmatch(r"[A-Za-z]:", p)]
    if len(parts) >= 2 and parts[0].lower() in ("users", "home"):
        parts = parts[2:]               # C:\Users\<name>\... -> what's below his home folder
        if not parts:
            return "home folder"
    if not parts:
        return ""
    return " / ".join(_clean(p, 40) for p in parts[:2])


def read_session(path: Path) -> dict[str, Any] | None:
    """{title, project, at} from one transcript, or None if it holds no title."""
    try:
        st = path.stat()
        if st.st_size > MAX_FILE_BYTES:
            return None
        custom = ai = cwd = ""
        with path.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                # only the few kinds of line that matter are parsed (transcripts can be large)
                if '"custom-title"' in line or '"ai-title"' in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("type") == "custom-title" and isinstance(e.get("customTitle"), str):
                        custom = e["customTitle"]
                    elif e.get("type") == "ai-title" and isinstance(e.get("aiTitle"), str):
                        ai = e["aiTitle"]
                elif not cwd and '"cwd"' in line:
                    try:
                        c = json.loads(line).get("cwd")
                    except (ValueError, AttributeError):
                        continue
                    cwd = c if isinstance(c, str) else ""
    except OSError:
        return None
    from nova.memory.store import MemoryStore

    title = _clean(custom or ai, MAX_TITLE)
    if not title or MemoryStore.looks_secret(title):
        return None
    return {"title": title, "project": project_name(cwd), "at": st.st_mtime}


def recent(root: Path = ROOT, now: float | None = None, cache: dict | None = None) -> list[dict[str, Any]]:
    """The newest sessions from the last DAYS days, newest first."""
    now = time.time() if now is None else now
    try:
        files = [p for p in root.glob("*/*.jsonl") if p.is_file()]
    except OSError:
        return []
    stamped = []
    for p in files:
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if now - m <= DAYS * 86400:
            stamped.append((m, p))
    out = []
    for m, p in sorted(stamped, key=lambda x: x[0], reverse=True):
        key = (str(p), m)
        got = cache.get(key) if cache is not None else None
        if got is None:
            got = read_session(p) or {}
            if cache is not None:
                cache[key] = got
        if got:
            out.append(got)
        if len(out) >= MAX_SESSIONS:
            break
    return out


def _when(at: float, now: float) -> str:
    d, n = datetime.fromtimestamp(at), datetime.fromtimestamp(now)
    clock = d.strftime("%I:%M %p").lstrip("0").lower()
    if d.date() == n.date():
        return f"today {clock}"
    if (n.date() - d.date()).days == 1:
        return f"yesterday {clock}"
    return f"{d.strftime('%A')} {clock}"


def describe(sessions: list[dict[str, Any]], now: float | None = None) -> str:
    now = time.time() if now is None else now
    lines = []
    for s in sessions:
        where = f", in {s['project']}" if s.get("project") else ""
        line = f"- {_when(s['at'], now)}{where}: {s['title']}"
        if sum(len(x) + 1 for x in lines) + len(line) > MAX_CHARS:
            break
        lines.append(line)
    return "\n".join(lines)


class SessionSync:
    """Sends the list to the hub when it changes (at start, then every five minutes)."""

    def __init__(self, post: Callable[[str, dict, float], Any], *, root: Path = ROOT,
                 connected: Callable[[], bool] = lambda: True, clock: Callable[[], float] = time.time) -> None:
        self._post = post
        self._root = root
        self._connected = connected
        self._clock = clock
        self._cache: dict = {}
        self._sent: str | None = None
        self._warned = False
        self._tried = False

    def check(self) -> bool:
        if not self._connected():
            return False
        now = self._clock()
        sessions = recent(self._root, now, self._cache)
        if len(self._cache) > 500:
            self._cache.clear()
        # what matters is which sessions and titles; "today 3:49 pm" changing to "yesterday" is resent once a day
        text = describe(sessions, now)
        if text == self._sent:
            return False
        self._tried = True
        try:
            self._post("/v1/memory/sessions", {"text": text}, 20.0)
        except Exception as exc:  # noqa: BLE001 -- the hub is away or not updated: try again later
            if not self._warned:
                self._warned = True
                _log.warning("Couldn't give NOVA your recent Claude sessions yet (%s); will keep trying", type(exc).__name__)
            return False
        self._sent, self._warned = text, False
        _log.info("Gave NOVA your recent Claude sessions (%d)", len(sessions))
        return True

    def run(self, stop: threading.Event, period_s: float = PERIOD_S) -> None:
        while not stop.wait(period_s if self._tried else 8.0):
            try:
                self.check()
            except Exception as exc:  # noqa: BLE001 -- never take the helper down over this
                _log.warning("Reading Claude sessions failed (%s)", type(exc).__name__)
