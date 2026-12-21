"""files -- look through, read, write, move and tidy Manav's own files by voice (ADR 0048).

A place is said the way he says it: "Downloads", "Documents/CSE 575", "report.pdf". Replies use
the same short form (never C:\\Users\\...), so NOVA can hand it straight back.

Rules, checked with realpath on both ends every time something is changed (CLAUDE.md rule 3):
  * only inside his own folders and the drive his work is on (open_file.search_roots); never NOVA's
    own folder, program folders, hidden or system ones;
  * nothing is ever overwritten: a name that is taken gets " (2)";
  * nothing is made into a program or script, by writing or by renaming;
  * delete goes to the Recycle Bin and needs "Nova, confirm";
  * every change is written down first, and "undo that" puts the last one back.
Names and contents of files are outside text: after listing or reading, a change NOVA proposes
needs his confirmation, as with email. `tidy_folder` sorts by type without showing Claude a single
name, so "clean up my downloads" needs none.
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import shutil
import time
import zipfile
from pathlib import Path

from nova.log import get_logger
from nova.security.tiers import Tier
from nova.skills.registry import Reply, SkillCtx, skill

_log = get_logger("skills.files")

TEXTY = frozenset({".txt", ".md", ".csv", ".json", ".log", ".py", ".js", ".ts", ".html", ".css", ".xml", ".yaml", ".yml",
                   ".tex", ".srt", ".ini", ".toml", ".java", ".c", ".cpp", ".h", ".sql", ".r", ".ipynb"})
WRITABLE = frozenset({".txt", ".md", ".csv"})
MAX_READ, MAX_WRITE, MAX_LISTED, MAX_MOVED = 5500, 200_000, 60, 500
KINDS: dict[str, tuple[str, ...]] = {
    "Pictures": ("jpg", "jpeg", "png", "gif", "webp", "heic", "svg", "bmp", "tiff"),
    "Videos": ("mp4", "mov", "mkv", "avi", "webm"), "Audio": ("mp3", "wav", "m4a", "flac", "ogg"),
    "PDFs": ("pdf",), "Documents": ("doc", "docx", "txt", "md", "rtf", "odt", "tex"),
    "Slides": ("ppt", "pptx", "key"), "Spreadsheets": ("xls", "xlsx", "csv", "ods"),
    "Archives": ("zip", "rar", "7z", "tar", "gz"), "Installers": ("exe", "msi", "iso", "msix"),
    "Code": ("py", "js", "ts", "java", "c", "cpp", "h", "ipynb", "html", "css", "sql", "json"),
}


class FileError(ValueError):
    """Said to him as it is."""


# --- places ---------------------------------------------------------------------------------

def _roots() -> list[Path]:
    from nova.skills.open_file import search_roots

    return search_roots()


def _known(name: str) -> Path | None:
    """Desktop, Documents, Downloads...: where Windows really keeps them (OneDrive moves some)."""
    key = {"desktop": "Desktop", "documents": "Personal", "my documents": "Personal", "pictures": "My Pictures",
           "videos": "My Video", "music": "My Music", "downloads": "{374DE290-123F-4565-9164-39C4925E467B}"}.get(name.lower())
    if key is None:
        return None
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
                p = Path(winreg.QueryValueEx(k, key)[0])
                if p.is_dir():
                    return p
        except OSError:
            pass
    folder = "Documents" if name.lower() == "my documents" else name.capitalize()
    for base in (Path.home(), *sorted(Path.home().glob("OneDrive*"))):
        if (base / folder).is_dir():
            return base / folder
    return None


def _ours(path: Path) -> Path:
    """`path` for real, if it is somewhere NOVA may touch; else FileError."""
    from nova import ROOT
    from nova.skills.open_file import SKIP_DIRS
    from nova.system.winops import _inside

    raw = str(path)
    if raw.startswith(("\\\\", "//")) or "://" in raw:
        raise FileError("that's a network place, and I stay on this laptop")
    real = os.path.realpath(raw)
    root = next((r for r in (os.path.realpath(x) for x in _roots()) if _inside(real, r)), None)
    if root is None:
        raise FileError("that's outside your own folders")
    if _inside(real, os.path.realpath(ROOT)):
        raise FileError("that's my own folder, and I don't change myself that way")
    for part in Path(os.path.relpath(real, root)).parts:
        if part not in (".", "..") and (part.startswith((".", "$")) or part.lower() in SKIP_DIRS):
            raise FileError("that's a hidden or system folder")
    return Path(real)


def short(path: Path) -> str:
    """"Downloads/report.pdf": how a place is said and shown."""
    real = os.path.realpath(path)
    from nova.system.winops import _inside

    for name in ("Downloads", "Documents", "Desktop", "Pictures", "Videos", "Music"):
        base = _known(name)
        if base is not None and _inside(real, os.path.realpath(base)):
            rel = os.path.relpath(real, os.path.realpath(base)).replace("\\", "/")
            return name if rel == "." else f"{name}/{rel}"
    home = os.path.realpath(Path.home())
    if _inside(real, home):
        return os.path.relpath(real, home).replace("\\", "/")
    return real.replace("\\", "/")


def place(said: str, *, folder: bool | None = None) -> Path:
    """The file or folder he means. `folder`: must it be one?"""
    s = " ".join(str(said or "").replace("\\", "/").split()).strip("/ \"'")
    s = re.sub(r"(?i)^(?:my|the)\s+|\s+folder$", "", s)
    if not s:
        raise FileError("which one?")
    head, _, rest = s.partition("/")
    base = _known(head)
    if base is not None:
        p = base / rest if rest else base
    elif re.match(r"(?i)[a-z]:(/|$)", s) or s.startswith("/"):
        p = Path(s + ("/" if s.endswith(":") else ""))
    else:
        p = Path.home() / s
    if not p.exists():
        from nova.skills.open_file import find

        # said by name only: the one clear match, or say what the choices are
        hits = find(Path(s).name, _roots(), want_folder=folder)
        if not hits:
            raise FileError(f"I couldn't find {s}")
        close = [h for h in hits if hits[0][0] - h[0] <= 0.04]
        if len(close) > 1:
            raise FileError("I found a few: " + "; ".join(short(h[1]) for h in close[:3]) + ". Which one?")
        p = hits[0][1]
    p = _ours(p)
    if folder is True and not p.is_dir():
        raise FileError(f"{short(p)} isn't a folder")
    if folder is False and not p.is_file():
        raise FileError(f"{short(p)} isn't a file")
    return p


def _name(said: str) -> str:
    """A file or folder name that is only a name, and not a program's."""
    from nova.system.winops import RUNNABLE

    n = " ".join(str(said or "").split()).strip(" .")
    if not n or len(n) > 150 or re.search(r'[<>:"/\\|?*\x00-\x1f]', n) or n.startswith("$"):
        raise FileError("that isn't a name I can use")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", n):
        raise FileError("Windows keeps that name for itself")
    if Path(n).suffix.lower().lstrip(".") in RUNNABLE:
        raise FileError("I don't make programs or scripts out of files")
    return n


def _free(path: Path) -> Path:
    """`path`, or the same with (2), (3)... if something is already there."""
    if not os.path.lexists(path):
        return path
    for n in range(2, 1000):
        p = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not os.path.lexists(p):
            return p
    raise FileError("there are too many files with that name")


# --- undo -------------------------------------------------------------------------------------

def _undo_path() -> Path:
    from nova import DATA_DIR

    return DATA_DIR / "file_undo.json"


def _log_change(steps: list[dict[str, str]]) -> None:
    p = _undo_path()
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
        old = old if isinstance(old, list) else []
    except (OSError, ValueError):
        old = []
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps((old + [{"at": time.time(), "steps": steps}])[-20:]), encoding="utf-8")
    os.replace(tmp, p)


def _move(pairs: list[tuple[Path, Path]]) -> int:
    """Move each file (never onto something), and write down how to put them back."""
    steps, failed = [], 0
    for src, dst in pairs:
        src = _ours(src)
        dst = _free(_ours(dst.parent) / dst.name)
        try:
            shutil.move(str(src), str(dst))
        except OSError:            # open in another program, usually
            failed += 1
            continue
        steps.append({"did": "move", "from": str(src), "to": str(dst)})
    if steps:
        _log_change(steps)
    if failed and not steps:
        raise FileError("Windows wouldn't let me; it may be open in another program")
    return len(steps)


# --- reading -----------------------------------------------------------------------------------

def _docx(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > 20_000_000:
            raise FileError("that document is too big for me to read")
        xml = z.read(info).decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    out = re.sub(r"<[^>]{0,2000}>", "", xml)
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        out = out.replace(a, b)
    return out


def contents(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".docx":
        try:
            return _docx(path)
        except (zipfile.BadZipFile, KeyError):
            raise FileError("that Word file won't open") from None
    if ext not in TEXTY:
        raise FileError(f"I can't read {ext.lstrip('.') or 'that kind of'} files yet, but I can open it for you")
    with open(path, "rb") as f:
        return f.read(2_000_000).decode("utf-8", "replace")


async def _do(fn, *args, **kw) -> Reply:
    try:
        return Reply(text=await asyncio.to_thread(fn, *args, **kw))
    except FileError as exc:
        text = str(exc)
        return Reply(text=text[:1].upper() + text[1:] + ("" if text.endswith(("?", ".")) else "."), success=False)
    except OSError as exc:
        _log.warning("file work failed (%s)", type(exc).__name__)
        return Reply(text="Windows wouldn't let me do that; it may be open in another program.", success=False)


# --- the skills --------------------------------------------------------------------------------

@skill(name="list_folder", tier=Tier.READ, examples=["what's in my downloads", "list the CSE 575 folder", "what did I download today"],
       description="List what is in one of Manav's folders, newest first. Parameters: folder (str, e.g. 'Downloads' or "
                   "'Documents/CSE 575'), only (str, optional: a pattern like '*.pdf').",
       trusts_input=False, untrusted_output=True)
async def list_folder(ctx: SkillCtx, folder: str, only: str = "") -> Reply:
    def work() -> str:
        p = place(folder, folder=True)
        rows = [e for e in os.scandir(p) if not e.name.startswith((".", "~$", "desktop.ini"))
                and (not only or fnmatch.fnmatch(e.name.lower(), only.lower()))]
        rows.sort(key=lambda e: e.stat(follow_symlinks=False).st_mtime, reverse=True)
        if not rows:
            return f"{short(p)} has nothing{' like that' if only else ''} in it."
        lines = [f"{e.name}{'/' if e.is_dir() else ''} ({time.strftime('%d %b %Y', time.localtime(e.stat(follow_symlinks=False).st_mtime))})"
                 for e in rows[:MAX_LISTED]]
        more = f"\n...and {len(rows) - MAX_LISTED} more" if len(rows) > MAX_LISTED else ""
        return f"{short(p)}: {len(rows)} things, newest first.\n" + "\n".join(lines) + more
    return await _do(work)


@skill(name="read_file", tier=Tier.READ, examples=["read my notes file", "what does the readme say", "summarize essay.docx"],
       description="Read a text, Markdown, CSV, code or Word file of Manav's so you can answer about it. Parameters: file "
                   "(str: its name or place, e.g. 'Documents/essay.docx'), part (str, optional: '2' for the next part of a long file).",
       trusts_input=False, untrusted_output=True)
async def read_file(ctx: SkillCtx, file: str, part: str = "1") -> Reply:
    def work() -> str:
        p = place(file, folder=False)
        text = contents(p)
        n = max(1, int(part)) if str(part).strip().isdigit() else 1
        total = max(1, -(-len(text) // MAX_READ))
        piece = text[(n - 1) * MAX_READ: n * MAX_READ]
        if not piece.strip():
            return f"{short(p)} is empty." if n == 1 else "That's the end of it."
        return f"{short(p)}, part {n} of {total}:\n{piece}"
    return await _do(work)


@skill(name="write_file", tier=Tier.ACT, examples=["make a note called ideas with these points", "save that as a file on my desktop"],
       description="Make a new text file (.txt, .md or .csv) with the text given. Never replaces a file. Parameters: name (str, e.g. "
                   "'packing list.md'), text (str: everything that goes in it), folder (str, optional; default Documents).",
       trusts_input=False, confirm_phrase="make a file called {name}")
async def write_file(ctx: SkillCtx, name: str, text: str, folder: str = "Documents") -> Reply:
    def work() -> str:
        n = _name(name)
        if not Path(n).suffix:
            n += ".txt"
        if Path(n).suffix.lower() not in WRITABLE:
            raise FileError("I can make .txt, .md and .csv files")
        if len(text) > MAX_WRITE:
            raise FileError("that's too much for one file")
        p = _free(place(folder, folder=True) / n)
        _ours(p)
        with open(p, "x", encoding="utf-8", newline="\n") as f:
            f.write(text.rstrip() + "\n")
        _log_change([{"did": "make", "to": str(p)}])
        return f"Made {short(p)}."
    return await _do(work)


@skill(name="edit_file", tier=Tier.ACT, examples=["add milk to my packing list file", "change Friday to Monday in my plan file"],
       description="Change a .txt, .md or .csv file of Manav's. Parameters: file (str), add (str, optional: text to put at the end), "
                   "find (str, optional: exact words to change) and replace (str, what they become).",
       trusts_input=False, confirm_phrase="change the file {file}")
async def edit_file(ctx: SkillCtx, file: str, add: str = "", find: str = "", replace: str = "") -> Reply:
    def work() -> str:
        p = place(file, folder=False)
        if p.suffix.lower() not in WRITABLE:
            raise FileError("I can change .txt, .md and .csv files")
        if p.stat().st_size > 2_000_000:
            raise FileError("that file is too big for me to change")
        try:
            old = p.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise FileError("that file isn't plain text I can change safely") from None
        new = old
        if find:
            if find not in old:
                raise FileError("I couldn't find those words in it")
            new = old.replace(find, replace)
        if add:
            new = new.rstrip("\r\n") + ("\n" if new.strip() else "") + add.rstrip() + "\n"
        if new == old:
            raise FileError("what should I change in it?")
        from nova import DATA_DIR

        keep = DATA_DIR / "file_backups"
        keep.mkdir(parents=True, exist_ok=True)
        backup = keep / f"{int(time.time() * 1000)}-{p.name}"
        shutil.copy2(p, backup)
        for stale in sorted(keep.iterdir())[:-40]:
            stale.unlink(missing_ok=True)
        tmp = p.with_name(p.name + ".nova-tmp")
        with open(tmp, "x", encoding="utf-8", newline="") as f:
            f.write(new)
        os.replace(tmp, p)
        _log_change([{"did": "edit", "to": str(p), "from": str(backup)}])
        return f"Changed {short(p)}."
    return await _do(work)


@skill(name="move_files", tier=Tier.ACT,
       examples=["move the essay to my CSE 575 folder", "put all the PDFs from downloads into documents"],
       description="Move one file or folder, or every file matching a pattern, into another folder. Parameters: what (str: a "
                   "name or place such as 'Downloads/essay.docx', or a pattern such as 'Downloads/*.pdf'), to (str: the folder, "
                   "e.g. 'Documents/CSE 575'; its last part is made if it isn't there).",
       trusts_input=False, confirm_phrase="move {what} to {to}")
async def move_files(ctx: SkillCtx, what: str, to: str) -> Reply:
    def work() -> str:
        pattern = Path(what.replace("\\", "/")).name
        if re.search(r"[*?\[]", pattern):
            src = place(what.replace("\\", "/").rpartition("/")[0], folder=True)
            files = [Path(e.path) for e in os.scandir(src) if e.is_file(follow_symlinks=False)
                     and fnmatch.fnmatch(e.name.lower(), pattern.lower()) and not e.name.startswith((".", "~$"))]
            if not files:
                raise FileError(f"nothing in {short(src)} matches that")
        else:
            files = [place(what)]
        if len(files) > MAX_MOVED:
            raise FileError(f"that's {len(files)} files, more than I move in one go")
        dest = _dest(to)
        if any(f == dest or f in dest.parents for f in files):
            raise FileError("I can't put a folder inside itself")
        n = _move([(f, dest / f.name) for f in files if f.parent != dest])
        if n == 0:
            raise FileError("it's already there")
        return (f"Moved {files[0].name} to {short(dest)}." if len(files) == 1 else f"Moved {n} files to {short(dest)}.")
    return await _do(work)


def _dest(to: str) -> Path:
    s = to.replace("\\", "/").strip("/ ")
    try:
        if _known(s.partition("/")[0]) is not None and "/" in s and not (_known(s.partition("/")[0]) / s.partition("/")[2]).exists():
            parent, _, last = s.rpartition("/")
            new = place(parent, folder=True) / _name(last)
            _ours(new)
            new.mkdir()
            return new
    except FileExistsError:
        pass
    return place(s, folder=True)


@skill(name="rename_file", tier=Tier.ACT, examples=["rename that essay to final essay", "call the scan passport copy instead"],
       description="Rename a file or folder of Manav's. Parameters: file (str: its name or place), name (str: the new name; the "
                   "ending such as .pdf is kept).",
       trusts_input=False, confirm_phrase="rename {file} to {name}")
async def rename_file(ctx: SkillCtx, file: str, name: str) -> Reply:
    def work() -> str:
        p = place(file)
        if p in [Path(os.path.realpath(r)) for r in _roots()]:
            raise FileError("I won't rename one of your main folders")
        new = _name(name)
        if p.is_file() and Path(new).suffix.lower() != p.suffix.lower():
            new = _name(new + p.suffix) if p.suffix.lower().lstrip(".") not in _runnable() else new + p.suffix
        _move([(p, p.with_name(new))])
        return f"It's called {new} now."
    return await _do(work)


def _runnable() -> frozenset[str]:
    from nova.system.winops import RUNNABLE

    return RUNNABLE


@skill(name="make_folder", tier=Tier.ACT, examples=["make a folder called taxes in documents"],
       description="Make a new folder. Parameters: name (str), inside (str, optional: where; default Documents).",
       trusts_input=False, confirm_phrase="make a folder called {name}")
async def make_folder(ctx: SkillCtx, name: str, inside: str = "Documents") -> Reply:
    def work() -> str:
        p = place(inside, folder=True) / _name(name)
        _ours(p)
        if p.exists():
            raise FileError(f"there's already a {short(p)}")
        p.mkdir()
        _log_change([{"did": "folder", "to": str(p)}])
        return f"Made {short(p)}."
    return await _do(work)


@skill(name="tidy_folder", tier=Tier.ACT, examples=["clean up my downloads", "organise my desktop", "tidy the downloads folder"],
       description="Tidy a messy folder: its loose files are sorted by type into folders inside it (Pictures, PDFs, Installers...). "
                   "Folders and shortcuts stay where they are, nothing is deleted, and it can be undone. Parameter: folder (str).",
       trusts_input=False, confirm_phrase="sort the files in {folder} into folders by type")
async def tidy_folder(ctx: SkillCtx, folder: str) -> Reply:
    def work() -> str:
        p = place(folder, folder=True)
        where = {ext: kind for kind, exts in reversed(KINDS.items()) for ext in exts}
        pairs, counts = [], {}
        for e in os.scandir(p):
            ext = Path(e.name).suffix.lower().lstrip(".")
            if not e.is_file(follow_symlinks=False) or e.name.startswith((".", "~$")) or ext in ("ini", "lnk", "url", "crdownload", "part", "tmp"):
                continue
            kind = where.get(ext, "Other")
            pairs.append((Path(e.path), p / kind / e.name))
        if not pairs:
            raise FileError(f"{short(p)} is already tidy")
        for kind in {d.parent.name for _s, d in pairs[:MAX_MOVED]}:
            (p / kind).mkdir(exist_ok=True)
        n = _move(pairs[:MAX_MOVED])
        for _s, d in pairs[:MAX_MOVED]:
            counts[d.parent.name] = counts.get(d.parent.name, 0) + 1
        top = ", ".join(f"{c} in {k}" for k, c in sorted(counts.items(), key=lambda kv: -kv[1])[:4])
        return f"Sorted {n} files in {short(p)}: {top}. Say undo that if you want it back."
    return await _do(work)


async def _which(ctx: SkillCtx, params: dict) -> dict | None:
    """What the question names is the file that was really found, not the words he used."""
    try:
        return {"file": await asyncio.to_thread(lambda: short(place(str(params.get("file", "")))))}
    except (FileError, OSError):
        return None


@skill(name="delete_file", tier=Tier.CONFIRM, examples=["delete the old essay", "bin that screenshot"],
       description="Put a file or folder of Manav's in the Recycle Bin (he can get it back from there). Parameter: file (str).",
       trusts_input=False, confirm_phrase="put {file} in the Recycle Bin", resolve_for_confirm=_which)
async def delete_file(ctx: SkillCtx, file: str) -> Reply:
    def work() -> str:
        p = place(file)
        if p in [Path(os.path.realpath(r)) for r in _roots()] or p in [_known(k) for k in ("Desktop", "Documents", "Downloads")]:
            raise FileError("I won't delete one of your main folders")
        said = short(p)
        _recycle(p)
        if p.exists():
            raise FileError("Windows wouldn't let me; it may be open in another program")
        return f"{said} is in the Recycle Bin."
    return await _do(work)


def _recycle(path: Path) -> None:
    """The Recycle Bin or nothing: a file that is too big for it is refused, never erased."""
    from win32com.shell import shell, shellcon

    code, aborted = shell.SHFileOperation((0, shellcon.FO_DELETE, str(path), None, shellcon.FOF_ALLOWUNDO | shellcon.FOF_NOCONFIRMATION
                                           | shellcon.FOF_NOERRORUI | shellcon.FOF_SILENT | 0x4000, None, None))
    if code or aborted:
        raise FileError("Windows wouldn't put it in the Recycle Bin")


@skill(name="undo_files", tier=Tier.ACT, examples=["undo that move", "put those files back", "undo the tidy up"],
       description="Put back the last change NOVA made to his files (a move, rename, tidy, edit or new file). No parameters.",
       trusts_input=False, confirm_phrase="undo my last change to your files")
async def undo_files(ctx: SkillCtx) -> Reply:
    def work() -> str:
        p = _undo_path()
        try:
            changes = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            changes = []
        if not isinstance(changes, list) or not changes:
            raise FileError("there's nothing to undo")
        steps, back, folders = changes[-1].get("steps") or [], 0, set()
        for s in reversed(steps):
            to = Path(s["to"])
            try:
                if s["did"] == "move" and to.exists():
                    home = Path(s["from"])
                    _ours(to), _ours(home.parent)
                    shutil.move(str(to), str(_free(home)))
                    folders.add(to.parent)
                    back += 1
                elif s["did"] == "edit" and Path(s["from"]).is_file() and to.is_file():
                    shutil.copyfile(s["from"], _ours(to))
                    back += 1
                elif s["did"] == "make" and to.is_file():
                    _recycle(_ours(to))
                    back += 1
                elif s["did"] == "folder" and to.is_dir():
                    _ours(to).rmdir()             # only if it is still empty
                    back += 1
            except (OSError, FileError):
                continue
        for f in folders:                         # folders the tidy made and that are empty again
            try:
                if f.name in KINDS or f.name == "Other":
                    f.rmdir()
            except OSError:
                pass
        p.write_text(json.dumps(changes[:-1]), encoding="utf-8")
        if not back:
            raise FileError("I couldn't put that one back")
        return "Put it back." if back == 1 else f"Put {back} files back."
    return await _do(work)
