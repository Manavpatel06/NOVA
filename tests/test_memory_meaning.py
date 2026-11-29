"""Finding memories by meaning (route step 2, ADR 0037)."""
from __future__ import annotations

import numpy as np
import pytest

from nova import MODELS_DIR
from nova.memory.embed import DIM, MODEL_FILE, Embedder
from nova.memory.index import MemoryIndex
from nova.memory.store import ALL_FACTS_UP_TO, MemoryStore

REAL = (MODELS_DIR / "embed" / MODEL_FILE).is_file()


class _Toy:
    """Stands in for the model: sentences sharing letters end up close. Counts its work."""

    def __init__(self):
        self.embedded = 0

    def available(self):
        return True

    def embed(self, texts, *, query=False):
        self.embedded += len(texts)
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for n, t in enumerate(texts):
            for ch in t.lower():
                if ch.isalpha():
                    out[n, ord(ch) % DIM] += 1
            out[n] /= max(np.linalg.norm(out[n]), 1e-9)
        return out


def test_the_index_follows_the_files_and_only_recomputes_what_changed(tmp_path):
    toy = _Toy()
    idx = MemoryIndex(tmp_path / "i.db", toy)
    assert idx.sync([("a", "zebra zebra"), ("b", "coffee")]) == 2
    assert idx.sync([("a", "zebra zebra"), ("b", "coffee")]) == 0          # nothing changed: nothing recomputed
    assert idx.sync([("a", "zebra zebra"), ("b", "cold coffee")]) == 1     # one edited
    assert idx.search("zebra", 1)[0][0] == "a"
    assert idx.sync([("b", "cold coffee")]) == 0                           # one forgotten
    assert [i for i, _ in idx.search("zebra", 5)] == ["b"]
    (tmp_path / "i.db").unlink()                                           # the index is disposable
    assert idx.sync([("b", "cold coffee")]) == 1 and idx.search("coffee", 1)[0][0] == "b"


def test_without_a_model_recall_still_works_by_words(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    monkeypatch.setattr(store, "_index", lambda: None)
    store.remember("Manav uses the Brave browser")
    store.remember("Manav's sister lives in India")
    assert [f.text for f in store.search("which browser")] == ["Manav uses the Brave browser"]


def test_passwords_pins_keys_and_long_numbers_are_never_kept(tmp_path):
    store = MemoryStore(tmp_path)
    for secret in ("my password is hunter2", "the door PIN is 4921", "card 4111 1111 1111 1111",
                   "my api key is sk-ant-abc123def456", "Manav's SSN is on file"):
        with pytest.raises(ValueError):
            store.remember(secret)
    assert store.facts() == []
    store.remember("Manav pins his tabs in Brave")      # ordinary words are fine
    assert len(store.facts()) == 1


@pytest.mark.skipif(not REAL, reason="the memory model isn't installed here (models/embed)")
def test_the_real_model_finds_memories_by_meaning_not_wording(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    monkeypatch.setattr(store, "_idx", MemoryIndex(tmp_path / "i.db", Embedder(MODELS_DIR / "embed")), raising=False)
    for fact in ("Manav's favourite drink is cold coffee", "Manav's sister lives in India", "Manav uses the Brave browser",
                 "Manav's professor for CSE 576 is Dr. Rao", "Manav interns at HydraWav3", "Manav lives in Tempe, Arizona",
                 "Manav's gym days are Monday, Wednesday and Friday", "The hub is an HP 15s laptop"):
        store.remember(fact)
    def top(q):
        return [f.text for f in store.search(q, 3)]
    assert top("what do I like to drink")[0] == "Manav's favourite drink is cold coffee"   # no word in common
    assert top("when do I work out")[0].startswith("Manav's gym days")
    assert top("where do I live")[0] == "Manav lives in Tempe, Arizona"
    assert any(t.startswith("Manav's professor") for t in top("who teaches my class"))
    assert any("HydraWav3" in t for t in top("where do I work"))
    for unrelated in ("what is the capital of France", "what's 17 times 23", "play some lofi music"):
        assert top(unrelated) == []                                                         # nothing related: nothing found


@pytest.mark.skipif(not REAL, reason="the memory model isn't installed here (models/embed)")
def test_a_long_memory_sends_only_what_bears_on_the_question(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    monkeypatch.setattr(store, "_idx", MemoryIndex(tmp_path / "i.db", Embedder(MODELS_DIR / "embed")), raising=False)
    store.remember("Manav's favourite drink is cold coffee")
    for n in range(ALL_FACTS_UP_TO + 20):
        store.remember(f"Project note {n}: the build server for module {n * 7} is named host{n}")
    block = store.context_block(query="what should I order to drink")
    assert "cold coffee" in block and "in all; use recall" in block
    assert block.count("Project note") <= 24
