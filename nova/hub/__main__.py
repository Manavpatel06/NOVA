"""`python -m nova.hub serve | selftest` -- see nova/hub/__init__.py."""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

from nova import DATA_DIR
from nova.config import load_config
from nova.hub.local_model import LocalModel
from nova.hub.notify import HOST as BARK_HOST, Bark
from nova.log import get_logger
from nova.security.audit import AuditLog
from nova.security.egress import Egress

_log = get_logger("hub")
TICK_S = 10

#: sentences for `selftest`: what the fast lane should take, and what it
#: should hand to Claude.
SELFTEST = [
    ("turn the volume up", "tool"),
    ("mute", "tool"),
    ("what time is it", "tool"),
    ("take a screenshot", "tool"),
    ("thanks nova", "chat"),
    ("hey, how are you", "chat"),
    ("write me a poem about Tempe", "escalate"),
    ("what's the capital of Australia and why", "escalate"),
    ("open youtube and then play lofi", "escalate"),
    ("turn it up a bit more", "escalate"),
]


def _audit(config) -> AuditLog:
    return AuditLog(DATA_DIR / "hub-audit.log", redact_terms=config.security.redact_terms)


def _egress(config, audit: AuditLog | None = None) -> Egress:
    # the hub reaches out to Bark (alerts) and, now that NOVA itself runs
    # here (ADR 0023), Open-Meteo for the weather skill -- nothing else
    # (the `claude` and `git` programs it runs make their own connections)
    from nova.hub.phone import API_HOST as TWILIO_HOST
    from nova.hub.phone import PLIVO_HOST
    from nova.skills.weather import FORECAST_URL, GEOCODE_URL

    # + Twilio's API, used only when phone calls are set up (ADR 0025)
    from nova.brain.agent import API_URL

    # + Anthropic's API when NOVA thinks with Manav's API credit (ADR 0026)
    hosts = [BARK_HOST, FORECAST_URL.split("/")[2], GEOCODE_URL.split("/")[2], TWILIO_HOST, PLIVO_HOST,
             API_URL.split("/")[2]]
    # + his school's Canvas, only while a calendar feed is saved (ADR 0038)
    from nova.hub import canvas_feed

    feed_url = canvas_feed.load(DATA_DIR / "canvas_feed.json")
    if feed_url:
        hosts.append(canvas_feed.feed_host(feed_url))
    # Claude's API is called every turn: keep that connection open (ADR 0033)
    return Egress(hosts, audit=audit or _audit(config), redact_terms=config.security.redact_terms,
                  loopback_ports=[config.hub.ollama_port], keep_alive_hosts=[API_URL.split("/")[2]])


def _canvas_feed_due(egress: Egress):
    """How many things are due on Canvas in the next N days, by the calendar feed (None: no feed)."""
    from nova.hub import canvas_feed

    feed = canvas_feed.Feed(DATA_DIR / "canvas_feed.json", lambda url: egress.fetch(url, timeout=15.0))
    return feed.due_count if feed.configured() else None


def _brain(config, egress: Egress, audit: AuditLog):
    """NOVA's Claude conversation, on the hub (ADR 0021)."""
    from nova.brain.claude_arm import ClaudeSession
    from nova.hub.brain_host import BrainHost

    brain_dir = DATA_DIR / "brain"  # empty working dir: nothing for the CLI to read
    brain_dir.mkdir(parents=True, exist_ok=True)

    def factory(system_prompt: str, web_search: bool, model: str) -> ClaudeSession:
        return ClaudeSession(egress=egress, audit=audit, model=model, system_prompt=system_prompt,
                             web_search=web_search, cwd=str(brain_dir))

    return BrainHost(factory)


def _forge(egress: Egress, notify):
    """NOVA upgrading itself (ADR 0021); None until the workshop is set up."""
    from nova import ROOT
    from nova.hub.forge import Forge

    home = Path.home() / "NOVA-forge"
    python = home / ".venv" / "bin" / "python"
    if not python.exists():
        _log.warning("Upgrades are off: the workshop isn't set up (run setup_hub.sh again)")
        return None
    forge = Forge(repo=ROOT, work_root=home / "work", state_dir=DATA_DIR / "forge", test_python=python,
                  notify=notify, egress=egress)
    forge.start_worker()
    return forge


def _restart_soon(delay_s: float = 15.0) -> None:
    """Exit after the reply has been spoken; systemd (Restart=always) starts
    the hub again with the new code."""
    import os

    def go() -> None:
        _log.info("Restarting to load an installed upgrade")
        os._exit(0)

    threading.Timer(delay_s, go).start()


def _stt_model(config) -> str:
    """The hub's speech-to-text model: config, or `nova-hub hearing fast|accurate`
    (a file in data/, so the tracked config file stays untouched on the hub)."""
    import re

    try:
        chosen = (DATA_DIR / "stt_model").read_text(encoding="utf-8").strip()
    except OSError:
        chosen = ""
    return chosen if re.fullmatch(r"(?:tiny|base|small|medium)\.en", chosen) else config.hub.stt_model


def _connectors():
    """Connected apps (ADR 0030): the MCP servers `nova-hub connect` set up."""
    from nova.hub.connectors import Connectors

    def builtin() -> set:
        import nova.skills  # noqa: F401 -- registers the skills
        from nova.skills.registry import all_skills

        return set(all_skills())

    c = Connectors(DATA_DIR / "connectors.json", DATA_DIR / "connectors", builtin=builtin)
    c.start()   # in the background: NOVA answers while they start
    c.keep_up()
    return c


def _talk(config, egress: Egress, audit: AuditLog, devices=None, face=None, connectors=None, notify=None):
    """NOVA itself, on the hub (ADR 0023/0024): the assistant behind the talk
    page, the laptop link and the hub's own mic."""
    if not config.hub.assistant:
        return None
    from nova.hub.assistant import HubAssistant, hub_apply_upgrade
    from nova.hub.talk import Talk
    from nova.hub.voice import HubVoice

    _adopt_memory()
    from nova.hub.vocabulary import Vocabulary

    vocab = Vocabulary(DATA_DIR / "vocabulary.txt", names=config.wake.names,
                       apps=list(config.security.allowed_apps), connectors=connectors)
    from nova.hub import saying as saying_mod

    saying = saying_mod.Saying(DATA_DIR / "saying.json")     # which voice, and how names are said (ADR 0042)
    chosen = saying.voice() or (config.tts.voice, saying_mod.lang_for(config.tts.voice))
    voice = HubVoice(stt_model=_stt_model(config), voice=chosen[0], lang=chosen[1], prompt=vocab.prompt,
                     say_as=saying.say_as)
    missing = voice.missing()
    if missing:
        _log.warning("Talk page is text-only until `nova-hub voice` installs: %s", ", ".join(missing))
    from nova.hub import hub_skills

    local = {"apply_upgrade": hub_apply_upgrade(devices, _restart_soon)}
    local.update(saying_mod.make_skills(saying, voice))
    holder: dict = {}
    from nova.hub import canvas_feed

    feed = canvas_feed.Feed(DATA_DIR / "canvas_feed.json", lambda url: egress.fetch(url, timeout=15.0))
    if feed.configured():      # Canvas by its calendar feed (ADR 0038): the school allows no access token
        local.update(canvas_feed.make_skill(feed))
    local.update(hub_skills.make(connectors=connectors, devices=devices, restart=_restart_soon,
                                 spend=lambda: getattr(holder.get("a"), "spend", None), vocabulary=vocab))
    # route step 3 (ADR 0039): one task list, and loops NOVA runs by itself (the morning briefing)
    import asyncio

    from nova import MEMORY_DIR
    from nova.hub import loops as loops_mod
    from nova.hub import quicklog
    from nova.hub import tasks as tasks_mod
    from nova.hub import tray as tray_mod

    tray = tray_mod.Tray(DATA_DIR / "tray.json")     # what loops prepared for him to decide on (ADR 0040)
    task_list = tasks_mod.Tasks(MEMORY_DIR / "tasks.txt")
    local.update(tasks_mod.make_skills(task_list, waiting=lambda: len(tray.items())))
    local.update(tray_mod.make_skills(tray))
    qlog = quicklog.QuickLog(MEMORY_DIR / "log.jsonl", money=config.hub.log_money)
    local.update(quicklog.make_skills(qlog))
    from nova.hub import focus as focus_mod

    def say_first(text: str) -> None:
        """Out loud on the laptop; on the iPhone when that can't happen. In its own thread: the
        laptop takes the line at its next check-in, which may be the very request we are in."""
        def run() -> None:
            t = holder.get("talk")
            try:
                if t is not None and t.announce("laptop", text):
                    return
                if notify is not None:
                    notify(text)
            except Exception as exc:  # noqa: BLE001
                _log.warning("couldn't say a line first (%s)", type(exc).__name__)

        threading.Thread(target=run, name="say-first", daemon=True).start()

    focus = focus_mod.Focus(DATA_DIR / "focus.json", say=say_first, log=lambda what, n: qlog.add(what, str(n)))
    prefs = focus_mod.FocusPrefs(DATA_DIR / "focus_prefs.json")    # his switch and his own lists (ADR 0046)
    local.update(focus_mod.make_skills(
        focus, watching=lambda: devices is not None and devices.online("laptop"),
        on_change=lambda: devices.kick("laptop") if devices is not None else None, prefs=prefs))

    if devices is not None:        # the laptop reports a few numbers with each check-in and is told when to look
        devices.on_poll = lambda name, body: focus.report(body.get("focus")) if name == "laptop" else None
        devices.extra = lambda name: focus_mod.for_laptop(focus, prefs) if name == "laptop" else {}
    from nova.hub import pocket as pocket_mod

    pocket = pocket_mod.Pocket(DATA_DIR / "pocket.json", focus=focus,       # the iPhone's side (ADR 0046)
                               done_today=lambda: task_list.counts()["done_today"],
                               open_tasks=lambda: task_list.counts()["open"])
    local.update(pocket_mod.make_skills(pocket))

    def aloud(text: str) -> None:
        """Also out loud on the laptop, if he asked for that; the phone alert is sent either way."""
        if not saying.aloud():
            return

        def run() -> None:
            t = holder.get("talk")
            try:
                if t is not None:
                    t.announce("laptop", text)
            except Exception as exc:  # noqa: BLE001
                _log.warning("couldn't say an alert out loud (%s)", type(exc).__name__)

        threading.Thread(target=run, name="say-aloud", daemon=True).start()

    def loop_done(text: str) -> None:
        if notify is not None:
            notify(text)
        aloud(text.split(" Say: Nova,")[0])        # out loud, "say Nova" is not needed: the conversation is open
    if face is not None:
        face.focus = focus.state

    from nova.hub import day as day_mod
    from nova.hub.reminders import ReminderStore

    def canvas_due() -> list:
        return [(i.due, i.title, i.all_day) for i in feed.due(2)]

    def warn(text: str) -> None:
        if notify is not None:
            notify(text)
        aloud(text)

    day = day_mod.Day(DATA_DIR / "day.json", calendar=day_mod.calendar_reader(connectors),      # ADR 0050
                      due=canvas_due if feed.configured() else None,
                      reminders=ReminderStore(DATA_DIR / "reminders.json").pending,
                      tasks=task_list.counts, waiting=lambda: len(tray.items()), warn=warn)
    local.update(day_mod.make_skills(day))
    if connectors is not None:
        connectors.on_ready = lambda name: day.again()
    local.update(hub_skills.doings_skill(lambda: list(getattr(holder.get("a"), "doings", []))))

    def run_loop(name: str, request: str) -> str:
        if "talk" not in holder:
            raise RuntimeError("NOVA isn't ready yet")
        channel = loops_mod.LoopChannel(name)
        text = asyncio.run_coroutine_threadsafe(holder["a"].turn(request, channel), holder["talk"]._loop).result(240)
        if holder["loops"].all().get(name, {}).get("stage"):
            tray.stage(name, channel.dry_run)        # what it tried to do is kept for him, not done
        return text

    loops = loops_mod.Loops(DATA_DIR / "loops.json", DATA_DIR / "loop_results.json", run=run_loop,
                            notify=loop_done)
    holder["loops"] = loops
    if config.hub.heads_up_hour >= 0:
        loops.ensure_briefing(config.hub.heads_up_hour)
        if connectors is not None and any(s.get("name") == "google" and s.get("state") != "off" for s in connectors.status()):
            loops.ensure_triage(config.hub.heads_up_hour)     # needs his mail: made the first start after Google is connected
        loops.ensure_ahead()
    loops.speak = aloud
    day.noticed = loops.noticed
    local.update(loops_mod.make_skills(loops))
    from nova.hub import laptop_job as laptop_mod

    local.update(laptop_mod.make_skills(laptop_mod.Switch(DATA_DIR / "hands.json"),       # hands on the laptop (ADR 0047)
                                        start=lambda ctx: holder["a"].laptop_job(ctx),
                                        online=lambda: devices is not None and devices.online("laptop")))
    assistant = HubAssistant(config, audit=audit, egress=egress, devices=devices, connectors=connectors,
                             local_skills=local)
    holder["a"] = assistant
    judge = None
    if config.hub.conversation_s > 0:
        from nova.hub.conversation import Judge

        judge = Judge(config, egress, spend=lambda: getattr(assistant, "spend", None))
    talk = Talk(assistant, voice, face, judge)
    holder["talk"] = talk
    assistant.face = face                 # the screen shows each step (ADR 0050)
    if face is not None:
        face.day = day.view
    talk.day = day

    from nova.hub import learn as learn_mod
    from nova.memory.store import default_store

    def ask_small(system: str, text: str, max_tokens: int = 160) -> str:
        """One small question to Claude, outside any conversation."""
        from nova.brain.agent import API_URL, API_VERSION
        from nova.brain.keys import get_api_key
        from nova.security.redact import redact

        spend = getattr(assistant, "spend", None)
        key = get_api_key()
        if key is None or (spend is not None and not spend.allowed()):
            raise LookupError("no API credit")
        reply = egress.post_json(API_URL, {"model": config.brain.model, "max_tokens": max_tokens, "system": system,
                                           "messages": [{"role": "user", "content": redact(
                                               text, redact_terms=tuple(config.security.redact_terms))}]},
                                 headers={"x-api-key": key, "anthropic-version": API_VERSION}, timeout=30.0)
        if spend is not None:
            spend.record(config.brain.model, reply.get("usage"))
        return " ".join(b.get("text", "") for b in reply.get("content") or [] if b.get("type") == "text")

    last_said = {"text": "", "at": 0.0}

    def notice(said: str) -> None:
        """After a turn: is there a correction, or something lasting about him, in what he said? In the background."""
        before = last_said["text"] if time.time() - last_said["at"] < 300 else ""
        last_said.update(text=said, at=time.time())
        teaching = learn_mod.correcting(said)
        if not teaching and not learn_mod.worth_asking(said):
            return

        def run() -> None:
            try:
                if teaching and learn_mod.lesson(said, before, ask=ask_small, store=default_store()):
                    _log.info("kept how he wants something done")
                elif learn_mod.learn(said, ask=ask_small, store=default_store()):
                    _log.info("kept something he said")          # never what
            except LookupError:
                pass                                             # no credit left: nothing to learn with
            except Exception as exc:  # noqa: BLE001
                _log.warning("couldn't look for something to remember (%s)", type(exc).__name__)

        threading.Thread(target=run, name="learn", daemon=True).start()

    assistant.on_turn = notice
    from datetime import datetime

    talk.daily = learn_mod.Daily(DATA_DIR / "learned.json", ask=lambda s, t: ask_small(s, t, 500), store=default_store,
                                 now=datetime.now)
    talk.loops = loops
    talk.tray = tray
    talk.devices = devices
    talk.focus = focus
    talk.pocket = pocket
    talk.aloud = aloud
    talk.warm_up()
    return talk


def _hub_ears(config, talk) -> None:
    """Phase 3: the hub's own mic and speaker ("Nova, ..." in the room)."""
    import base64

    # on in config, or switched on with `nova-hub ears on` (a flag file, so the
    # tracked config file stays untouched on the hub)
    if not (config.hub.hub_ears or (DATA_DIR / "hub_ears").exists()) or talk is None:
        return
    if not talk.voice_ready():
        _log.warning("The hub's own mic is on in config, but voice isn't set up (nova-hub voice)")
        return
    from nova.ears import Ears

    def send(pcm16: bytes, addressed: bool = False, interrupt: bool = False) -> dict:
        return talk.hear({"device": "hub", "audio": base64.b64encode(pcm16).decode("ascii"),
                          "addressed": addressed, "interrupt": interrupt, "live": True})

    ears = Ears(send, silence_ms=config.wake.vad_silence_ms, max_ms=config.wake.max_utterance_ms,
                barge_in=config.hub.barge_in,
                min_speech_ms=config.wake.min_speech_ms,
                more=lambda sid, part: talk.more({"id": sid, "part": part}),
                playing=lambda sid, part, secs, cut: talk.playing({"id": sid, "part": part, "secs": secs, "cut": cut}))
    threading.Thread(target=ears.run, args=(threading.Event(),), name="hub-ears", daemon=True).start()


def _adopt_memory() -> None:
    """The first time NOVA runs here, its memory starts as the copy the
    laptop mirrored (regular files only, one folder deep at most)."""
    import shutil

    from nova import MEMORY_DIR

    mirror = DATA_DIR / "memory-mirror"
    if MEMORY_DIR.exists() and any(MEMORY_DIR.iterdir()):
        return
    if not mirror.is_dir():
        return
    root = mirror.resolve()
    copied = 0
    for src in sorted(mirror.rglob("*")):
        rel = src.relative_to(mirror)
        if src.is_symlink() or not src.is_file() or len(rel.parts) > 2:
            continue
        if not src.resolve().is_relative_to(root):
            continue
        dst = MEMORY_DIR / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.parent.resolve().is_relative_to(MEMORY_DIR.resolve()) or dst.is_symlink():
            continue  # realpath on both sides (CLAUDE.md rule 3)
        shutil.copyfile(src, dst)
        copied += 1
    if copied:
        _log.info("NOVA's memory on the hub starts from the laptop's copy (%d files)", copied)


def _model(config, egress: Egress | None = None) -> LocalModel:
    return LocalModel(egress or _egress(config), model=config.hub.model, port=config.hub.ollama_port)


def _hub_name() -> str:
    try:
        return (DATA_DIR / "hub_name").read_text(encoding="utf-8").strip().rstrip(".")
    except OSError:
        return ""


def _bark(config, egress: Egress) -> Bark:
    hub_name = _hub_name
    return Bark(egress, key_path=DATA_DIR / "bark_key", hub_name=hub_name, show_text=config.hub.alert_text)


def _tools() -> list[dict]:
    import nova.skills  # noqa: F401 -- registers the skills
    from nova.brain.hub_tier import catalogue
    from nova.skills.registry import all_skills

    return catalogue(all_skills())


def serve(config) -> int:
    from nova import problems
    from nova.hub.listener import make_server
    from nova.hub.service import HubService

    problems.watch_log()   # warnings and errors, kept for `nova-hub doctor` and /v1/health
    audit = _audit(config)
    egress = _egress(config, audit)
    model = _model(config, egress)
    if config.hub.local_tier:
        for attempt in range(30):  # Ollama may still be starting after a reboot
            try:
                model.warm_up()
                _log.info("Local model %s loaded", model.model)
                break
            except Exception as exc:  # noqa: BLE001
                if attempt == 29:
                    _log.error("Local model not ready (%s); serving anyway, health will say so", exc)
                time.sleep(2)
    else:
        try:  # the local lane is off: give its memory to NOVA's voice instead
            model.unload()
        except Exception:  # noqa: BLE001 -- Ollama not running is fine too
            pass
    bark = _bark(config, egress)
    from nova.hub.devices import Devices

    from nova.hub.face import Face

    devices = Devices() if config.hub.assistant else None
    face = Face()
    face.devices = devices
    connectors = _connectors() if config.hub.assistant else None
    talk = _talk(config, egress, audit, devices, face, connectors, notify=bark.say)
    phone = None
    if talk is not None:
        from nova.hub.phone import Phone

        phone = Phone(talk, data_dir=DATA_DIR, hub_name=_hub_name, egress=egress)
    from nova.hub.builder import Builder

    # projects land in the shared drive (\\nova-hub\nova\Projects = H:\Projects)
    builder = Builder(projects=Path.home() / "Shared" / "Projects", state=DATA_DIR / "builds.json",
                      notify=bark.say, egress=egress)
    builder.recover()
    service = HubService(model=model, data_dir=DATA_DIR, notifier=bark, brain=_brain(config, egress, audit),
                         forge=_forge(egress, bark.say), talk=talk, devices=devices, phone=phone, builder=builder, face=face)
    service.connectors = connectors
    service.aloud = getattr(talk, "aloud", None)
    _hub_ears(config, talk)
    if service.talk is not None:
        from nova.brain.hub_tier import use_local_service

        use_local_service(service)  # NOVA's own skills call this service directly

    def scheduler() -> None:
        while True:
            try:
                service.tick()
            except Exception as exc:  # noqa: BLE001 -- the next tick tries again
                _log.error("reminder tick failed (%s)", type(exc).__name__)
            try:
                if getattr(service.talk, "focus", None) is not None:
                    service.talk.focus.tick()      # a focus session whose time is up (ADR 0043)
            except Exception as exc:  # noqa: BLE001
                _log.error("focus tick failed (%s)", type(exc).__name__)
            time.sleep(TICK_S)

    threading.Thread(target=scheduler, name="reminders", daemon=True).start()

    from nova.hub.watch import Watch

    def brain_trouble() -> str:
        brain = getattr(getattr(service.talk, "assistant", None), "brain", None)
        for name, b in getattr(brain, "brains", []):
            if getattr(b, "trouble", ""):
                return b.trouble
        return ""

    # the morning briefing loop (ADR 0039) replaces the Canvas count: one alert in the morning, not two
    briefing_on = bool(getattr(talk, "loops", None) is not None
                       and talk.loops.all().get("morning briefing", {}).get("on"))
    watch = Watch(bark.say, connectors=connectors, state_path=DATA_DIR / "watch.json",
                  heads_up_hour=-1 if briefing_on else config.hub.heads_up_hour, brain_trouble=brain_trouble,
                  canvas_feed_due=_canvas_feed_due(egress),
                  calendar_blind=getattr(getattr(talk, "day", None), "blind", None))

    def watcher() -> None:   # NOVA warns first: power, heat, disk, the morning heads-up
        while True:
            time.sleep(60)
            try:
                watch.tick()
            except Exception as exc:  # noqa: BLE001
                _log.error("watch tick failed (%s)", type(exc).__name__)

    def dayer() -> None:     # the day on the screen, and a word before things on the calendar (ADR 0050)
        day = getattr(talk, "day", None)
        time.sleep(20)       # the connectors are still starting
        while day is not None:
            try:
                day.tick()
            except Exception as exc:  # noqa: BLE001
                _log.error("day tick failed (%s)", type(exc).__name__)
            time.sleep(60)

    threading.Thread(target=dayer, name="day", daemon=True).start()

    def looper() -> None:    # its own thread: a loop's turn can take a minute and must not hold up the warnings
        loops = getattr(talk, "loops", None)
        while loops is not None:
            time.sleep(60)
            try:
                loops.tick()
            except Exception as exc:  # noqa: BLE001
                _log.error("loop tick failed (%s)", type(exc).__name__)
            try:
                talk.daily.tick()       # yesterday, read once after midnight (ADR 0052)
            except Exception as exc:  # noqa: BLE001
                _log.error("looking back over the day failed (%s)", type(exc).__name__)

    threading.Thread(target=looper, name="loops", daemon=True).start()

    threading.Thread(target=watcher, name="watch", daemon=True).start()
    server = make_server(service, config.hub.port)
    _log.info("nova-hub listening on 127.0.0.1:%d", config.hub.port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def selftest(config) -> int:
    model = _model(config)
    tools = _tools()
    print(f"Model {model.model}, {len(tools)} tools. First answer is slower (model + prompt load).")
    good = 0
    for text, want in SELFTEST:
        d = model.route(text, tools)
        got = d["route"]
        # a fast-lane miss that escalates is safe; acting when it shouldn't isn't
        ok = got == want or (got == "escalate")
        good += got == want
        mark = "ok " if got == want else ("~  " if ok else "BAD")
        extra = f" {d['tool']}{d['params']}" if got == "tool" else (f" {d['say']!r}" if got == "chat" else "")
        print(f"  {mark} {d.get('ms', 0):>6} ms  {text!r} -> {got}{extra}")
    print(f"{good}/{len(SELFTEST)} as expected (~ = handed to Claude, safe but slower; BAD = should not happen)")
    return 0


def ping(config) -> int:
    bark = _bark(config, _egress(config))
    if not bark.configured():
        print("No Bark key yet: install Bark on your iPhone, copy your key, then run  nova-hub bark <key>")
        return 1
    ok = bark.test()
    print("Sent -- check your iPhone." if ok else "Couldn't reach Bark; see nova-hub logs.")
    return 0 if ok else 1


def phone_setup(config) -> int:
    """`nova-hub phone`: settings arrive as JSON on stdin (never argv)."""
    import json

    from nova.hub.phone import PhoneError, write_settings

    try:
        values = json.loads(sys.stdin.read())
        write_settings(DATA_DIR / "phone.json", **{k: str(values.get(k, "")).strip() for k in (
            "account_sid", "auth_token", "nova_number", "owner_number", "pin", "provider")})
    except (PhoneError, ValueError, TypeError) as exc:
        print(f"Not saved: {exc}")
        return 1
    print("Saved.")
    return 0


def phone_address(config) -> int:
    """`nova-hub phone`, last step: make sure Twilio settings have an address
    key, then say where to copy the address from (it is not printed here in
    full: it is shown on the owner-only page /phone-setup)."""
    from nova.hub.phone import ensure_url_key

    path = DATA_DIR / "phone.json"
    if not path.exists():
        print("The phone isn't set up yet.")
        return 1
    print("new-key" if ensure_url_key(path) else "ok")
    return 0


def apikey_setup(config) -> int:
    """`nova-hub apikey`: the key arrives on stdin (never argv), is saved 0600,
    then proven with one tiny request."""
    from nova.brain.agent import check_key
    from nova.brain.keys import set_file_key

    try:
        set_file_key(sys.stdin.read())
    except ValueError as exc:
        print(f"Not saved: {exc}")
        return 1
    ok, message = check_key()
    print(message)
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m nova.hub")
    parser.add_argument("command", choices=["serve", "selftest", "ping", "phone-setup", "phone-address", "apikey-setup"])
    args = parser.parse_args(argv)
    config = load_config()
    return {"serve": serve, "selftest": selftest, "ping": ping, "phone-setup": phone_setup, "phone-address": phone_address,
            "apikey-setup": apikey_setup}[args.command](config)


if __name__ == "__main__":
    sys.exit(main())
