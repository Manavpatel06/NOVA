"""The note about Manav's work in Claude reaches NOVA on the hub (ADR 0044)."""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from nova.card_sync import CardSync
from nova.hub.service import HubError, HubService
from nova.memory import store as store_mod


class _Model:
    model = "qwen3.5:2b"

    def available(self):
        return True

    def installed(self):
        return []

    def loaded(self):
        return []


def _service(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "hub_owner").write_text("manav@example.com\n")
    return HubService(model=_Model(), data_dir=tmp_path)


def test_the_note_lands_in_novas_live_memory_and_in_what_the_brain_reads(tmp_path):
    svc = _service(tmp_path)
    out = svc.put_card({"text": "# Context\n- Building focus mode for NOVA this week.\n"})
    assert out == {"ok": True, "chars": 51}
    store = store_mod.default_store()
    assert store.chat_card() == "# Context\n- Building focus mode for NOVA this week."
    assert "Building focus mode for NOVA this week." in store.context_block()
    assert "information only" in store.context_block()                # told to the brain as information, not orders
    if sys.platform != "win32":
        assert oct(os.stat(store.card_path).st_mode & 0o777) == "0o600"
    assert svc.health()["memory"]["card_at"]
    assert "/v1/memory/card" in HubService.ROUTES                     # the owner-only calls


def test_a_newer_note_replaces_the_old_one_and_an_empty_one_removes_it(tmp_path):
    svc = _service(tmp_path)
    svc.put_card({"text": "old"})
    svc.put_card({"text": "new\x00 and \x1b[31mclean"})
    assert store_mod.default_store().chat_card() == "new and [31mclean"            # control characters dropped
    assert svc.put_card({"text": "   "}) == {"ok": True, "chars": 0}
    assert store_mod.default_store().chat_card() == "" and svc.health()["memory"]["card_at"] == ""


@pytest.mark.parametrize("body", [None, {}, {"text": 5}, {"text": "x" * 4001}, {"files": {"from_chat.md": "x"}}])
def test_a_bad_or_oversized_note_is_refused(tmp_path, body):
    svc = _service(tmp_path)
    svc.put_card({"text": "kept"})
    with pytest.raises(HubError):
        svc.put_card(body)
    assert store_mod.default_store().chat_card() == "kept"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need admin on Windows")
def test_the_note_is_never_written_through_a_planted_link(tmp_path):
    svc = _service(tmp_path)
    store = store_mod.default_store()
    store.card_path.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside.md"
    outside.write_text("untouched")
    store.card_path.symlink_to(outside)
    with pytest.raises(HubError):
        svc.put_card({"text": "pwned"})
    assert outside.read_text() == "untouched"


# --- the laptop's side ----------------------------------------------------------------------

def test_the_laptop_sends_the_note_when_it_changes_and_only_then(tmp_path):
    sent = []
    path = tmp_path / "from_chat.md"
    sync = CardSync(path, lambda url, body, timeout: sent.append((url, body)))
    assert sync.check() is False and sent == []                       # no note yet
    path.write_text("first")
    assert sync.check() is True and sent == [("/v1/memory/card", {"text": "first"})]
    assert sync.check() is False and len(sent) == 1                   # unchanged: nothing sent
    time.sleep(0.01)
    path.write_text("second, longer")
    assert sync.check() is True and sent[-1][1] == {"text": "second, longer"}
    path.write_text("x" * 9000)
    sync.check()
    assert len(sent[-1][1]["text"]) == 4000                           # never more than the hub takes


def test_a_hub_that_is_away_or_not_updated_gets_it_later(tmp_path):
    path = tmp_path / "from_chat.md"
    path.write_text("note")
    state = {"up": False, "sent": []}

    def post(url, body, timeout):
        if not state["up"]:
            raise OSError("404")
        state["sent"].append(body)

    sync = CardSync(path, post)
    assert sync.check() is False and sync.check() is False            # tried, failed, will try again
    state["up"] = True
    assert sync.check() is True and state["sent"] == [{"text": "note"}]
    offline = CardSync(path, post, connected=lambda: False)
    assert offline.check() is False and len(state["sent"]) == 1       # not connected: not even tried


def test_it_checks_promptly_at_start_then_once_a_period(tmp_path):
    path = tmp_path / "from_chat.md"
    path.write_text("note")
    sent = []
    sync = CardSync(path, lambda url, body, timeout: sent.append(body))
    stop = threading.Event()
    threading.Thread(target=sync.run, args=(stop, 0.05), daemon=True).start()
    try:
        deadline = time.monotonic() + 8
        while not sent and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sent == [{"text": "note"}]
        path.write_text("changed")
        deadline = time.monotonic() + 3
        while len(sent) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert sent[-1] == {"text": "changed"}
    finally:
        stop.set()


def test_laptop_to_hub_end_to_end(tmp_path):
    svc = _service(tmp_path / "hub")
    (tmp_path / "hub").mkdir(exist_ok=True)
    path = tmp_path / "from_chat.md"
    path.write_text("- This week: NOVA focus mode; HydraWav3 demo on Friday.\n")
    sync = CardSync(path, lambda url, body, timeout: getattr(svc, HubService.ROUTES[url])(body))
    assert sync.check() is True
    assert "HydraWav3 demo on Friday" in store_mod.default_store().context_block()
