"""Talking to the hub's NOVA from the phone's talk page (ADR 0023).

One request = one thing Manav said (recorded audio or typed text). The reply
is what NOVA says next: the answer, or an approval question ("Should I ...?")
-- then the NEXT request is the answer to it, because the turn is still
running and waiting.

Turns run on this module's own asyncio loop (a thread), like BrainHost; the
HTTP threads hand work over and wait for the next thing NOVA says. Audio is
transcribed and synthesized in the HTTP thread (HubVoice serializes itself)
and never stored.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import itertools
import re
import secrets
import threading
import time
from typing import Any

from nova.hub.service import HubError
from nova.log import get_logger

_log = get_logger("hub.talk")

SESSION_RE = re.compile(r"[A-Za-z0-9_-]{8,40}")
MAX_TEXT = 1000
ANSWER_WAIT_S = 90.0     # how long an approval question waits for an answer
REPLY_WAIT_S = 170.0     # how long one request waits for NOVA's next words
MAX_SESSIONS = 8
SPEECH_KEEP_S = 180.0    # pieces of a long reply's speech are kept this long
SPEECH_WAIT_S = 30.0
LIVE_WAIT_S = 12.0       # one request for the next piece of a reply still being written; the device asks again
MAX_SPEECH_JOBS = 16
PIECE_MAX = 200          # no piece is longer than this
#: The most characters in the 1st, 2nd, 3rd... piece of a reply (2026-11-30, "the voice takes time").
#: Measured on the hub: the Kokoro voice needs about 0.3 s plus 0.03 s a character, a little under
#: half the time the words take to say. So the first piece is one short clause (first sound in
#: under a second instead of 2.5 s), and each later piece may be about twice the one before: it
#: is being made while the earlier one plays.
GROW = (30, 50, 90, 150, PIECE_MAX)
FIRST_MIN = 10           # a first piece shorter than this ("Sure,") waits for the next clause
TAIL_MAX = 12            # a clause this short joins the piece before it, whatever its size
SENTENCE_MIN = 20        # a piece may end at a sentence end once it is this long
#: A reply that opens with a long clause and no comma ("Your calendar is clear tomorrow on both your
#: personal and school accounts.") would still mean 2.5 s of silence. Its opening is cut once, at the
#: first small word a person could pause before; that head is voiced as if a comma followed.
SOFT_OVER = 50
_SOFT = re.compile(r"\s(?=(?:and|or|but|so|because|which|when|while|if|on|in|at|for|with|from|about|before|after|"
                   r"until|since)\s)", re.I)
_UNIT = re.compile(r"(?<=[.!?…,;:])\s+|\s+(?=[-\u2013\u2014](?:\s|$))")
_SENTENCE_END = re.compile(r"[.!?…][\"')\]]*$")
_ABBREVIATION = re.compile(r"(?i)(?:\b(?:mr|mrs|ms|dr|prof|st|vs|etc|no)|\b[a-z]\.[a-z])\.$")


def _units(text: str) -> list[tuple[str, bool]]:
    """Clauses, in order: (words, ends a sentence). Cut after , ; : . ! ? and before a dash."""
    raw = [u for u in _UNIT.split(text) if u]
    units: list[str] = []
    for u in raw:
        # "9 a.m. on Friday", "Dr. Rao": a full stop that doesn't end anything stays inside its clause
        if units and _ABBREVIATION.search(units[-1]) and (u[:1].islower() or u[:1].isdigit()
                                                           or not re.search(r"(?i)[a-z]\.[a-z]\.$", units[-1])):
            units[-1] = f"{units[-1]} {u}"
        else:
            units.append(u)
    out = [(u, bool(_SENTENCE_END.search(u)) and not _ABBREVIATION.search(u)) for u in units]
    if out and len(out[0][0]) > SOFT_OVER:
        first, ends = out[0]
        cut = next((m.start() for m in _SOFT.finditer(first) if 20 <= m.start() <= 56
                    and len(first) - m.start() > 20), None)
        if cut is not None:
            out[:1] = [(first[:cut], False), (first[cut + 1:], ends)]
    sized: list[tuple[str, bool]] = []
    for u, ends in out:
        while len(u) > PIECE_MAX:             # one very long clause: break at a space
            at = u.rfind(" ", 0, PIECE_MAX)
            at = at if at > 0 else PIECE_MAX
            sized.append((u[:at].strip(), False))
            u = u[at:].strip()
        sized.append((u, ends))
    return sized


def voiced(piece: str, last: bool) -> str:
    """The text handed to the voice for a piece: one cut mid-clause gets a comma, so it is said as
    something that carries on rather than something that ends."""
    return piece if last or not piece or piece[-1] in ".!?…,;:-\u2013\u2014\"')" else piece + ","


def split_speech(text: str) -> list[str]:
    """A reply as the pieces the voice makes one at a time: clauses, joined up to GROW's sizes.
    Every piece but the last is final as soon as it appears, so the voice can start on a reply
    Claude is still writing."""
    text = " ".join((text or "").split())
    if not text:
        return [""]
    pieces: list[str] = []
    buf: list[tuple[str, bool]] = []
    tailed = False                    # this piece already took one short clause over its size

    def size(us: list[tuple[str, bool]]) -> int:
        return sum(len(u) for u, _ in us) + max(0, len(us) - 1)

    def emit(us: list[tuple[str, bool]]) -> None:
        pieces.append(" ".join(u for u, _ in us))

    for unit, ends in _units(text):
        tail = False
        while buf:
            limit = GROW[min(len(pieces), len(GROW) - 1)]
            if size(buf) + 1 + len(unit) <= limit or not (pieces or size(buf) >= FIRST_MIN):
                break
            if len(unit) <= TAIL_MAX and not tailed:    # never leave "though." on its own (once a piece)
                tail = True
                break
            # a piece that holds a whole sentence ends there, not at a comma further on
            stop = max((i for i, (_, e) in enumerate(buf[:-1]) if e and size(buf[: i + 1]) >= SENTENCE_MIN), default=-1)
            if stop >= 0:
                emit(buf[: stop + 1])
                buf = buf[stop + 1:]
            else:
                emit(buf)
                buf = []
            tailed = False
        tailed = tailed or tail
        buf.append((unit, ends))
    if buf:
        emit(buf)
    return pieces


#: said while NOVA is working, these end the work
WORK_STOP = frozenset({"stop", "stop it", "stop that", "stop stop", "cancel", "cancel that", "stop working", "stop please", "please stop"})
WORK_STOP_NAMED = frozenset({"never mind", "nevermind", "leave it", "forget it", "enough", "that's enough", "thats enough", "wait", "hold on"})
FOLLOW_UP_S = 8.0        # after a bare "Nova": the next sentence needs no name
MIN_CONFIDENCE = -0.8    # always-open mics: less sure than this is noise heard as words (ADR 0035)
ECHO_S = 30.0            # NOVA's own recent replies, to recognise hearing itself (ADR 0035)
HEARD_KEEP = 30          # the last things acted on, for "why did NOVA do that?" (RAM only)


_SERIALS = itertools.count(1)


class _Session:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.events: asyncio.Queue = asyncio.Queue()
        self.answer: asyncio.Future | None = None
        self.task: asyncio.Task | None = None
        self.used = time.monotonic()
        self.follow_until = 0.0
        # conversation mode (ADR 0029): open until, when NOVA last spoke, the last few lines
        self.convo_until = 0.0
        self.replied_at = 0.0
        self.recent: list[tuple[str, str]] = []
        self.prespeak: _Prespeak | None = None
        self.live: _Live | None = None
        self.follow: asyncio.Task | None = None      # waits for the end of the reply being spoken
        self.speech: str | None = None      # the reply still being spoken, so a new turn can drop the rest of it
        self.dry_calls: list | None = None
        #: never reused (id() is, once a session is gone: a later check then
        #: inherited an earlier check's conversation, 2026-11-29)
        self.serial = next(_SERIALS)


class _Prespeak:
    """The voice for a reply's first pieces, made while Claude is still
    writing the rest (2026-11-26). The API brain reports the words so far;
    every piece that can't change any more is synthesized at once, so when
    the reply is finished its first piece is often already spoken-ready.
    A piece that doesn't end up in the reply is simply not used."""

    AHEAD = 3   # pieces made ahead; more would compete with the rest of the turn for the CPU

    def __init__(self, voice: Any) -> None:
        self._voice = voice
        self._cond = threading.Condition()
        self._wanted: list[str] = []
        self._audio: dict[str, bytes] = {}
        self._doing: str | None = None
        self._running = False
        self._closed = False

    def feed(self, so_far: str) -> None:
        stable = split_speech(so_far)[:-1][: self.AHEAD]   # the last piece may still grow
        with self._cond:
            if self._closed:
                return
            for piece in stable:
                if piece and piece not in self._wanted:
                    self._wanted.append(piece)
            if not self._running and any(p not in self._audio for p in self._wanted):
                self._running = True
                threading.Thread(target=self._run, name="prespeak", daemon=True).start()

    def _run(self) -> None:
        while True:
            with self._cond:
                todo = next((p for p in self._wanted if p not in self._audio), None)
                if todo is None or self._closed:
                    self._running = False
                    self._cond.notify_all()
                    return
                self._doing = todo
            try:
                audio = self._voice.speak(voiced(todo, last=False))   # made ahead: never a reply's last piece
            except Exception as exc:  # noqa: BLE001 -- the normal path will try again
                _log.warning("speech failed (%s)", type(exc).__name__)
                audio = b""
            with self._cond:
                self._audio[todo] = audio
                self._doing = None
                self._cond.notify_all()

    def take(self, piece: str, wait_s: float = 30.0) -> bytes | None:
        """This piece's audio if it was made (or is being made) ahead; else None."""
        with self._cond:
            if piece not in self._wanted:
                return None
            self._cond.wait_for(lambda: piece in self._audio or (self._doing != piece and not self._running),
                                timeout=wait_s)
            return self._audio.get(piece) or None

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()


PAUSE_END, PAUSE_CLAUSE, PAUSE_NONE = 0.20, 0.09, 0.02     # seconds of quiet after a piece, by how it ends


def shape(wav: bytes, text: str) -> bytes:
    """A piece's sound with the pause its punctuation asks for. Kokoro leaves 30-55 ms before and 70-80 ms
    after every piece, which is a stumble in the middle of a clause and too little after a full stop."""
    import io
    import wave

    import numpy as np

    from nova.hub.voice import to_wav

    try:
        with wave.open(io.BytesIO(wav)) as w:
            rate, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    except Exception:  # noqa: BLE001 -- not a WAV this understands: leave it alone
        return wav
    loud = np.nonzero(np.abs(pcm.astype(np.int32)) > 330)[0]
    if not len(loud):
        return wav
    end = text.rstrip("\"')")[-1:]
    pause = PAUSE_END if end and end in ".!?…" else PAUSE_CLAUSE if end and end in ",;:-\u2013\u2014" else PAUSE_NONE
    body = pcm[max(0, int(loud[0]) - int(0.012 * rate)): int(loud[-1]) + int(0.03 * rate)]
    return to_wav(np.concatenate([body, np.zeros(int(pause * rate), dtype=pcm.dtype)]).astype("<i2").tobytes(), rate)


class _Live:
    """A reply that is spoken while Claude is still writing it (ADR 0051). The first sound used to wait for
    the whole reply: 4 to 6 s on the hub, 2026-12-22. Pieces that can't change any more are voiced as they
    appear; the device keeps asking for the next one until it is told that was the last."""

    def __init__(self, voice: Any) -> None:
        self._voice = voice
        self.cond = threading.Condition()
        self.texts: list[str] = []
        self.parts: list[bytes | None] = []
        self.closed = self.cancelled = False
        self.at = time.monotonic()
        self._step, self._base = "", 0            # the words of Claude's current step, and where they start in texts
        self._running = False

    # job["..."] is how the older kind of speech is kept; the shared code reads both the same way
    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def __setitem__(self, key: str, value: Any) -> None:
        setattr(self, key, value)

    def _add(self, pieces: list[str]) -> None:     # with cond held
        for p in pieces:
            if p:
                self.texts.append(p)
                self.parts.append(None)
        self.at = time.monotonic()
        if not self._running and any(p is None for p in self.parts):
            self._running = True
            threading.Thread(target=self._run, name="live-voice", daemon=True).start()
        self.cond.notify_all()

    def feed(self, so_far: str) -> None:
        """Claude's words so far, in this step."""
        text = " ".join((so_far or "").split())
        with self.cond:
            if self.closed or self.cancelled or not text:
                return
            if len(text) < len(self._step):         # a new step began
                self._base = len(self.texts)
            self._step = text
            self._add(split_speech(text)[:-1][len(self.texts) - self._base:])

    def pause(self, saying: str = "") -> None:
        """Claude stopped to use a tool that takes a moment: say what it had written, or `saying` if
        nothing has been said yet. An empty `saying` means the tool is quick: say nothing extra."""
        with self.cond:
            if self.closed or self.cancelled:
                return
            if saying:
                rest = split_speech(self._step)[len(self.texts) - self._base:] if self._step else []
                self._add(rest or ([saying] if not self.texts else []))
            self._step, self._base = "", len(self.texts)

    def finish(self, final: str) -> None:
        final = " ".join((final or "").split())
        with self.cond:
            if self.closed:
                return
            mine = self.texts[self._base:]
            pieces = split_speech(final) if final else []
            if pieces[: len(mine)] == mine:
                rest = pieces[len(mine):]
            elif mine and final.startswith(" ".join(mine)):
                rest = split_speech(final[len(" ".join(mine)):].strip())
            else:
                rest = pieces
            self._add(rest)
            self.closed = True
            self.cond.notify_all()

    def _run(self) -> None:
        while True:
            with self.cond:
                i = next((n for n, p in enumerate(self.parts) if p is None), None)
                if i is None or self.cancelled:
                    self._running = False
                    self.cond.notify_all()
                    return
                text = self.texts[i]
            try:
                later = getattr(self._voice, "speak_later", self._voice.speak)
                audio = shape((self._voice.speak if i == 0 else later)(voiced(text, last=False)), text)
            except Exception as exc:  # noqa: BLE001 -- that piece is silent, the rest still comes
                _log.warning("speech failed (%s)", type(exc).__name__)
                audio = b""
            with self.cond:
                self.parts[i] = audio
                self.cond.notify_all()

    def first(self, wait_s: float) -> bytes | None:
        """The first piece's sound; None when the reply turned out to have no words."""
        with self.cond:
            self.cond.wait_for(lambda: (self.parts and self.parts[0] is not None) or (self.closed and not self.parts)
                               or self.cancelled, timeout=wait_s)
            return self.parts[0] if self.parts else None

    def get(self, part: int, wait_s: float) -> dict[str, Any]:
        with self.cond:
            self.cond.wait_for(lambda: self.cancelled or (part < len(self.parts) and self.parts[part] is not None)
                               or (self.closed and part >= len(self.parts)), timeout=wait_s)
            self.at = time.monotonic()
            if self.cancelled or (self.closed and part >= len(self.parts)):
                return {"audio": "", "last": True}
            if part >= len(self.parts) or self.parts[part] is None:
                return {"audio": "", "last": False, "wait": True}         # still working: ask again
            return {"audio": base64.b64encode(self.parts[part]).decode("ascii"),
                    "last": self.closed and part == len(self.parts) - 1}


class _PageChannel:
    def __init__(self, session: _Session, *, name: str = "the phone", armed_by: Any = None) -> None:
        from nova.security.tiers import ArmedBy

        self._s = session
        self.name = name
        # a tap on the page is a deliberate press; a mic that's always open is
        # prefix voice (ArmedBy.VOICE: CONFIRM still needs "Nova, confirm")
        self.armed_by = armed_by or ArmedBy.PTT

    async def ask(self, prompt: str) -> "str | None":
        loop = asyncio.get_running_loop()
        self._s.answer = loop.create_future()
        await self._s.events.put(("ask", prompt))
        try:
            return await asyncio.wait_for(asyncio.shield(self._s.answer), ANSWER_WAIT_S)
        except asyncio.TimeoutError:
            return None
        finally:
            self._s.answer = None


class Talk:
    def __init__(self, assistant: Any, voice: Any | None = None, face: Any | None = None,
                 judge: Any | None = None) -> None:
        self.assistant = assistant
        self.voice = voice
        self.face = face   # nova.hub.face.Face: the hub screen's live NOVA
        self.judge = judge  # nova.hub.conversation.Judge: unclear sentences in a conversation
        self._sessions: dict[str, _Session] = {}
        self._speech: dict[str, dict[str, Any]] = {}
        self._guard = threading.Lock()
        from collections import deque

        self._said: "deque[tuple[float, str]]" = deque(maxlen=6)   # (when, NOVA's reply) on any channel
        self.heard_log: "deque[dict[str, Any]]" = deque(maxlen=HEARD_KEEP)
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="talk", daemon=True).start()

    def voice_ready(self) -> bool:
        return self.voice is not None and self.voice.ready()

    def warm_up(self) -> None:
        """Load the voice and start the Claude session in the background."""
        def run() -> None:
            if self.voice_ready():
                try:
                    self.voice.warm_up()
                except Exception as exc:  # noqa: BLE001
                    _log.warning("voice warm-up failed (%s)", type(exc).__name__)
            try:
                asyncio.run_coroutine_threadsafe(self.assistant.warm_up(), self._loop).result(120)
            except Exception as exc:  # noqa: BLE001
                _log.warning("brain warm-up failed (%s)", type(exc).__name__)

        threading.Thread(target=run, name="talk-warmup", daemon=True).start()

    # --- one request ------------------------------------------------------

    def handle(self, body: Any) -> dict[str, Any]:
        t0 = time.monotonic()
        out = self._handle(body, t0)
        return self._timed(out, t0, show=isinstance(body, dict) and body.get("timing") is True)

    def _timed(self, out: dict[str, Any], t0: float, *, show: bool = False) -> dict[str, Any]:
        """Where the time went (2026-11-26, "voice input is delayed"): ms for
        speech-to-text, thinking and the first piece of voice, in the hub's
        log -- and in the reply when the caller asks ("timing": true). Never
        the words. Nothing for ignored speech."""
        if not isinstance(out, dict) or out.get("ignored"):
            return out
        ms = out.pop("ms", {})
        ms["total"] = int((time.monotonic() - t0) * 1000)
        ms["think"] = max(0, ms["total"] - ms.get("stt", 0) - ms.get("voice", 0))
        _log.info("turn: hear %d ms, think %d ms, voice %d ms (total %d ms)",
                  ms.get("stt", 0), ms["think"], ms.get("voice", 0), ms["total"])
        if show:
            out["ms"] = ms
        return out

    def _handle(self, body: Any, t0: float) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise HubError("body must be a JSON object")
        sid = body.get("session")
        if not isinstance(sid, str) or not SESSION_RE.fullmatch(sid):
            raise HubError("session must be 8-40 letters, digits, - or _")
        self._face("listening", "the phone")
        heard = self._heard(body)
        stt_ms = int((time.monotonic() - t0) * 1000) if "audio" in body and "text" not in body else 0
        session = self._session(sid)
        if session.answer is not None and not session.answer.done():
            # this is the answer to the question NOVA just asked
            self._loop.call_soon_threadsafe(_set, session.answer, heard)
            self._face("resume")
        elif session.task is not None and not session.task.done():
            return self._with_stt(stt_ms, self._out(heard, "Still working on the last one.", awaiting=False, want_audio=body.get("speak")))
        elif not heard:
            return self._with_stt(stt_ms, self._out("", "I didn't catch that.", awaiting=False, want_audio=body.get("speak")))
        else:
            from nova.brain.address import strip_address

            # "Nova, what time is it" typed or said on the page: the instant lane wants the command itself
            command = strip_address(heard, self._names()) or heard
            self._face("thinking", "the phone", command)
            dry = body.get("dry_run") is True
            fut = asyncio.run_coroutine_threadsafe(
                self._start(session, command, speak=body.get("speak") is not False and not dry, dry_run=dry),
                self._loop)
            fut.result(5)
        kind, words = asyncio.run_coroutine_threadsafe(self._next(session), self._loop).result(REPLY_WAIT_S + 5)
        if isinstance(getattr(session, "dry_calls", None), list) and body.get("dry_run") is True:
            # an accuracy check (owner only, like everything here): what NOVA would have done
            return {"heard": heard, "say": words, "awaiting": kind == "ask", "dry_run": session.dry_calls}
        return self._with_stt(stt_ms, self._out(heard, words, awaiting=kind == "ask", want_audio=body.get("speak"),
                                                pre=session.prespeak))

    @staticmethod
    def _with_stt(stt_ms: int, out: dict[str, Any]) -> dict[str, Any]:
        if stt_ms and isinstance(out, dict) and not out.get("ignored"):
            out.setdefault("ms", {})["stt"] = stt_ms
        return out

    def hear(self, body: Any) -> dict[str, Any]:
        """One sentence from a device's always-open mic (the laptop through
        NOVA Link, or the hub's own). Acted on only when it starts with
        NOVA's name, answers NOVA's question, follows a bare "Nova", or comes
        in an open conversation and is judged to be for NOVA (ADR 0029).
        Anything else is dropped: {"ignored": true}, its words never logged
        or returned."""
        from nova.hub.devices import DEVICE_RE

        if not isinstance(body, dict):
            raise HubError("body must be a JSON object")
        device = body.get("device")
        if not isinstance(device, str) or not DEVICE_RE.fullmatch(device):
            raise HubError("device must be a short lowercase name like 'laptop'")
        if not isinstance(body.get("audio"), str):
            raise HubError("send audio")
        t0 = time.monotonic()
        heard, confidence = self._heard_scored(body["audio"])
        stt_ms = int((time.monotonic() - t0) * 1000)
        cfg = getattr(self.assistant, "config", None)
        floor = float(getattr(getattr(cfg, "hub", None), "min_confidence", MIN_CONFIDENCE))
        addressed = body.get("addressed") is True   # said with the laptop's talk key held (ADR 0036)
        interrupt = body.get("interrupt") is True   # said over NOVA's own voice, which stopped for it (ADR 0041)
        if heard and confidence < floor and not addressed:
            return {"ignored": True}      # sound that only looked like words to Whisper
        return self._timed(self._with_stt(stt_ms, self.hear_text(device, heard, want_audio=body.get("speak"),
                                                                 confidence=confidence, addressed=addressed,
                                                                 interrupt=interrupt,
                                                                 live=body.get("live") is True)), t0)

    def _heard_scored(self, audio: str) -> tuple[str, float]:
        scored = getattr(self.voice, "transcribe_scored", None)
        if scored is None or not self.voice_ready():
            return self._heard({"audio": audio}), 0.0
        try:
            pcm = base64.b64decode(audio, validate=True)
        except (binascii.Error, ValueError):
            raise HubError("audio must be base64") from None
        try:
            return scored(pcm)
        except ValueError as exc:
            raise HubError(str(exc)) from None

    def _is_echo(self, heard: str) -> bool:
        """NOVA hearing its own voice -- from this device's speaker after it
        stopped listening to itself, or another device's (ADR 0035)."""
        import difflib

        from nova.hub.conversation import words as _words

        h = " ".join(_words(heard))
        if len(h) < 6:
            return False
        now = time.monotonic()
        for when, said in list(self._said):
            if now - when > ECHO_S:
                continue
            s = " ".join(_words(said))
            if h in s or difflib.SequenceMatcher(None, h, s).ratio() >= 0.6:
                return True
            # a tail or a stretch of the reply: most of its words, in the reply
            hw = h.split()
            if len(hw) >= 3 and sum(w in set(s.split()) for w in hw) / len(hw) >= 0.8:
                return True
        return False

    def _log_heard(self, device: str, text: str, why: str, confidence: float) -> None:
        self.heard_log.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "device": device, "heard": text[:300],
                               "why": why, "confidence": round(float(confidence), 2)})

    def hear_text(self, device: str, heard: str, *, want_audio: Any = True,
                  confidence: float = 0.0, addressed: bool = False, interrupt: bool = False,
                  live: bool = False) -> dict[str, Any]:
        """interrupt: he said this while NOVA was speaking and the device stopped NOVA's voice for
        it. {"ignored": true} tells the device it wasn't for NOVA (it carries on speaking);
        {"stopped": true} that he only wanted quiet; anything else is NOVA's answer to it."""
        from nova.brain.address import strip_address
        from nova.hub.conversation import is_closer, is_stop
        from nova.security.tiers import ArmedBy

        session = self._session(f"device-{device}")
        heard = (heard or "").strip()
        live = live and want_audio is not False and self.voice_ready()
        if session.answer is not None and not session.answer.done():
            if not heard:
                return {"ignored": True}
            if live:                                  # what NOVA says after his answer is a new stretch of speech
                self._cancel_speech(session)
                session.live = _Live(self.voice)
            self._loop.call_soon_threadsafe(_set, session.answer, heard)
            self._face("resume")
        else:
            if session.task is not None and not session.task.done():
                if self._told_to_stop(heard, addressed):
                    self._log_heard(device, heard, "stopped NOVA's work", confidence)
                    return self._stop_work(session, heard)
                # talking over NOVA while it is still putting the sentence together: he has moved on, if it is
                # plainly for NOVA (its name, or the key). Anything else said meanwhile is chatter.
                if not (interrupt and heard and (addressed or strip_address(heard, self._names()))):
                    return {"ignored": True}  # mid-turn chatter is not a new command
                asyncio.run_coroutine_threadsafe(self._drop_turn(session), self._loop).result(5)
            if not heard:
                return {"ignored": True}
            names = self._names()
            if self._is_echo(heard):
                return {"ignored": True}   # NOVA's own voice coming back through a mic ("NOVA here...")
            command = strip_address(heard, names)
            why = "said 'Nova'"
            now = time.monotonic()
            if interrupt and is_stop(heard if command is None else command, names):
                # "stop", "okay, got it": he wants quiet, not an answer. The conversation stays open.
                self._log_heard(device, heard, "stopped NOVA mid-reply", confidence)
                self._cancel_speech(session)
                self._face("listening", f"your {device}")
                if self._open_s() > 0:
                    session.replied_at = now
                    session.convo_until = now + self._open_s()
                return {"heard": heard, "say": "", "stopped": True, "awaiting": False}
            if command is None and addressed:
                command, why = heard, "talk key held"
            elif command is None and now < session.follow_until:
                command, why = heard, "right after a bare 'Nova'"
            elif command is None and (now < session.convo_until or (interrupt and self._open_s() > 0)):
                # talking over NOVA is part of the conversation even if its minute has run out
                if is_closer(heard, names):
                    return self._close(session, heard, want_audio)
                if self._for_nova(session, heard, now):
                    command, why = heard, ("cut in on NOVA: judged to be for NOVA" if interrupt
                                           else "conversation: judged to be for NOVA")
            session.follow_until = 0.0
            if command is None:
                return {"ignored": True}
            self._log_heard(device, heard, why, confidence)
            if command == "":
                session.follow_until = time.monotonic() + FOLLOW_UP_S
                return self._out("", "Yes?", awaiting=True, want_audio=want_audio)
            if session.convo_until and is_closer(command, names):
                return self._close(session, heard, want_audio)
            self._cancel_speech(session)
            session.live = _Live(self.voice) if live else None
            channel = _PageChannel(session, name=f"your {device}", armed_by=ArmedBy.VOICE)
            self._face("thinking", f"your {device}", command)
            asyncio.run_coroutine_threadsafe(self._start(session, command, channel, speak=want_audio is not False),
                                             self._loop).result(5)
            heard = command
        if live and session.live is not None:
            return self._out_live(session, heard)
        kind, words = asyncio.run_coroutine_threadsafe(self._next(session), self._loop).result(REPLY_WAIT_S + 5)
        self._converse(session, heard, words)
        return self._out(heard, words, awaiting=kind == "ask", want_audio=want_audio, pre=session.prespeak,
                         session=session)

    def _told_to_stop(self, heard: str, addressed: bool) -> bool:
        """"Stop" while NOVA is working (ADR 0050): with its name, with the key held, or just the word."""
        from nova.brain.address import strip_address
        from nova.hub.conversation import words

        command = strip_address(heard, self._names())
        said = " ".join(words(command if command is not None else heard))
        return said in WORK_STOP or ((command is not None or addressed) and said in WORK_STOP_NAMED)

    async def _drop_turn(self, session: _Session) -> None:
        for t in (session.task, session.follow):
            if t is not None and not t.done():
                t.cancel()
        session.task = session.follow = None

    def _stop_work(self, session: _Session, heard: str) -> dict[str, Any]:
        def cancel() -> None:
            task = session.task
            if task is not None and not task.done():
                task.cancel()
                session.events.put_nowait(("done", "Okay, stopped."))      # whoever waits for the answer gets this one
            if self.face is not None and hasattr(self.face, "finished"):
                self.face.step_done(False)
                self.face.finished()

        self._loop.call_soon_threadsafe(cancel)
        return {"heard": heard, "say": "", "stopped": True, "awaiting": False}

    def _out_live(self, session: _Session, heard: str) -> dict[str, Any]:
        """The first piece as soon as it exists; the device fetches the rest while Claude writes on."""
        live = session.live
        jid = secrets.token_hex(8)
        with self._guard:
            now = time.monotonic()
            for k in [k for k, v in self._speech.items() if now - v["at"] > SPEECH_KEEP_S]:
                del self._speech[k]
            while len(self._speech) >= MAX_SPEECH_JOBS:
                del self._speech[min(self._speech, key=lambda k: self._speech[k]["at"])]
            self._speech[jid] = live
        session.speech = jid

        async def follow() -> None:
            _kind, words = await self._next(session)
            live.finish(words)
            if words:
                self._said.append((time.monotonic(), words))
            self._converse(session, heard, words)

        async def begin() -> None:
            if session.follow is not None and not session.follow.done():
                session.follow.cancel()              # one reader of the turn's events, never two
            session.follow = asyncio.get_running_loop().create_task(follow())

        asyncio.run_coroutine_threadsafe(begin(), self._loop).result(5)
        t0 = time.monotonic()
        first = live.first(REPLY_WAIT_S)
        out: dict[str, Any] = {"heard": heard, "say": live.texts[0] if live.texts else "", "awaiting": False,
                               "ms": {"voice": 0, "first": int((time.monotonic() - t0) * 1000)}}
        if first:
            out.update(audio=base64.b64encode(first).decode("ascii"), more=jid, live=True)
        return out

    def playing(self, body: Any) -> dict[str, Any]:
        """A device says which piece of a reply is being heard right now (part -1: all of it was). The
        screen shows the words with the voice, not ahead of it (ADR 0051)."""
        if not isinstance(body, dict) or not isinstance(body.get("id"), str) or not isinstance(body.get("part"), int):
            raise HubError('body must be {"id": "...", "part": 0, "secs": 1.5}')
        with self._guard:
            job = self._speech.get(body["id"])
        part, secs = body["part"], body.get("secs")
        texts = list(job["texts"]) if job is not None else []
        if self.face is None or not texts or not hasattr(self.face, "saying"):
            return {"ok": True}
        if part < 0:
            with self._guard:
                spoke = next((s for s in self._sessions.values() if s.speech == body["id"]), None)
            if spoke is not None and spoke.convo_until > 0 and self._open_s() > 0:
                spoke.replied_at = time.monotonic()                     # he has the whole minute after the voice ends
                spoke.convo_until = spoke.replied_at + self._open_s()
                if hasattr(self.face, "conversation"):
                    self.face.conversation(self._open_s())
            self.face.said_all(" ".join(texts) if body.get("cut") is not True else None)
        elif part < len(texts):
            secs = float(secs) if isinstance(secs, (int, float)) and not isinstance(secs, bool) else 1.0
            self.face.saying(" ".join(texts[:part]), texts[part], max(0.1, min(secs, 60.0)))
        return {"ok": True}

    # --- conversation mode (ADR 0029) -----------------------------------------

    def _names(self) -> list[str]:
        cfg = getattr(self.assistant, "config", None)
        return list(cfg.wake.names) if cfg is not None else ["nova"]

    def _open_s(self) -> float:
        cfg = getattr(self.assistant, "config", None)
        return float(getattr(getattr(cfg, "hub", None), "conversation_s", 0.0) or 0.0)

    def _for_nova(self, session: _Session, heard: str, now: float) -> bool:
        """A sentence without the name, in an open conversation: for NOVA?
        Clear cases are decided here; unclear ones by the judge. If the judge
        can't be asked, it isn't for NOVA."""
        from nova.hub.conversation import quick_verdict

        verdict = quick_verdict(heard, now - session.replied_at)
        if verdict is None and self.judge is not None:
            try:
                verdict = self.judge.decide(heard, list(session.recent))
            except Exception as exc:  # noqa: BLE001 -- never break the mic over a judgement
                _log.warning("conversation judge failed (%s)", type(exc).__name__)
                verdict = None
        return verdict is True

    def _converse(self, session: _Session, heard: str, words: str) -> None:
        """NOVA just answered: the conversation stays open OPEN_S from now."""
        open_s = self._open_s()
        if open_s <= 0:
            return
        from nova.hub.conversation import RECENT

        session.recent = (session.recent + [("Manav", heard), ("NOVA", words)])[-RECENT:]
        session.replied_at = time.monotonic()
        session.convo_until = session.replied_at + open_s
        if self.face is not None and hasattr(self.face, "conversation"):
            try:
                self.face.conversation(open_s)
            except Exception:  # noqa: BLE001
                pass

    def _close(self, session: _Session, heard: str, want_audio: Any) -> dict[str, Any]:
        session.convo_until = session.replied_at = 0.0
        session.recent = []
        if self.face is not None and hasattr(self.face, "conversation"):
            try:
                self.face.conversation(0)
            except Exception:  # noqa: BLE001
                pass
        return self._out(heard, "Anytime.", awaiting=False, want_audio=want_audio)

    def _heard(self, body: dict) -> str:
        if isinstance(body.get("text"), str):
            return " ".join(body["text"].split())[:MAX_TEXT]
        audio = body.get("audio")
        if not isinstance(audio, str):
            raise HubError("send text or audio")
        if not self.voice_ready():
            raise HubError("voice isn't set up on the hub yet (run: nova-hub voice); type instead")
        try:
            pcm = base64.b64decode(audio, validate=True)
        except (binascii.Error, ValueError):
            raise HubError("audio must be base64") from None
        try:
            return self.voice.transcribe(pcm)
        except ValueError as exc:
            raise HubError(str(exc)) from None

    def _session(self, sid: str) -> _Session:
        with self._guard:
            s = self._sessions.get(sid)
            if s is None:
                if len(self._sessions) >= MAX_SESSIONS:
                    idle = [k for k, v in self._sessions.items() if v.task is None or v.task.done()]
                    if not idle:
                        raise HubError("too many conversations at once")
                    del self._sessions[min(idle, key=lambda k: self._sessions[k].used)]
                s = self._sessions[sid] = _Session(self._loop)
            s.used = time.monotonic()
            return s

    # --- a phone call (ADR 0025): Twilio's webhooks can't wait long ----------

    def phone_say(self, call_sid: str, heard: str, wait_s: float) -> "tuple[str | None, bool]":
        """Something said on the call. Returns (words, awaiting); words None
        means NOVA is still thinking -- ask again with phone_wait()."""
        from nova.security.tiers import ArmedBy

        session = self._session(f"phone-{call_sid}")
        if session.answer is not None and not session.answer.done():
            self._loop.call_soon_threadsafe(_set, session.answer, heard)
            self._face("resume")
        elif session.task is None or session.task.done():
            channel = _PageChannel(session, name="a phone call", armed_by=ArmedBy.VOICE)
            self._face("thinking", "a phone call", heard)
            asyncio.run_coroutine_threadsafe(self._start(session, heard, channel), self._loop).result(5)
        return self._within(session, wait_s)

    def phone_wait(self, call_sid: str, wait_s: float) -> "tuple[str | None, bool]":
        return self._within(self._session(f"phone-{call_sid}"), wait_s)

    def _face(self, mode: str, a: str = "", b: str = "") -> None:
        if self.face is None:
            return
        try:
            if mode == "listening":
                self.face.listening(a)
            elif mode == "thinking":
                self.face.thinking(a, b)
            elif mode == "speaking":
                self.face.speaking(a)
            elif mode == "resume" and hasattr(self.face, "resume"):
                self.face.resume()
            elif mode == "first":
                getattr(self.face, "first", self.face.speaking)(a)
        except Exception:  # noqa: BLE001 -- the screen never breaks a conversation
            pass

    def _within(self, session: _Session, wait_s: float) -> "tuple[str | None, bool]":
        async def get():
            return await asyncio.wait_for(session.events.get(), wait_s)

        try:
            kind, words = asyncio.run_coroutine_threadsafe(get(), self._loop).result(wait_s + 2)
        except (asyncio.TimeoutError, TimeoutError):
            if session.task is None or session.task.done():
                return "", False
            return None, False
        self._face("speaking", words)
        return words, kind == "ask"

    async def _start(self, session: _Session, text: str, channel: Any = None, speak: bool = False,
                     dry_run: bool = False) -> None:
        while not session.events.empty():  # a reply nobody waited for (an earlier timeout)
            session.events.get_nowait()
        if session.prespeak is not None:
            session.prespeak.close()
        session.prespeak = None
        self._cancel_speech(session)      # a new turn: the voice stops making the rest of the last reply
        channel = channel or _PageChannel(session)
        session.dry_calls = [] if dry_run else None
        if dry_run:
            channel.dry_run = session.dry_calls
            channel.dry_key = session.serial
        if session.live is not None:
            channel.on_text = lambda so_far: session.live.feed(so_far) if session.live is not None else None
            channel.on_tool = lambda saying: session.live.pause(saying) if session.live is not None else None
        elif speak and self.voice_ready():
            session.prespeak = _Prespeak(self.voice)
            channel.on_text = session.prespeak.feed

        async def run() -> None:
            try:
                reply = await self.assistant.turn(text, channel)
            except Exception as exc:  # noqa: BLE001 -- one bad turn never takes the hub down
                _log.error("turn failed (%s)", type(exc).__name__)
                reply = "Sorry, something went wrong."
            await session.events.put(("done", reply))
            if self.face is not None and hasattr(self.face, "finished"):
                self.face.finished()

        session.task = asyncio.get_running_loop().create_task(run())

    async def _next(self, session: _Session) -> tuple[str, str]:
        try:
            return await asyncio.wait_for(session.events.get(), REPLY_WAIT_S)
        except asyncio.TimeoutError:
            return "done", "That's taking too long; I'll keep going and tell you when it's done."

    def _out(self, heard: str, words: str, *, awaiting: bool, want_audio: Any,
             pre: _Prespeak | None = None, session: _Session | None = None) -> dict[str, Any]:
        """The reply. It is spoken in pieces (2026-11-25): the first clause is
        synthesized now (often already made while Claude was writing) and
        returned with the words; the rest are synthesized in the background
        while it plays, and fetched in order with more(). The words go on the
        hub's face when the first sound is ready, not seconds before it."""
        out: dict[str, Any] = {"heard": heard, "say": words, "awaiting": awaiting}
        if words:
            self._said.append((time.monotonic(), words))
        if want_audio is not False and self.voice_ready() and words:
            parts = split_speech(words)
            try:
                tv = time.monotonic()
                first = (pre.take(parts[0]) if pre is not None else None) \
                    or self.voice.speak(voiced(parts[0], last=len(parts) == 1))
                out["audio"] = base64.b64encode(first).decode("ascii")
                out.setdefault("ms", {})["voice"] = int((time.monotonic() - tv) * 1000)
            except Exception as exc:  # noqa: BLE001 -- the words still arrive
                _log.warning("speech failed (%s)", type(exc).__name__)
                self._face("speaking", words)
                return out
            self._face("speaking", words)
            if len(parts) > 1:
                out["more"] = self._speech_job(parts[1:], pre)
                out["parts"] = len(parts) - 1
                if session is not None:
                    session.speech = out["more"]
            elif pre is not None:
                pre.close()
        else:
            self._face("speaking", words)
        return out

    def announce(self, device: str, text: str, wait_s: float = 8.0) -> bool:
        """NOVA speaks first (ADR 0043): a nudge or a note said out loud on a device, without
        him asking. True if the device took it. Never while he is mid-turn there; the
        conversation stays open after it so he can answer without saying "Nova"."""
        devices = getattr(self, "devices", None)
        text = " ".join((text or "").split())[:400]
        if not text or devices is None or not devices.online(device) or not self.voice_ready():
            return False
        session = self._session(f"device-{device}")
        if session.task is not None and not session.task.done():
            return False
        parts = split_speech(text)
        jid = self._speech_job(parts)
        fut = devices.submit(device, "say", "", {"id": jid, "parts": len(parts)})
        try:
            took = fut.result(wait_s).get("success") is True
        except Exception:  # noqa: BLE001 -- asleep, busy, gone
            devices.give_up(fut)
            took = False
        if not took:
            with self._guard:
                job = self._speech.get(jid)
            if job is not None:
                job["cancelled"] = True        # nobody will fetch it: stop making it
            return False
        self._said.append((time.monotonic(), text))
        self._face("first", text)
        session.speech = jid
        note = getattr(getattr(self.assistant, "brain", None), "note", None)
        if note is not None:          # so "yes, it's for class" has NOVA's question to answer
            try:
                note("(NOVA said this to Manav by itself)", text)
            except Exception:  # noqa: BLE001
                pass
        open_s = self._open_s()
        if open_s > 0:
            from nova.hub.conversation import RECENT

            session.recent = (session.recent + [("NOVA", text)])[-RECENT:]
            session.replied_at = time.monotonic()
            session.convo_until = session.replied_at + open_s
        return True

    def _cancel_speech(self, session: _Session) -> None:
        """Stop making the voice for the rest of a reply nobody will hear (he cut in, or moved on):
        the voice is one at a time, and the next reply's first words shouldn't queue behind it."""
        jid, session.speech = session.speech, None
        if jid is None:
            return
        with self._guard:
            job = self._speech.get(jid)
        if job is not None:
            with job["cond"]:
                job["cancelled"] = True
                job["cond"].notify_all()

    # --- the rest of a long reply's speech ------------------------------------

    def _speech_job(self, parts: list[str], pre: _Prespeak | None = None) -> str:
        jid = secrets.token_hex(8)
        job = {"texts": list(parts), "parts": [None] * len(parts), "cond": threading.Condition(), "at": time.monotonic(), "cancelled": False}
        with self._guard:
            now = time.monotonic()
            for k in [k for k, v in self._speech.items() if now - v["at"] > SPEECH_KEEP_S]:
                del self._speech[k]
            while len(self._speech) >= MAX_SPEECH_JOBS:
                del self._speech[min(self._speech, key=lambda k: self._speech[k]["at"])]
            self._speech[jid] = job

        def run() -> None:
            for i, text in enumerate(parts):
                if job["cancelled"]:
                    break
                try:
                    later = getattr(self.voice, "speak_later", self.voice.speak)
                    audio = (pre.take(text) if pre is not None else None) or later(voiced(text, last=i == len(parts) - 1))
                except Exception as exc:  # noqa: BLE001
                    _log.warning("speech failed (%s)", type(exc).__name__)
                    audio = b""
                with job["cond"]:
                    job["parts"][i] = audio
                    job["cond"].notify_all()
            if pre is not None:
                pre.close()

        threading.Thread(target=run, name="speech", daemon=True).start()
        return jid

    def more(self, body: Any) -> dict[str, Any]:
        """{"id", "part"} -> that piece of a long reply's speech, waiting for
        it if it's still being synthesized."""
        if not isinstance(body, dict) or not isinstance(body.get("id"), str) \
                or not isinstance(body.get("part"), int) or isinstance(body.get("part"), bool):
            raise HubError('body must be {"id": "...", "part": 0}')
        with self._guard:
            job = self._speech.get(body["id"])
        part = body["part"]
        if isinstance(job, _Live) and part >= 0:
            return job.get(part, LIVE_WAIT_S)
        if job is None or not 0 <= part < len(job["parts"]):
            raise HubError("no such speech")
        with job["cond"]:
            job["cond"].wait_for(lambda: job["parts"][part] is not None or job["cancelled"], timeout=SPEECH_WAIT_S)
            audio = job["parts"][part]
            if audio is None and job["cancelled"]:
                return {"audio": "", "last": True}      # he cut in: there is no more of this reply
        if audio is None:
            raise HubError("still speaking that; ask again")
        return {"audio": base64.b64encode(audio).decode("ascii") if audio else "",
                "last": part == len(job["parts"]) - 1}


def _set(fut: asyncio.Future, value: str) -> None:
    if not fut.done():
        fut.set_result(value)
