"""His files by voice (ADR 0048): nothing overwritten, nothing outside his folders, all of it undoable."""
from __future__ import annotations

import os
import zipfile

import pytest

import nova
from nova.security.tiers import Tier
from nova.skills import files as F
from nova.skills.registry import get_skill


@pytest.fixture
def home(tmp_path, monkeypatch):
    base = tmp_path / "home"
    for d in ("Downloads", "Documents/CSE 575", "Desktop"):
        (base / d).mkdir(parents=True)
    monkeypatch.setattr(F, "_roots", lambda: [base / "Downloads", base / "Documents", base / "Desktop"])
    monkeypatch.setattr(F, "_known", lambda n: base / n.capitalize() if n.lower() in ("downloads", "documents", "desktop") else None)
    monkeypatch.setattr(F, "_undo_path", lambda: tmp_path / "undo.json")
    monkeypatch.setattr(nova, "DATA_DIR", tmp_path / "data")
    binned = []
    monkeypatch.setattr(F, "_recycle", lambda p: (binned.append(p), os.rename(p, tmp_path / f"bin-{len(binned)}")))
    return base


async def run(skill_name, **kw):
    return await get_skill(skill_name).handler(None, **kw)


async def test_list_read_and_write(home):
    (home / "Downloads" / "notes.txt").write_text("rent is due friday")
    r = await run("list_folder", folder="my Downloads")
    assert r.success and "Downloads: 1 things" in r.text and "notes.txt" in r.text and str(home) not in r.text
    assert "rent is due" in (await run("read_file", file="Downloads/notes.txt")).text
    r = await run("write_file", name="ideas", text="one\ntwo", folder="Desktop")
    assert r.text == "Made Desktop/ideas.txt." and (home / "Desktop/ideas.txt").read_text() == "one\ntwo\n"
    r = await run("write_file", name="ideas.txt", text="other", folder="Desktop")
    assert r.text == "Made Desktop/ideas (2).txt." and (home / "Desktop/ideas.txt").read_text() == "one\ntwo\n"      # never replaced


async def test_a_word_file_can_be_read(home):
    p = home / "Documents" / "essay.docx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("word/document.xml", "<w:p><w:t>Cats &amp; dogs</w:t></w:p><w:p><w:t>End</w:t></w:p>")
    assert "Cats & dogs\nEnd" in (await run("read_file", file="Documents/essay.docx")).text
    p.write_text("not a zip")
    assert not (await run("read_file", file="Documents/essay.docx")).success


async def test_a_long_file_comes_in_parts(home):
    (home / "Documents" / "long.md").write_text("a" * F.MAX_READ + "THE END")
    assert "part 1 of 2" in (await run("read_file", file="Documents/long.md")).text
    assert "THE END" in (await run("read_file", file="Documents/long.md", part="2")).text


async def test_edit_and_undo(home):
    p = home / "Documents" / "plan.md"
    p.write_text("Friday: gym\n")
    assert (await run("edit_file", file="Documents/plan.md", find="Friday", replace="Monday", add="Sunday: rest")).success
    assert p.read_text() == "Monday: gym\nSunday: rest\n"
    assert not (await run("edit_file", file="Documents/plan.md", find="nothing like it", replace="x")).success
    assert (await run("undo_files")).text == "Put it back." and p.read_text() == "Friday: gym\n"
    assert not (await run("undo_files")).success


async def test_move_one_many_and_undo(home):
    for n in ("a.pdf", "b.PDF", "c.txt"):
        (home / "Downloads" / n).write_text(n)
    (home / "Documents" / "a.pdf").write_text("already here")
    r = await run("move_files", what="Downloads/*.pdf", to="Documents")
    assert r.text == "Moved 2 files to Documents."
    assert (home / "Documents/a.pdf").read_text() == "already here" and (home / "Documents/a (2).pdf").read_text() == "a.pdf"
    assert (await run("undo_files")).text == "Put 2 files back."
    assert sorted(os.listdir(home / "Downloads")) == ["a.pdf", "b.PDF", "c.txt"]
    r = await run("move_files", what="Downloads/c.txt", to="Documents/New place")
    assert r.text == "Moved c.txt to Documents/New place."                    # its last part is made
    assert not (await run("move_files", what="Documents/New place", to="Documents/New place")).success


async def test_rename_keeps_the_ending_and_makes_no_programs(home):
    (home / "Documents" / "essay.docx").write_text("x")
    assert (await run("rename_file", file="Documents/essay.docx", name="final essay")).text == "It's called final essay.docx now."
    for bad in ("evil.exe", "../../out", "a/b", "con", "x.bat"):
        assert not (await run("rename_file", file="Documents/final essay.docx", name=bad)).success, bad
        assert not (await run("write_file", name=bad, text="x")).success, bad


async def test_tidy_sorts_by_type_and_goes_back(home):
    for n in ("p.png", "q.JPG", "r.pdf", "s.exe", "odd.zzz", "Brave.lnk", "half.crdownload"):
        (home / "Downloads" / n).write_text(n)
    (home / "Downloads" / "Keep me").mkdir()
    r = await run("tidy_folder", folder="downloads")
    assert r.text.startswith("Sorted 5 files in Downloads: 2 in Pictures")
    assert "p.png" not in r.text                                               # no names: it doesn't count as outside text
    assert get_skill("tidy_folder").untrusted_output is False
    assert (home / "Downloads/Brave.lnk").exists() and (home / "Downloads/Keep me").is_dir()
    assert (await run("undo_files")).text == "Put 5 files back."
    assert sorted(os.listdir(home / "Downloads")) == sorted(["p.png", "q.JPG", "r.pdf", "s.exe", "odd.zzz", "Brave.lnk", "half.crdownload", "Keep me"])


async def test_only_his_own_folders(home, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("no")
    if os.name == "nt":                 # a junction needs no special rights, on his laptop or for anyone else
        import _winapi

        _winapi.CreateJunction(str(tmp_path), str(home / "Documents" / "link"))
    else:
        (home / "Documents" / "link").symlink_to(tmp_path)
    (home / "Documents" / ".hidden").mkdir()
    (home / "Documents" / ".hidden" / "k.txt").write_text("k")
    for bad in (str(secret), "Documents/../../secret.txt", "Documents/link/secret.txt", "Documents/.hidden/k.txt", "//server/share/x"):
        for skill, kw in (("read_file", {"file": bad}), ("move_files", {"what": bad, "to": "Desktop"}), ("delete_file", {"file": bad})):
            r = await run(skill, **kw)
            assert not r.success and "no" != r.text, (skill, bad)
    assert secret.read_text() == "no" and os.listdir(home / "Desktop") == []


async def test_novas_own_folder_is_not_his_files(home, monkeypatch):
    monkeypatch.setattr(nova, "ROOT", home / "Documents" / "NOVA")
    (home / "Documents" / "NOVA").mkdir()
    (home / "Documents" / "NOVA" / "x.txt").write_text("x")
    assert not (await run("read_file", file="Documents/NOVA/x.txt")).success


async def test_delete_goes_to_the_bin_and_main_folders_stay(home):
    (home / "Documents" / "old.txt").write_text("x")
    assert get_skill("delete_file").tier is Tier.CONFIRM
    assert (await run("delete_file", file="Documents/old.txt")).text == "Documents/old.txt is in the Recycle Bin."
    assert not (await run("delete_file", file="Documents")).success and (home / "Documents").is_dir()
    (home / "Documents" / "CSE 575" / "w.txt").write_text("w")
    assert await get_skill("delete_file").resolve_for_confirm(None, {"file": "Documents/CSE 575/w.txt"}) == {"file": "Documents/CSE 575/w.txt"}


def test_names_and_contents_count_as_outside_text_and_nothing_is_on_the_own_words_list():
    for n in ("list_folder", "read_file"):
        assert get_skill(n).untrusted_output is True and get_skill(n).tier is Tier.READ
    for n in ("write_file", "edit_file", "move_files", "rename_file", "make_folder", "tidy_folder", "delete_file", "undo_files"):
        assert get_skill(n).own_words is None and get_skill(n).tier in (Tier.ACT, Tier.CONFIRM)
