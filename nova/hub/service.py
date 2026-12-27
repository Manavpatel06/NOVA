"""What nova-hub does for each request (2026-11-22, docs/decisions/0019).

Plain methods with no network code -- nova.hub.listener owns the socket and
calls these, so everything here is testable directly.

Who may ask: `tailscale serve` publishes the hub's 127.0.0.1 port to Manav's
tailnet over HTTPS and adds a Tailscale-User-Login header naming the person
whose device sent the request. Only the owner recorded by `nova-hub login`
(data/hub_owner) gets /v1/route and /v1/memory; with no owner file nobody
does (fail closed). /v1/health is open to the hub itself and the tailnet.
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

from nova.hub.local_model import MAX_TEXT, MAX_TOOLS
from nova.hub.reminders import ReminderError, ReminderStore
from nova.log import get_logger

_log = get_logger("hub.service")

#: memory files the laptop may mirror here: flat or one folder deep
#: (journal/2026-11-22.md), plain text types only.
_MEMORY_REL = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,80}(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,80})?$")
_MEMORY_SUFFIXES = (".json", ".md", ".txt")
MAX_MEMORY_BYTES = 5_000_000
MAX_MEMORY_FILES = 2000


class HubError(ValueError):
    """A bad request: the listener answers 400 with this message."""


class HubService:
    #: owner-only JSON calls: path -> method. The listener serves these over
    #: HTTP; NOVA running on the hub calls them in-process (call()).
    ROUTES = {
        "/v1/route": "route",
        "/v1/reminders": "add_reminder",
        "/v1/reminders/list": "list_reminders",
        "/v1/reminders/cancel": "cancel_reminder",
        "/v1/reminders/move": "move_reminder",
        "/v1/brain/start": "brain_start",
        "/v1/brain/send": "brain_send",
        "/v1/brain/close": "brain_close",
        "/v1/forge/request": "forge_request",
        "/v1/forge/list": "forge_list",
        "/v1/forge/ready": "forge_ready",
        "/v1/forge/apply": "forge_apply",
        "/v1/forge/discard": "forge_discard",
        "/v1/talk": "talk_turn",
        "/v1/talk/more": "talk_more",
        "/v1/link/poll": "link_poll",
        "/v1/link/result": "link_result",
        "/v1/link/hear": "link_hear",
        "/v1/link/playing": "link_playing",
        "/v1/phone/call": "phone_call",
        "/v1/build/start": "build_start",
        "/v1/build/list": "build_list",
        "/v1/connectors": "connectors_status",
        "/v1/heard": "heard_log",
        "/v1/memory/card": "put_card",
        "/v1/memory/sessions": "put_sessions",
        "/v1/iphone/opened": "iphone_opened",
    }

    def __init__(
        self,
        *,
        model: Any,
        data_dir: Path,
        owner_path: Path | None = None,
        clock: Callable[[], float] = time.time,
        reminders: ReminderStore | None = None,
        notifier: Any = None,
        brain: Any = None,
        forge: Any = None,
        talk: Any = None,
        devices: Any = None,
        phone: Any = None,
        builder: Any = None,
        face: Any = None,
    ) -> None:
        self.face = face
        self.phone = phone
        self.builder = builder
        self.brain = brain
        self.forge = forge
        self.talk = talk
        self.devices = devices
        self._model = model
        self.reminders = reminders or ReminderStore(Path(data_dir) / "reminders.json", clock=clock)
        self._notifier = notifier
        self._data_dir = Path(data_dir)
        self._owner_path = Path(owner_path) if owner_path is not None else self._data_dir / "hub_owner"
        self._clock = clock
        self._started = clock()
        self._model_lock = threading.Lock()
        self._state_path = self._data_dir / "hub_state.json"
        self._spoken: set[Any] = set()      # reminders already said out loud (ADR 0046)

    def call(self, path: str, body: Any) -> dict[str, Any]:
        """One owner-only call made from inside the hub (NOVA's own skills)."""
        name = self.ROUTES.get(path)
        if name is None:
            raise HubError(f"no such call: {path}")
        return getattr(self, name)(body)

    def talk_more(self, body: Any) -> dict[str, Any]:
        """The next piece of a long reply's speech."""
        if self.talk is None:
            raise HubError("NOVA isn't running on the hub (see nova-hub logs)")
        return self.talk.more(body)

    def talk_turn(self, body: Any) -> dict[str, Any]:
        """One thing said on the talk page (ADR 0023)."""
        if self.talk is None:
            raise HubError("NOVA isn't running on the hub (see nova-hub logs)")
        return self.talk.handle(body)

    # --- NOVA Link: the laptop helper (ADR 0024) -----------------------------

    def _devices(self):
        if self.devices is None:
            raise HubError("NOVA isn't running on the hub (see nova-hub logs)")
        return self.devices

    def link_poll(self, body: Any) -> dict[str, Any]:
        from nova.hub.devices import DeviceError

        try:
            return self._devices().poll(body)
        except DeviceError as exc:
            raise HubError(str(exc)) from None

    def link_result(self, body: Any) -> dict[str, Any]:
        from nova.hub.devices import DeviceError

        try:
            return self._devices().result(body)
        except DeviceError as exc:
            raise HubError(str(exc)) from None

    def link_hear(self, body: Any) -> dict[str, Any]:
        """One sentence heard by a device's mic; acted on only if it was
        addressed to NOVA (or answers NOVA's question)."""
        if self.talk is None:
            raise HubError("NOVA isn't running on the hub (see nova-hub logs)")
        return self.talk.hear(body)

    def link_playing(self, body: Any) -> dict[str, Any]:
        """Which piece of NOVA's reply a device is playing (ADR 0051)."""
        if self.talk is None:
            raise HubError("NOVA isn't running on the hub (see nova-hub logs)")
        return self.talk.playing(body)

    def face_state(self) -> dict[str, Any]:
        """What NOVA's face on the hub's screen shows (ADR 0028)."""
        if self.face is None:
            return {"mode": "idle", "heard": "", "said": "", "source": "", "seq": 0, "laptop": False}
        return self.face.state()

    # --- building with Claude Code (ADR 0027) ---------------------------------------

    def build_start(self, body: Any) -> dict[str, Any]:
        if self.builder is None:
            raise HubError("building isn't set up on the hub")
        if not isinstance(body, dict):
            raise HubError("body must be a JSON object")
        name = body.get("name") if isinstance(body.get("name"), str) else ""
        try:
            return self.builder.start(body.get("request"), name)
        except ValueError as exc:
            raise HubError(str(exc)) from None

    connectors: Any = None   # connected apps (ADR 0030), set by serve()
    aloud: Any = None        # say a line out loud on the laptop too, when he has asked for that (ADR 0046)

    def iphone_opened(self, body: Any) -> dict[str, Any]:
        """His iPhone's Shortcuts automation: "he just opened this app" (ADR 0046). The answer is
        one line for the phone to show, or an empty one."""
        pocket = getattr(self.talk, "pocket", None)
        if pocket is None:
            return {"say": "", "count": 0}
        if not isinstance(body, dict):
            raise HubError('body must be {"app": "<name>"}')
        return pocket.opened(body)

    def heard_log(self, body: Any = None) -> dict[str, Any]:
        """The last sentences NOVA acted on from the always-open mics, and why
        (ADR 0035; RAM only, owner only). Speech NOVA ignored is never kept."""
        if self.talk is None:
            return {"heard": []}
        return {"heard": list(getattr(self.talk, "heard_log", []))}

    def connectors_status(self, body: Any = None) -> dict[str, Any]:
        """Which connected apps are running, and how many tools each offers (no secrets)."""
        if self.connectors is None:
            return {"connectors": []}
        return {"connectors": self.connectors.status()}

    def build_list(self, body: Any = None) -> dict[str, Any]:
        if self.builder is None:
            return {"builds": []}
        return {"builds": [{"project": b["slug"], "status": b["status"], "summary": b["summary"][:400],
                            "request": b["request"][:200]} for b in self.builder.list()]}

    # --- phone calls (ADR 0025) -------------------------------------------------

    def phone_call(self, body: Any) -> dict[str, Any]:
        """NOVA calls Manav (owner-only, like every JSON route)."""
        from nova.hub.phone import PhoneError

        if self.phone is None:
            raise HubError("phone calls aren't set up (run: nova-hub phone)")
        message = body.get("message") if isinstance(body, dict) else None
        if not isinstance(message, str):
            raise HubError('body must be {"message": "..."}')
        try:
            return self.phone.call_me(message)
        except PhoneError as exc:
            raise HubError(str(exc)) from None

    def phone_address(self) -> str | None:
        """The address for the carrier's console (owner-only page /phone-setup)."""
        return self.phone.webhook_address() if self.phone is not None else None

    def phone_note(self, what: str, **more: Any) -> None:
        """Something on the phone line the listener turned away itself."""
        if self.phone is not None:
            self.phone.note(what, **more)

    def phone_webhook(self, route: str, query: str, form: dict[str, str], signature: Any) -> tuple[int, str]:
        if self.phone is None:
            return 404, '<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>'
        return self.phone.webhook(route, query, form, signature)

    # --- who --------------------------------------------------------------

    def owner(self) -> str:
        try:
            return self._owner_path.read_text(encoding="utf-8").strip().lower()
        except OSError:
            return ""

    def is_owner(self, login: str | None) -> bool:
        owner = self.owner()
        return bool(owner) and bool(login) and login.strip().lower() == owner

    def hub_name(self) -> str:
        try:
            return (self._data_dir / "hub_name").read_text(encoding="utf-8").strip().lower().rstrip(".")
        except OSError:
            return ""

    def host_ok(self, host: str | None, port: int) -> bool:
        """The request was addressed to this hub, not to some other name
        that resolves to it (DNS rebinding from a web page open on the hub):
        its Tailscale name (as `tailscale serve` forwards it) or the
        loopback address itself."""
        h = (host or "").strip().lower().rstrip(".")
        allowed = {f"127.0.0.1:{port}"}
        name = self.hub_name()
        if name:
            allowed |= {name, f"{name}:443"}
        return h in allowed

    # --- /v1/health -------------------------------------------------------

    def health(self, *, full: bool = True) -> dict[str, Any]:
        """Everything for the owner (and the hub itself); just ok/not-ok for
        any other device on the tailnet."""
        if not full:
            return {"ok": True}
        out: dict[str, Any] = {
            "ok": True,
            "uptime_s": int(self._clock() - self._started),
            "model": self._model.model,
            "owner_set": bool(self.owner()),
        }
        try:
            installed = self._model.installed()
            loaded = self._model.loaded()
            out["ollama"] = True
            out["model_installed"] = any(n == self._model.model or n.startswith(self._model.model + ":") for n in installed)
            out["model_loaded"] = any(n == self._model.model or n.startswith(self._model.model + ":") for n in loaded)
        except Exception as exc:  # noqa: BLE001
            out.update(ok=False, ollama=False, model_installed=False, model_loaded=False, ollama_error=str(exc)[:120])
        if not out.get("model_installed"):
            out["ok"] = False
        out["reminders_pending"] = len(self.reminders.pending())
        out["brain"] = self.brain is not None
        out["forge"] = self.forge is not None
        out["assistant"] = self.talk is not None
        if self.devices is not None:
            out["devices"] = self.devices.status()
        from nova import problems

        out["problems"] = problems.recent()           # kinds and reasons, never words or numbers
        brain = getattr(getattr(self.talk, "assistant", None), "brain", None)
        out["brain_last"] = getattr(brain, "last", "") or ""
        out["brains"] = [{"name": n, "available": bool(b.available()), "trouble": getattr(b, "trouble", "") or ""}
                         for n, b in getattr(brain, "brains", [])]
        try:
            out["connectors"] = self.connectors.status() if self.connectors is not None else []
        except Exception:  # noqa: BLE001
            out["connectors"] = []
        try:
            out["waiting"] = len(self.talk.tray.items())     # prepared by loops, not done (ADR 0040)
        except Exception:  # noqa: BLE001
            out["waiting"] = 0
        pocket = getattr(self.talk, "pocket", None)
        if pocket is not None:
            try:
                out["iphone_opens_today"] = pocket.today_total()     # has the phone's automation reached us (ADR 0046)
            except Exception:  # noqa: BLE001
                pass
        out["phone"] = bool(self.phone is not None and self.phone.configured())
        if out["phone"] and self.phone.last_event():
            out["phone_last"] = self.phone.last_event()   # a word and a time, never a number
            out["phone_recent"] = self.phone.recent_events()
        spend = getattr(getattr(self.talk, "assistant", None), "spend", None)
        if spend is not None:
            from nova.brain.keys import get_api_key

            out["api"] = {**spend.status(), "key_set": get_api_key() is not None}
        out["voice_ready"] = bool(self.talk is not None and self.talk.voice_ready())
        out["alerts_ready"] = bool(self._notifier is not None and self._notifier.configured())
        state = self._read_state()
        out["memory_files"] = state.get("memory_files", 0)
        try:
            from nova.memory.store import default_store

            store = default_store()
            out["memory"] = {"facts": len(store.facts()), "by_meaning": store._index() is not None}
            for key, path in (("card_at", store.card_path), ("sessions_at", store.sessions_path)):
                out["memory"][key] = (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(path.stat().st_mtime))
                                      if path.is_file() else "")      # what it knows of his Claude work (ADR 0044, 0045)
        except Exception:  # noqa: BLE001
            out["memory"] = {"facts": 0, "by_meaning": False}
        out["memory_synced_at"] = state.get("memory_synced_at", "")
        out["memory_free_mb"] = _mem_available_mb()
        try:
            out["load_1m"] = round(os.getloadavg()[0], 2)
        except (AttributeError, OSError):
            pass
        return out

    # --- /v1/route ----------------------------------------------------------

    def route(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise HubError("body must be a JSON object")
        text = body.get("text")
        tools = body.get("tools")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise HubError(f"text must be 1..{MAX_TEXT} characters")
        if not isinstance(tools, list) or len(tools) > MAX_TOOLS or not all(isinstance(t, dict) for t in tools):
            raise HubError(f"tools must be a list of at most {MAX_TOOLS} objects")
        with self._model_lock:  # one model, one sentence at a time
            decision = self._model.route(text, tools)
        _log.info("route -> %s%s (%s ms)", decision.get("route"),
                  f" {decision.get('tool')}" if decision.get("route") == "tool" else "", decision.get("ms", "?"))
        return decision

    # --- /v1/reminders ------------------------------------------------------

    def add_reminder(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise HubError("body must be a JSON object")
        try:
            r = self.reminders.add(body.get("text"), body.get("due"), urgent=body.get("urgent") is True,
                                   call=body.get("call") is True)
        except ReminderError as exc:
            raise HubError(str(exc)) from None
        _log.info("reminder %s added (%s)", r["id"], "urgent" if r["urgent"] else "normal")
        return {"ok": True, "id": r["id"], "due": r["due"], "alerts_ready": bool(
            self._notifier is not None and self._notifier.configured())}

    def list_reminders(self, body: Any = None) -> dict[str, Any]:
        return {"reminders": [{"id": r["id"], "text": r["text"], "due": r["due"], "urgent": r["urgent"]}
                              for r in self.reminders.pending()]}

    def cancel_reminder(self, body: Any) -> dict[str, Any]:
        which = body.get("id") if isinstance(body, dict) else None
        if not isinstance(which, str) or not which:
            raise HubError('body must be {"id": "<id>"} or {"id": "all"}')
        return {"ok": True, "cancelled": self.reminders.cancel(which)}

    def move_reminder(self, body: Any) -> dict[str, Any]:
        rid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(rid, str) or not rid:
            raise HubError('body must be {"id": "<id>", "due": <unix time>}')
        try:
            r = self.reminders.move(rid, body.get("due"))
        except ReminderError as exc:
            raise HubError(str(exc)) from None
        return {"ok": r is not None}

    def ack_page(self, rid: str, token: str) -> str:
        """The page a reminder notification opens: shows the text (escaped)
        and marks it done, so an urgent one stops ringing."""
        r = self.reminders.ack(rid, token)
        if r is None:
            title, text = "Not found", "This reminder is already done or the link is wrong."
        else:
            title, text = "Got it", r["text"]
        return (
            "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>NOVA</title><body style='font:20px -apple-system,sans-serif;margin:32px;"
            "background:#111;color:#eee'>"
            f"<h2>{html.escape(title)}</h2><p>{html.escape(text)}</p></body>"
        )

    def tick(self) -> int:
        """Fire due reminders (the scheduler thread calls this). A reminder
        set as a call also phones Manav, once (ADR 0025)."""
        if self._notifier is None and self.phone is None:
            return 0

        def send(item: dict[str, Any], late: bool) -> bool:
            ok = bool(self._notifier is not None and self._notifier.send(item, late))
            if self.aloud is not None and item.get("sent", 0) == 0 and not late and item.get("id") not in self._spoken:
                if len(self._spoken) > 500:
                    self._spoken.clear()
                self._spoken.add(item.get("id"))       # once, even if the phone alert has to be retried
                try:
                    self.aloud(f"Reminder: {item.get('text', '')}")      # the phone has it either way
                except Exception:  # noqa: BLE001
                    pass
            if item.get("call") and item.get("sent", 0) == 0 and self.phone is not None and self.phone.configured():
                try:
                    self.phone.call_me(f"This is your reminder: {item.get('text', '')}")
                    ok = True
                except Exception as exc:  # noqa: BLE001 -- Bark still rang (if set up)
                    _log.error("reminder call failed (%s)", type(exc).__name__)
            return ok

        return self.reminders.tick(send)

    # --- /v1/brain (ADR 0021) ---------------------------------------------------

    def _brain(self, method: str, body: Any) -> dict[str, Any]:
        if self.brain is None:
            raise HubError("the brain isn't running on this hub")
        from nova.hub.brain_host import BrainError

        try:
            return getattr(self.brain, method)(body)
        except BrainError as exc:
            raise HubError(str(exc)) from None

    def brain_start(self, body: Any) -> dict[str, Any]:
        return self._brain("start", body)

    def brain_send(self, body: Any) -> dict[str, Any]:
        return self._brain("send", body)

    def brain_close(self, body: Any) -> dict[str, Any]:
        return self._brain("close", body)

    # --- /v1/forge: NOVA upgrading itself (ADR 0021) ---------------------------------

    def _need_forge(self) -> Any:
        if self.forge is None:
            raise HubError("upgrades aren't set up on this hub")
        return self.forge

    @staticmethod
    def _job(job: Any) -> dict[str, Any]:
        return {"id": job.id, "request": job.request, "status": job.status, "summary": job.summary[:600],
                "detail": job.detail[:300], "files": job.files[:30], "issues": job.issues[:5]}

    def forge_request(self, body: Any) -> dict[str, Any]:
        forge = self._need_forge()
        text = body.get("request") if isinstance(body, dict) else None
        try:
            job = forge.request(text)
        except ValueError as exc:
            raise HubError(str(exc)) from None
        return {"ok": True, "id": job.id}

    def forge_list(self, body: Any = None) -> dict[str, Any]:
        return {"jobs": [self._job(j) for j in self._need_forge().jobs()[:10]]}

    def forge_ready(self, body: Any = None) -> dict[str, Any]:
        """The upgrade waiting for Manav: id, exact commit, request, files."""
        return {"ready": self._need_forge().describe_ready()}

    def forge_apply(self, body: Any) -> dict[str, Any]:
        """Install exactly the upgrade Manav approved (id AND commit must match)."""
        if not isinstance(body, dict) or not isinstance(body.get("id"), str) or not isinstance(body.get("commit"), str):
            raise HubError('body must be {"id": "...", "commit": "..."}')
        return self._need_forge().apply(body["id"], body["commit"])

    def forge_discard(self, body: Any) -> dict[str, Any]:
        forge = self._need_forge()
        jid = body.get("id") if isinstance(body, dict) else None
        if jid in (None, "", "latest"):
            job = forge.latest(("ready", "failed", "blocked"))
            jid = job.id if job else ""
        return forge.discard(jid if isinstance(jid, str) else "")

    # --- /v1/memory -----------------------------------------------------------

    def mirror_dir(self) -> Path:
        return self._data_dir / "memory-mirror"

    def put_card(self, body: Any) -> dict[str, Any]:
        """The one note NOVA reads about Manav's work in Claude (ADR 0018, 0044): the laptop helper
        sends it whenever Claude rewrites it there. Plain text, at most the store's card size,
        written straight into NOVA's live memory (it is Claude's file; NOVA never writes it).
        Empty text removes it."""
        from nova.memory.store import MAX_CARD_CHARS, default_store

        return self._put_note(body, default_store().card_path, MAX_CARD_CHARS, "the note about his Claude work")

    def put_sessions(self, body: Any) -> dict[str, Any]:
        """His recent Claude sessions on the laptop, as NOVA Link lists them (ADR 0045): titles,
        the project folder's name and when, nothing from inside the sessions."""
        from nova.memory.store import MAX_SESSIONS_CHARS, default_store

        return self._put_note(body, default_store().sessions_path, MAX_SESSIONS_CHARS, "the list of his Claude sessions")

    def _put_note(self, body: Any, target: Path, limit: int, what: str) -> dict[str, Any]:
        if not isinstance(body, dict) or not isinstance(body.get("text"), str):
            raise HubError('body must be {"text": "..."}')
        text = "".join(ch for ch in body["text"] if ch in "\n\t" or ch >= " ").strip()
        if len(text) > limit:
            raise HubError(f"{what} is at most {limit} characters")
        target.parent.mkdir(parents=True, exist_ok=True)
        real_parent = os.path.realpath(target.parent)
        if target.is_symlink() or (target.exists() and os.path.realpath(target) != os.path.join(real_parent, target.name)):
            raise HubError("refused: the note's place in memory is not a plain file")
        if not text:
            target.unlink(missing_ok=True)
            _log.info("%s was removed", what)
            return {"ok": True, "chars": 0}
        tmp = target.with_name(target.name + ".tmp")
        tmp.unlink(missing_ok=True)      # never write through a planted link
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        os.replace(tmp, target)
        _log.info("%s was updated (%d characters)", what, len(text))
        return {"ok": True, "chars": len(text)}

    def put_memory(self, body: Any) -> dict[str, Any]:
        """Mirror the laptop's memory folder here (additive: files the laptop
        sends replace their copies; nothing else is deleted). Every
        destination is checked by realpath at write time (CLAUDE.md rule 3)."""
        if not isinstance(body, dict) or not isinstance(body.get("files"), dict):
            raise HubError('body must be {"files": {"relative/path.md": "text", ...}}')
        files: dict[str, Any] = body["files"]
        if len(files) > MAX_MEMORY_FILES:
            raise HubError(f"at most {MAX_MEMORY_FILES} files")
        total = 0
        for rel, text in files.items():
            if not isinstance(rel, str) or not _MEMORY_REL.match(rel) or ".." in rel or not rel.endswith(_MEMORY_SUFFIXES):
                raise HubError(f"refused memory path {rel!r}")
            if not isinstance(text, str):
                raise HubError(f"{rel}: content must be text")
            total += len(text.encode("utf-8"))
        if total > MAX_MEMORY_BYTES:
            raise HubError("memory upload too large")

        root = self.mirror_dir()
        root.mkdir(parents=True, exist_ok=True)
        real_root = os.path.realpath(root)
        removed = 0
        if body.get("complete") is True:
            # the laptop sent its whole memory: anything else here was
            # forgotten there (backups keep it for their 30 days, no longer)
            keep = {rel for rel in files}
            for path in sorted(root.rglob("*"), reverse=True):
                rel = path.relative_to(root).as_posix()
                if path.is_symlink() or (path.is_file() and rel not in keep):
                    path.unlink()
                    removed += 1
                elif path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
        written = 0
        for rel, text in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            real_parent = os.path.realpath(target.parent)
            if os.path.commonpath([real_root, real_parent]) != real_root or (
                target.exists() and os.path.realpath(target) != os.path.join(real_parent, target.name)
            ):
                raise HubError(f"refused memory path {rel!r} (leaves the mirror)")
            tmp = target.with_name(target.name + ".tmp")
            tmp.unlink(missing_ok=True)  # never write through a planted link
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, target)
            written += 1
        count = sum(1 for p in root.rglob("*") if p.is_file())
        self._write_state({"memory_files": count,
                           "memory_synced_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self._clock()))})
        _log.info("memory mirrored: %d written, %d removed, %d in the mirror", written, removed, count)
        return {"ok": True, "written": written, "removed": removed, "files": count}

    # --- small state file ---------------------------------------------------

    def _read_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_state(self, update: dict[str, Any]) -> None:
        state = self._read_state()
        state.update(update)
        self._data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_name("hub_state.json.tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, self._state_path)


def _mem_available_mb() -> int | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None
