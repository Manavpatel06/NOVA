"""NOVA itself, running on the hub (ADR 0023).

Same thinking as the laptop app, minus the laptop: one sentence goes to the
instant lane (an exact, simple command) or to the Claude conversation, and
every action goes through SkillSpec.invoke() -- the same ladder, audit and
spoken approval. Only skills that make sense on the hub are offered
(HUB_SKILLS); the laptop's (volume, apps, screenshots...) arrive with the
laptop helper in phase 2.

Who is talking is a Channel: the phone's talk page, the laptop's mic (through
NOVA Link), the hub's own mic, or a phone call. An approval question is asked
on the same channel the sentence came from, and the answer is the next thing
said there.

Every other skill (volume, apps, screenshots, power...) is offered too, and
runs on the laptop through NOVA Link (ADR 0024): the hub's ladder approves
it first, exactly as before, then the laptop helper runs the handler. If the
laptop isn't connected, NOVA says so -- it never pretends.
"""
from __future__ import annotations

import asyncio
import time
import dataclasses
import inspect
import re
from collections import deque
from typing import Any, Callable, Protocol

from nova.log import get_logger
from nova import problems
from nova.security.ladder import Ladder
from nova.security.tiers import ArmedBy, Origin
from nova.security.voice_confirm import VoiceConfirmChannel
from nova.skills.registry import not_approved

_log = get_logger("hub.assistant")

#: skills that run on the hub itself; anything else needs a device helper
HUB_SKILLS = frozenset({
    "time", "date", "weather", "capabilities",
    "remember", "recall", "forget",
    "remind_me", "set_timer", "list_reminders", "cancel_reminders", "move_reminder",
    "upgrade_nova", "upgrade_status", "discard_upgrade",
    "call_me",
    "build_project", "build_status",
})
MINE_S = 600.0       # his sentences from the last ten minutes count as his own words (ADR 0042)
MINE_KEPT = 5        # ... at most this many

NOT_HERE = "That needs your laptop, and it isn't connected right now (is it on, with NOVA Link running?)."
#: never run remotely: applying an upgrade is the hub's own job (ADR 0024)
NOT_REMOTE = frozenset({"apply_upgrade"})
LAPTOP = "laptop"
RUN_TIMEOUT_S = 60.0
RESOLVE_TIMEOUT_S = 10.0
NO_BRAIN = "I can't think right now: Claude isn't reachable from the hub. Simple commands still work."


#: what a failure was about, for `nova-hub doctor`: a kind picked from this list, never the reply itself
_WHY = (
    ("not found", re.compile(r"(?i)\bnot ?found\b|\b404\b|no such|couldn't find|nothing with")),
    ("needs signing in again (nova-hub connect signin)", re.compile(r"(?i)\b401\b|unauthori[sz]ed|invalid_grant|re-?auth|authenticat|credentials|sign.?in")),
    ("not allowed by the account", re.compile(r"(?i)\b403\b|forbidden|permission|insufficient|scope")),
    ("too many requests", re.compile(r"(?i)\b429\b|rate.?limit|quota")),
    ("wrong or missing details", re.compile(r"(?i)\b400\b|validation error|invalid|required|bad request|missing")),
    ("no answer in time", re.compile(r"(?i)time.?out|timed out|didn't answer|in time|stopped|isn't running")),
)


#: how the screen says what NOVA is doing
_DOING = {
    "search_gmail": "Looking through your email", "get_gmail": "Reading the email", "draft_gmail": "Writing the draft",
    "get_events": "Checking your calendar", "manage_event": "Changing your calendar", "query_freebusy": "Checking when you're free",
    "gmail_message_labels": "Sorting your email", "canvas_due": "Checking what's due", "use_laptop": "Working on your laptop",
    "remind_me": "Setting the reminder", "move_reminder": "Moving the reminder", "set_timer": "Setting the timer", "add_task": "Adding it to your list",
    "list_tasks": "Looking at your list", "what_now": "Looking at your day", "briefing": "Getting your briefing",
    "remember": "Making a note of that", "recall": "Thinking back", "weather": "Checking the weather", "tidy_folder": "Tidying the folder",
    "read_file": "Reading the file", "write_file": "Writing the file", "edit_file": "Changing the file", "list_folder": "Looking in the folder",
    "move_files": "Moving the files", "delete_file": "Moving it to the Recycle Bin", "undo_files": "Putting it back",
    "build_project": "Handing it to Claude Code", "whats_waiting": "Checking what's waiting", "open_website": "Opening the site",
    "open_app": "Opening the app", "open_file": "Opening the file", "google_search": "Searching the web", "youtube": "Finding it on YouTube",
}


_SLOW = frozenset({"use_laptop", "canvas_due", "weather", "briefing", "build_project", "read_file", "tidy_folder", "hub_status"})


def slow(name: str) -> bool:
    """Does this take long enough that silence would feel like nothing is happening?"""
    return name in _SLOW or name.startswith("google_") and name != "google_search"


def doing(name: str) -> str:
    return next((v for k, v in _DOING.items() if k == name or (name.startswith("google_") and k in name)),
                name.replace("google_", "").replace("_", " ").capitalize())


def correction(said: str) -> bool:
    """Did he answer the question with a change ("make it seven") instead of yes or no?"""
    w = re.findall(r"[a-z']+", (said or "").lower())
    return len(w) >= 3 and w[0] not in ("no", "nope", "nah", "don't", "dont", "stop", "cancel", "never", "leave", "forget", "not")


def why(text: str) -> str:
    """Why a skill couldn't, in a few fixed words (2026-12-21: "said it couldn't" explained nothing)."""
    return next((kind for kind, pat in _WHY if pat.search(text or "")), "said it couldn't")


class Channel(Protocol):
    async def ask(self, prompt: str) -> "str | None":
        """Say `prompt` and return the next thing said here (None: no answer)."""


class HubAssistant:
    def __init__(
        self,
        config: Any,
        *,
        audit: Any,
        egress: Any,
        brain: Any | None = None,
        skills_provider: Callable[[], dict[str, Any]] | None = None,
        journal: bool = True,
        devices: Any | None = None,
        local_skills: dict[str, Any] | None = None,
        connectors: Any | None = None,
    ) -> None:
        import nova.skills  # noqa: F401 -- registers the skills
        from nova.brain.router import Router
        from nova.skills.registry import all_skills

        self.config = config
        self.audit = audit
        self.egress = egress
        self._all = skills_provider or all_skills
        self._journal = journal
        self.devices = devices
        self._extra = dict(local_skills or {})   # hub-side replacements (apply_upgrade)
        self.connectors = connectors             # connected apps (ADR 0030)
        self._proxies: dict[str, Any] = {}
        self._channel: Channel | None = None
        self._strict = False
        self._lock = asyncio.Lock()
        self.ladder = Ladder(audit, confirm_channel=VoiceConfirmChannel(
            self._ask, fallback=None,
            names_provider=lambda: list(config.wake.names),
            strict_provider=lambda: self._strict,
            on_ask=lambda q: self._show("asking", q),
        ))
        self.face: Any = None            # the hub's screen, told what NOVA is doing (ADR 0050)
        self.doings: deque[tuple[float, str, bool]] = deque(maxlen=60)     # what NOVA did, for "what did you do?"
        self.on_turn: Callable[[str], Any] | None = None      # his sentence, after a turn (nova/hub/learn.py)
        self.router = Router(confidence_floor=config.brain.confidence_floor,
                             ambiguity_margin=config.brain.ambiguity_margin)
        self.spend = None
        self.brain = brain if brain is not None else self._make_brain()

    def _show(self, what: str, *a: Any) -> None:
        face = getattr(self, "face", None)
        if face is not None:
            try:
                getattr(face, what)(*a)
            except Exception:  # noqa: BLE001 -- the screen is a nicety
                pass

    # --- setup ------------------------------------------------------------

    def skills(self) -> dict[str, Any]:
        """Everything NOVA can do from here: hub skills run here, the rest
        run on the laptop (when a device link exists)."""
        out = {}
        for name, spec in self._all().items():
            if name in self._extra:
                out[name] = self._extra[name]
            elif name in HUB_SKILLS:
                out[name] = spec
            elif self.devices is not None and name not in NOT_REMOTE:
                out[name] = self._proxy(spec)
        for name, spec in self._extra.items():   # hub-only skills (hub_status, restart_nova)
            out.setdefault(name, spec)
        if self.connectors is not None:
            try:
                apps = self.connectors.skills()
            except Exception as exc:  # noqa: BLE001 -- a broken connector never costs NOVA its own skills
                _log.warning("connected apps unavailable (%s)", type(exc).__name__)
                apps = {}
            for name, spec in apps.items():
                out.setdefault(name, spec)
        return out

    def is_remote(self, name: str) -> bool:
        return name in self._proxies

    def _proxy(self, spec: Any) -> Any:
        proxy = self._proxies.get(spec.name)
        if proxy is not None and proxy.tier is spec.tier:
            return proxy
        from nova.skills.registry import Reply

        name = spec.name

        async def handler(ctx, **params):
            out = await self._on_device(LAPTOP, "run", name, params, RUN_TIMEOUT_S)
            return Reply(text=out.get("text") or ("Done." if out.get("success") else "That didn't work."),
                         success=bool(out.get("success")))

        handler.__signature__ = inspect.signature(spec.handler)
        resolve = None
        if spec.resolve_for_confirm is not None:
            async def resolve(ctx, params):
                out = await self._on_device(LAPTOP, "resolve", name, dict(params), RESOLVE_TIMEOUT_S)
                return out.get("resolved")

        proxy = dataclasses.replace(spec, handler=handler, resolve_for_confirm=resolve)
        self._proxies[name] = proxy
        return proxy

    async def _on_device(self, device: str, kind: str, skill: str, params: dict, timeout: float,
                         needs_skill: bool = True) -> dict:
        if self.devices is None or not self.devices.online(device):
            return {"text": NOT_HERE, "success": False}
        if needs_skill and skill not in self.devices.skills(device):
            return {"text": f"Your {device} doesn't have {skill.replace('_', ' ')} (update NOVA there).",
                    "success": False}
        fut = self.devices.submit(device, kind, skill, params)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self.devices.give_up(fut)
            return {"text": f"Your {device} didn't answer in time.", "success": False}

    def laptop_job(self, ctx: Any) -> Any | None:
        """The worker behind `use_laptop` (ADR 0047), or None without the API credit: every step is
        its own small request, so the Max plan's one long session is no use for it."""
        import json

        from nova.brain.keys import get_api_key
        from nova.hub.laptop_job import STEP_TIMEOUT_S, LaptopJob
        from nova.security.tiers import Tier
        from nova.skills.registry import SkillSpec

        if get_api_key() is None or (self.spend is not None and not self.spend.allowed()):
            return None

        async def step(params: dict) -> dict:
            out = await self._on_device(LAPTOP, "hands", "", params, STEP_TIMEOUT_S, needs_skill=False)
            try:
                got = json.loads(out.get("text") or "")
            except ValueError:
                got = None
            if isinstance(got, dict):
                return got
            return {"ok": False, "why": str(out.get("text") or "the laptop didn't answer")[:200]}

        async def run(skill: str, params: dict) -> dict:
            return await self._on_device(LAPTOP, "run", skill, params, RUN_TIMEOUT_S)

        async def nothing(ctx: Any) -> None:
            return None

        async def ask(what: str, about: str = "") -> "tuple[bool, str]":
            # through the ladder like any risky action: "Nova, confirm", and it is in the audit log
            spec = SkillSpec(name="laptop_step", tier=Tier.CONFIRM, examples=("x",), description="one step on the laptop",
                             trusts_input=False, handler=nothing, confirm_phrase="{what}")
            ok = (await ctx.ladder.authorize(spec, {"what": what, **({"about": about} if about else {})})).allowed
            said = getattr(getattr(ctx.ladder, "_confirm_channel", None), "said", "")
            return ok, said if not ok and correction(said) else ""

        return LaptopJob(show=lambda t: self._show("step", t), egress=self.egress, key=get_api_key, model=self.config.brain.hard_model or self.config.brain.model,
                         spend=lambda: self.spend, step=step, run=run, ask=ask,
                         redact_terms=tuple(self.config.security.redact_terms))

    def _offline(self, name: str) -> bool:
        return self.is_remote(name) and (self.devices is None or not self.devices.online(LAPTOP))

    def _make_brain(self):
        if self.config.brain.mode != "max":
            return None
        from nova import DATA_DIR
        from nova.brain.claude_arm import ClaudeCliNotFound, ClaudeSession, find_cli
        from nova.brain.max_brain import MaxBrain

        brain_dir = DATA_DIR / "brain"  # empty working dir: nothing for the CLI to read

        def session(system_prompt: str) -> ClaudeSession:
            brain_dir.mkdir(parents=True, exist_ok=True)
            return ClaudeSession(egress=self.egress, audit=self.audit, model=self.config.brain.model,
                                 system_prompt=system_prompt, web_search=self.config.brain.web_search,
                                 cwd=str(brain_dir))

        def cli_ok() -> bool:
            try:
                find_cli()
                return True
            except ClaudeCliNotFound:
                return False

        max_brain = MaxBrain(self.config, session_factory=session, skills_provider=self.skills,
                             cli_available=cli_ok, context_provider=self._context)
        if getattr(self.config.hub, "brain", "api_first") != "api_first":
            return max_brain
        # ADR 0026: Manav's monthly API credit first (faster, and it saves the
        # Max plan for coding), the Max plan when the credit or the key isn't there
        import dataclasses as dc

        from nova.brain.agent import Agent
        from nova.brain.spend import Spend

        self.spend = Spend(DATA_DIR / "api_spend.json", budget_usd=self.config.brain.api_budget_usd)
        api_cfg = dc.replace(self.config, brain=dc.replace(self.config.brain, mode="api"))
        api = Agent(api_cfg, self.egress, skills_provider=self.skills, context_provider=self._context,
                    spend=self.spend)
        return FirstAvailable([("api", api), ("max", max_brain)])

    def _context(self) -> str:
        from datetime import datetime

        now = datetime.now().strftime("%A %B %d %Y, %I:%M %p").replace(" 0", " ")
        laptop = ("laptop connected" if self.devices is not None and self.devices.online(LAPTOP)
                  else "laptop NOT connected: laptop skills will fail, say so instead of trying")
        apps = ""
        if self.connectors is not None:
            try:
                notes = self.connectors.notes()
            except Exception:  # noqa: BLE001
                notes = {}
            if notes:
                apps = "; connected apps -- " + "; ".join(f"{k}: {v}" for k, v in sorted(notes.items()))
            try:
                down = sorted(self.connectors.down())
            except Exception:  # noqa: BLE001
                down = []
            if down:
                apps += ("; NOT reachable right now: " + ", ".join({"google": "google (his email and calendar)"}.get(n, n) for n in down)
                         + " -- if he asks for something from there, say you can't see it at the moment and that you keep "
                           "trying by yourself; never answer as if it were empty")
        return (f"{now}; {self.config.weather.location_name}; talking from: "
                f"{getattr(self._channel, 'name', 'phone')}; {laptop}{apps}")

    async def warm_up(self) -> None:
        if self.brain is not None and hasattr(self.brain, "warm_up"):
            await self.brain.warm_up()

    # --- one sentence -----------------------------------------------------

    async def _ask(self, prompt: str) -> "str | None":
        if self._channel is None:
            return None
        return await self._channel.ask(prompt)

    async def _new_channel(self, channel: Channel) -> None:
        """A brain that keeps one long session (the Max plan) starts a fresh one when Manav moves
        from one way of talking to another. Found 2026-11-29: after two phone calls it still
        believed it was "on a call" and told the laptop its tools "aren't available on this
        connection" (the command check fell from 57 to 34 of 62)."""
        name = str(getattr(channel, "name", "") or "")
        last, self._last_channel = getattr(self, "_last_channel", name), name
        if name == last:
            return
        for _n, b in getattr(self.brain, "brains", [("", self.brain)]):
            if getattr(b, "_session", None) is not None and hasattr(b, "forget"):
                try:
                    await b.forget()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("couldn't start a fresh session for the backup brain (%s)", type(exc).__name__)

    async def turn(self, text: str, channel: Channel) -> str:
        """Everything after speech became text; returns what NOVA says."""
        text = (text or "").strip()
        if not text:
            return "I didn't catch that."
        async with self._lock:
            self._channel = channel
            self._actions: list[str] = []
            await self._new_channel(channel)
            try:
                reply = await self._turn(text)
            finally:
                self._channel = None
                self._strict = False
        if isinstance(getattr(channel, "dry_run", None), list):
            return reply   # a check, not a conversation: nothing goes in the journal
        if self._journal and self.config.brain.journal:
            try:
                from nova.memory.store import default_store

                await asyncio.to_thread(default_store().log_turn, text, reply, self._actions)
            except Exception as exc:  # noqa: BLE001 -- memory is best-effort
                _log.warning("Journal write failed (%s)", exc)
        return reply

    def _ctx(self, *, tainted: bool = False):
        from nova.skills.registry import SkillCtx

        armed = getattr(self._channel, "armed_by", ArmedBy.PTT)
        return SkillCtx(config=self.config, ladder=self.ladder, egress=self.egress, armed_by=armed,
                        origin=Origin.CLAUDE if tainted else Origin.ROUTER, said=getattr(self, "_said", ""))

    def _dry(self) -> "list | None":
        """A dry run (2026-11-27, accuracy checks): the channel collects what
        NOVA would do. READ skills still run (no side effects; their answers
        shape what NOVA does next); anything else is only written down."""
        calls = getattr(self._channel, "dry_run", None)
        return calls if isinstance(calls, list) else None

    async def _turn(self, text: str) -> str:
        dry = self._dry()
        # his own words for the own-words rule (ADR 0042): this sentence and his last few on the same
        # device. He often says what in one sentence and "remind me" in the next (2026-12-02: a reminder
        # and a task for a meeting he had described two sentences earlier were held for "Nova, confirm").
        # Only what he said: never NOVA's replies or outside text. A loop or a check has none.
        if dry is not None:
            self._said = ""
        else:
            now = time.monotonic()
            where = getattr(self._channel, "name", "")
            mine = [m for m in self.__dict__.get("_mine", []) if m[1] == where and now - m[0] <= MINE_S][-(MINE_KEPT - 1):]
            self._mine = mine + [(now, where, text)]
            self._said = " ".join(m[2] for m in self._mine)
        if dry is not None:
            brains = [b for _n, b in getattr(self.brain, "brains", [("", self.brain)]) if hasattr(b, "_history")]
            real = [(list(b._history), list(b._exchange_taint), b._last_turn_at) for b in brains]
            # a check that's a conversation ("open spotify" then "close it") keeps its own history
            key = getattr(self._channel, "dry_key", None)
            store = self.__dict__.setdefault("_dry_histories", {})
            mine = store.get(key) or [([], [], None) for _ in brains]
            for b, (hist, taint, last) in zip(brains, mine):
                b._history[:], b._exchange_taint[:], b._last_turn_at = list(hist), list(taint), last
            try:
                return await self._turn_inner(text)
            finally:   # and Manav's real conversation is left exactly as it was
                if key is not None:
                    store[key] = [(list(b._history), list(b._exchange_taint), b._last_turn_at) for b in brains]
                    while len(store) > 20:
                        store.pop(next(iter(store)))
                for b, (hist, taint, last) in zip(brains, real):
                    b._history[:], b._exchange_taint[:], b._last_turn_at = hist, taint, last
        return await self._turn_inner(text)

    async def _turn_inner(self, text: str) -> str:
        from nova.security.tiers import Tier

        dry = self._dry()
        instant = self._instant(text)
        if instant is not None:
            spec = self.skills().get(instant.spec.name)
            if spec is None or self._offline(spec.name):
                return NOT_HERE
            if dry is not None:
                dry.append({"skill": spec.name, "params": dict(instant.params), "lane": "instant"})
                if spec.tier is not Tier.READ:
                    note = getattr(self.brain, "note", None)
                    if note is not None:   # so a follow-up in the same check ("a little more") has something to follow
                        note(text, "Done.")
                    return f"(dry run) {spec.name}"
            try:
                reply = await spec.invoke(self._ctx(), **instant.params)
            except Exception as exc:  # noqa: BLE001 -- never retried: it may have half-run
                _log.error("instant %s raised (%s)", instant.spec.name, type(exc).__name__)
                problems.note("skill", f"{instant.spec.name}: {type(exc).__name__}")
                return f"Sorry, something went wrong with {instant.spec.name}."
            if reply.success:
                self._actions.append(instant.spec.name)
            note = getattr(self.brain, "note", None)
            if note is not None:
                note(text, reply.text)
            return reply.text
        if self.brain is None or not self.brain.available():
            return NO_BRAIN
        ran: list[str] = []
        refused: set[str] = set()      # what he was asked about in this turn and didn't approve
        allowed = self.skills()

        async def invoke_tool(name: str, params: dict[str, Any], tainted: bool) -> tuple[str, bool]:
            spec = allowed.get(name)
            if dry is not None:
                dry.append({"skill": name, "params": dict(params), "lane": "brain"})
                if spec is None:
                    return f"no tool called {name}", False
                if spec.tier is not Tier.READ:
                    return f"(dry run: {name} would run here; assume it worked)", True
            if spec is None or self._offline(name):
                problems.note("skill", f"{name}: " + ("not a skill NOVA has" if spec is None else "its device is offline"))
                return NOT_HERE, False
            if name in refused:        # one question per turn: asking again is nagging, not helping
                return ("You already asked him about this and he didn't approve it, so it was not done. "
                        "Don't try it again now; tell him it's ready when he wants it."), False
            ran.append(name)
            self._show("step", doing(name))
            on_tool = getattr(self._channel, "on_tool", None)
            if on_tool is not None:          # a word before a wait ("Checking your calendar."), nothing before a quick thing
                on_tool(doing(name) + "." if slow(name) else "")
            self._strict = tainted
            channel = getattr(self.ladder, "_confirm_channel", None)
            if hasattr(channel, "said"):
                channel.said = ""
            try:
                reply = await spec.invoke(self._ctx(tainted=tainted), **params)
            except TypeError as exc:  # wrong/missing params: tell the model, let it retry
                return f"bad parameters for {name}: {exc}", False
            except Exception as exc:  # noqa: BLE001
                _log.error("tool %s raised (%s)", name, type(exc).__name__)
                problems.note("skill", f"{name}: {type(exc).__name__}")
                return f"{name} failed", False
            finally:
                self._strict = False
            self._show("step_done", reply.success)
            if spec.tier is not Tier.READ:
                self.doings.append((time.time(), doing(name), reply.success))
            if reply.success:
                self._actions.append(name)
            elif not_approved(reply.text) and correction(getattr(channel, "said", "")):
                # "make it seven" is not a no: it is the next version
                return (f"NOT done. When you asked, he said: \"{getattr(channel, 'said', '')[:200]}\". If that changes what he "
                        "wants, call it again with the change (he will be asked again); otherwise leave it."), False
            elif not_approved(reply.text):
                refused.add(name)
                problems.note("not approved", f"{name}: asked, and it wasn't confirmed")
            else:
                problems.note("skill", f"{name}: {why(reply.text)}")
            return reply.text, reply.success

        try:
            on_text = getattr(self._channel, "on_text", None)   # the voice gets ready while Claude writes
            if on_text is not None and "on_text" in inspect.signature(self.brain.respond).parameters:
                result = await self.brain.respond(text, invoke_tool, on_text=on_text)
            else:
                result = await self.brain.respond(text, invoke_tool)
        except Exception as exc:  # noqa: BLE001 -- never let the brain take the turn down
            _log.error("brain crashed (%s)", type(exc).__name__)
            problems.note("brain", f"crashed: {type(exc).__name__}")
            result = None
        if result is None:
            return "Something went wrong partway through that." if ran else NO_BRAIN
        if dry is None and self.on_turn is not None and "remember" not in ran:
            try:
                self.on_turn(text)
            except Exception:  # noqa: BLE001
                pass
        return result.text

    def _instant(self, text: str):
        allowed = set(self.config.brain.instant_skills) & set(self.skills())
        words = text.lower().replace(",", " ").split()
        if not allowed or not words or len(words) > 8:
            return None
        if {"and", "then", "also", "but", "after", "before", "while", "unless", "if"} & set(words):
            return None
        try:
            match = self.router.route(text)
        except Exception:  # noqa: BLE001
            return None
        if match.spec is None or match.clarification is not None or match.confidence < 1.0:
            return None
        return match if match.spec.name in allowed else None


class FirstAvailable:
    """Several brains, best first (ADR 0026). A sentence goes to the first one
    available; if it can't be reached before anything happened (it returns
    None), the next one gets the same sentence. Instant commands are noted to
    all of them, so whichever answers next knows what just happened."""

    def __init__(self, brains: list[tuple[str, Any]]) -> None:
        self.brains = brains
        self.last = ""

    def available(self) -> bool:
        return any(b.available() for _, b in self.brains)

    def note(self, said: str, reply: str) -> None:
        for _, b in self.brains:
            note = getattr(b, "note", None)
            if note is not None:
                note(said, reply)

    async def warm_up(self) -> None:
        for name, b in self.brains:
            if b.available() and hasattr(b, "warm_up"):
                await b.warm_up()
                return  # warm only the one that will answer

    async def respond(self, text: str, invoke_tool: Any, on_text: Any = None) -> Any:
        import inspect as _inspect

        for name, b in self.brains:
            if not b.available():
                continue
            if on_text is not None and "on_text" in _inspect.signature(b.respond).parameters:
                result = await b.respond(text, invoke_tool, on_text=on_text)
            else:
                result = await b.respond(text, invoke_tool)
            if result is not None:
                if name != self.last:
                    _log.info("Brain: answering with %s", name)
                self.last = name
                return result
            _log.warning("Brain %s couldn't answer; trying the next", name)
            problems.note("brain", f"{name} couldn't answer; tried the next")
        return None


def hub_apply_upgrade(devices: Any, restart: Callable[[], None]) -> Any:
    """apply_upgrade as the hub's NOVA runs it (ADR 0024): the same skill --
    CONFIRM tier, same read-back of the request, files and version, checked
    again after "Nova, confirm" -- but installed here: the hub fast-forwards
    its own NOVA and pushes, tells the laptop helper to install that exact
    version, then restarts itself to load the new skill."""
    from nova.brain.hub_tier import HubUnavailable, hub_post
    from nova.skills.registry import Reply, get_skill
    from nova.skills.upgrades import _ready

    original = get_skill("apply_upgrade")

    async def handler(ctx, upgrade: str = "the ready one"):
        try:
            ready = await _ready(ctx)
            if ready is None:
                return Reply(text="There's no upgrade ready to install.", success=False)
            out = await hub_post(ctx.config, ctx.egress, "/v1/forge/apply",
                                 {"id": ready["id"], "commit": ready["commit"]}, timeout_s=150.0)
        except HubUnavailable as exc:
            return Reply(text=f"I couldn't install it: {exc}.", success=False)
        if not out.get("ok"):
            return Reply(text=f"I couldn't install it: {out.get('error', 'the forge said no')}.", success=False)
        laptop = ""
        if devices is not None and devices.online(LAPTOP) and out.get("pushed"):
            fut = devices.submit(LAPTOP, "update", "apply_upgrade", {"commit": ready["commit"]})
            try:
                res = await asyncio.wait_for(asyncio.wrap_future(fut), 120)
                laptop = " The laptop has it too." if res.get("success") else " The laptop couldn't take it yet."
            except asyncio.TimeoutError:
                devices.give_up(fut)
                laptop = " The laptop didn't answer; it'll need an update later."
        elif not out.get("pushed"):
            laptop = " (GitHub didn't get it; run 'nova-hub github' once.)"
        restart()
        return Reply(text=f"Installed.{laptop} I'm restarting to load it; give me about twenty seconds.")

    handler.__signature__ = inspect.signature(original.handler)
    return dataclasses.replace(original, handler=handler)
