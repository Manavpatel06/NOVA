"""NOVA hears what he has been doing in Claude on the laptop: session titles only (ADR 0045)."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime

import pytest

from nova import claude_sessions as C
from nova.memory import store as store_mod

NOW = time.time()


def _session(root, folder, name, lines, age_s=60.0):
    d = root / folder
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.jsonl"
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    os.utime(p, (NOW - age_s, NOW - age_s))
    return p


SECRET_PROMPT = "here is my bank password hunter2 and the plan for the merger"


def _typical(root):
    _session(root, "D--Hydrawav3-Kinetic-chain", "a", [
        {"type": "user", "cwd": "D:\\Hydrawav3\\Kinetic_chain\\app", "message": {"role": "user", "content": SECRET_PROMPT}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "secret answer"}]}},
        {"type": "ai-title", "aiTitle": "Kinetic chain", "sessionId": "a"},
        {"type": "last-prompt", "lastPrompt": SECRET_PROMPT},
    ], age_s=3600)
    _session(root, "C--Users-me-AppData-Local-Claude-Data-x-scratch-1", "b", [
        {"type": "user", "cwd": "C:\\Users\\me\\AppData\\Local\\Claude-Data\\x\\scratch-1", "message": {"content": "hi"}},
        {"type": "ai-title", "aiTitle": "Wi-Fi problems"},
        {"type": "custom-title", "customTitle": "Fix the router\x1b[31m at home"},      # his own title wins
    ], age_s=120)
    _session(root, "D--NOVA", "old", [{"cwd": "D:\\NOVA"}, {"type": "ai-title", "aiTitle": "Ancient"}], age_s=9 * 86400)
    _session(root, "D--NOVA", "untitled", [{"cwd": "D:\\NOVA"}, {"type": "user", "message": {"content": "x"}}])


def test_only_titles_folders_and_times_are_taken(tmp_path):
    _typical(tmp_path)
    got = C.recent(tmp_path, NOW)
    assert [s["title"] for s in got] == ["Fix the router at home", "Kinetic chain"]       # newest first, none too old or untitled
    assert [s["project"] for s in got] == ["Cowork", "Hydrawav3 / Kinetic_chain"]
    text = C.describe(got, NOW)
    assert "Fix the router at home" in text and "in Hydrawav3 / Kinetic_chain: Kinetic chain" in text
    for leaked in ("hunter2", "merger", "secret answer"):
        assert leaked not in text


@pytest.mark.parametrize("cwd,name", [
    ("D:\\Hydrawav3\\Kinetic_chain\\app", "Hydrawav3 / Kinetic_chain"), ("D:\\NOVA", "NOVA"), ("C:\\Users\\patel", "home folder"),
    ("C:\\Users\\patel\\Projects\\site", "Projects / site"), ("/home/m/code/x", "code / x"),
    ("C:\\Users\\patel\\AppData\\Local\\Claude-Data\\claude_x\\scratch-workspaces\\abc", "Cowork"), ("", ""),
])
def test_project_names_as_he_would_say_them(cwd, name):
    assert C.project_name(cwd) == name


def test_titles_that_look_secret_or_long_are_cut_or_dropped(tmp_path):
    _session(tmp_path, "p", "s", [{"cwd": "D:\\x"}, {"type": "ai-title", "aiTitle": "Reset my password 4111 1111 1111 1111"}])
    _session(tmp_path, "p", "t", [{"cwd": "D:\\x"}, {"type": "ai-title", "aiTitle": "word " * 60}])
    got = C.recent(tmp_path, NOW)
    assert len(got) == 1 and len(got[0]["title"]) == C.MAX_TITLE and got[0]["title"].endswith("…")


def test_broken_lines_and_unreadable_files_are_skipped(tmp_path):
    p = _session(tmp_path, "p", "s", [{"cwd": "D:\\x"}])
    with p.open("a", encoding="utf-8") as f:
        f.write('{"type": "ai-title", "aiTitle": \n{not json "custom-title"\n')
        f.write(json.dumps({"type": "custom-title", "customTitle": "Still read"}) + "\n")
    assert [s["title"] for s in C.recent(tmp_path, NOW)] == ["Still read"]
    assert C.recent(tmp_path / "missing", NOW) == []


def test_at_most_eight_and_the_text_stays_short(tmp_path):
    for n in range(12):
        _session(tmp_path, f"D--proj{n}", f"s{n}", [{"cwd": f"D:\\proj{n}"}, {"type": "ai-title", "aiTitle": f"Session {n} " + "x" * 80}],
                 age_s=60 * (n + 1))
    got = C.recent(tmp_path, NOW)
    assert len(got) == C.MAX_SESSIONS and got[0]["title"].startswith("Session 0")
    assert len(C.describe(got, NOW)) <= C.MAX_CHARS


def test_when_reads_like_a_person_would_say_it():
    now = datetime(2026, 12, 2, 15, 0).timestamp()
    assert C._when(datetime(2026, 12, 2, 9, 5).timestamp(), now) == "today 9:05 am"
    assert C._when(datetime(2026, 12, 1, 21, 30).timestamp(), now) == "yesterday 9:30 pm"
    assert C._when(datetime(2026, 11, 29, 15, 49).timestamp(), now) == "Sunday 3:49 pm"


def test_the_list_reaches_the_hub_only_when_it_changes(tmp_path):
    _typical(tmp_path)
    sent = []
    sync = C.SessionSync(lambda url, body, t: sent.append((url, body)), root=tmp_path, clock=lambda: NOW)
    assert sync.check() is True and sent[0][0] == "/v1/memory/sessions"
    assert "Fix the router at home" in sent[0][1]["text"]
    assert sync.check() is False and len(sent) == 1
    _session(tmp_path, "D--NOVA", "new", [{"cwd": "D:\\NOVA"}, {"type": "ai-title", "aiTitle": "Focus mode ring"}], age_s=5)
    assert sync.check() is True and sent[-1][1]["text"].startswith("- today")
    away = C.SessionSync(lambda *a: (_ for _ in ()).throw(OSError("404")), root=tmp_path, clock=lambda: NOW)
    assert away.check() is False and away.check() is False             # tried, will try again
    assert C.SessionSync(lambda *a: sent.append(a), root=tmp_path, connected=lambda: False).check() is False


def test_laptop_to_hub_to_what_the_brain_reads(tmp_path):
    from nova.hub.service import HubError, HubService

    class _Model:
        model = "m"

        def available(self):
            return True

        def installed(self):
            return []

        def loaded(self):
            return []

    hub = tmp_path / "hub"
    hub.mkdir()
    (hub / "hub_owner").write_text("me@example.com\n")
    svc = HubService(model=_Model(), data_dir=hub)
    _typical(tmp_path / "laptop")
    sync = C.SessionSync(lambda url, body, t: getattr(svc, HubService.ROUTES[url])(body), root=tmp_path / "laptop", clock=lambda: NOW)
    assert sync.check() is True
    block = store_mod.default_store().context_block()
    assert "HIS RECENT CLAUDE SESSIONS ON THE LAPTOP" in block and "Kinetic chain" in block and "hunter2" not in block
    assert svc.health()["memory"]["sessions_at"]
    with pytest.raises(HubError):
        svc.put_sessions({"text": "x" * 1501})
    assert svc.put_sessions({"text": ""}) == {"ok": True, "chars": 0}
    assert "HIS RECENT CLAUDE SESSIONS" not in store_mod.default_store().context_block()
