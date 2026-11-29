"""A rebuildable index over NOVA's memory files (route step 2, ADR 0037).

The files in the memory folder stay the truth. This is one SQLite file next to
them (data/memory_index.db) holding, for each remembered fact, its text's
fingerprint and its numbers from nova.memory.embed. Delete it and it is rebuilt
from the files the next time something is looked up.

Search is a plain comparison against every stored row: a few thousand memories
take well under a millisecond, so there is no vector database to install or to
break (sqlite-vec is pre-1.0; it can come later if the memory ever grows past
tens of thousands of items).
"""
from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from nova.log import get_logger

_log = get_logger("memory.index")


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


class MemoryIndex:
    def __init__(self, path: Path, embedder: Any) -> None:
        self.path = Path(path)
        self.embedder = embedder
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.embedder is not None and self.embedder.available()

    def _db(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("CREATE TABLE IF NOT EXISTS items (id TEXT PRIMARY KEY, mark TEXT NOT NULL, vec BLOB NOT NULL)")
        return db

    def sync(self, items: Iterable[tuple[str, str]]) -> int:
        """Make the index match (id, text) pairs; returns how many were (re)computed."""
        items = list(items)
        want = {i: _fingerprint(t) for i, t in items}
        with self._lock:
            db = self._db()
            try:
                have = dict(db.execute("SELECT id, mark FROM items"))
                gone = [i for i in have if i not in want]
                new = [(i, t) for i, t in items if have.get(i) != want[i]]
                if gone:
                    db.executemany("DELETE FROM items WHERE id = ?", [(i,) for i in gone])
                if new:
                    vecs = self.embedder.embed([t for _, t in new])
                    if vecs is None:
                        db.commit()
                        return 0
                    db.executemany("INSERT OR REPLACE INTO items (id, mark, vec) VALUES (?, ?, ?)",
                                   [(i, want[i], vecs[n].tobytes()) for n, (i, _) in enumerate(new)])
                db.commit()
                return len(new)
            finally:
                db.close()

    def search(self, query: str, limit: int = 5) -> list[tuple[str, float]]:
        """[(id, closeness 0..1)], closest first; [] if nothing is indexed or the model is unavailable."""
        import numpy as np

        q = self.embedder.embed([query], query=True)
        if q is None:
            return []
        with self._lock:
            db = self._db()
            try:
                rows = db.execute("SELECT id, vec FROM items").fetchall()
            finally:
                db.close()
        if not rows:
            return []
        matrix = np.frombuffer(b"".join(v for _, v in rows), dtype=np.float32).reshape(len(rows), -1)
        scores = matrix @ q[0]
        order = np.argsort(-scores)[:limit]
        return [(rows[int(n)][0], float(scores[int(n)])) for n in order]
