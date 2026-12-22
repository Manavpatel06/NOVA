"""NOVA's ears on a device (ADR 0024): an always-open mic whose sentences go
to NOVA on the hub, and a speaker for the replies.

Used by the laptop helper (nova/link.py, sentences sent over Tailscale) and by
the hub's own mic (phase 3, handed over in-process). Only a small speech
detector (Silero VAD, ~2 MB) runs here; no speech-to-text, no voice model.

Every finished utterance goes to the hub, which transcribes it and acts only
when it starts with NOVA's name (or answers NOVA's question). The hub drops
everything else unlogged and unshown; this side never sees words at all.
The mic is ignored while a sentence is being handled.

While NOVA is speaking the mic stays open for one thing (ADR 0041): Manav
cutting in. If he talks over it (EchoGuard: speech clearly louder than NOVA's
own voice coming back from the speaker) or presses the talk key, the voice
stops at once and what he says goes to the hub marked as an interruption. If
the hub says it wasn't for NOVA, the reply carries on from the piece it was cut in.
"""
from __future__ import annotations

import base64
import inspect
import io
import queue
import threading
import time
import wave
from collections import deque
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("ears")

AFTER_SPEECH_S = 1.0   # keep ignoring the mic this long after NOVA stops talking (its echo; ADR 0035)
AFTER_QUIET_S = 0.3    # ... or only this long when the mic barely hears NOVA at all (measured by EchoGuard)
RATE = 16000
HOLD_MIN_S = 0.3       # a talk-key press shorter than this was a slip, not a sentence
HOLD_MAX_S = 30.0      # and nothing longer than this is kept
STOP_MAX_S = 3.0       # while NOVA works, only something this short is sent on (it may be "stop")
CUT_WAIT_S = 1.2       # after the voice stopped for him: no sentence started within this = a false alarm
LEVEL_HOP_S = 0.03     # how finely the loudness of what NOVA plays is followed


def to_pcm16(audio: Any) -> bytes:
    import numpy as np

    return (np.clip(np.asarray(audio, dtype=np.float32), -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def from_wav(data: bytes):
    import numpy as np

    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit audio")
        frames = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            frames = frames.reshape(-1, w.getnchannels()).mean(axis=1)
        return frames, w.getframerate()


def piece_levels(data: bytes) -> Any:
    """How loud a piece of NOVA's speech is, every LEVEL_HOP_S."""
    import numpy as np

    frames, rate = from_wav(data)
    hop = max(1, int(rate * LEVEL_HOP_S))
    n = len(frames) // hop
    if n == 0:
        return np.zeros(1, dtype=np.float32)
    return np.sqrt(np.mean(np.square(frames[: n * hop]).reshape(n, hop), axis=1))


class EchoGuard:
    """While NOVA is speaking: is the mic hearing Manav, or only NOVA's own voice from the speaker?

    It knows how loud NOVA is playing right now, and learns how much of that comes back into
    the mic (`coupling`). On his laptop almost none does (measured 2026-11-30: NOVA at -22 dB
    arrives at -88 dB and the speech detector never fires); on a device whose mic hears its
    speaker well, the bar is that much higher and he has to speak up or use the talk key.
    He is cutting in when the speech detector hears speech that is LOUDER times louder than
    the echo could be, for START_MS."""

    START_MS = 240.0
    LOUDER = 3.0          # about 10 dB above the loudest echo expected
    FLOOR = 3e-4          # and never quieter than about -70 dB
    WINDOW_S = 0.9        # what was played up to this long ago may still be arriving (buffers, the room)
    SETTLE_S = 0.7        # nothing is learned this soon after a reply starts: its echo may not be back yet
    START_COUPLING = 0.5  # before anything is learned: assume a loud echo
    LEARN = 80            # mic frames remembered when learning (about 2.5 s)
    PREROLL_MS = 450.0

    def __init__(self, vad: Any, *, threshold: float = 0.5) -> None:
        self._vad = vad
        self._threshold = threshold
        self.coupling = self.START_COUPLING
        self.strict = 1.0                 # raised after a false alarm
        self._ratios: deque[float] = deque(maxlen=self.LEARN)
        self._playing: deque[tuple[float, Any]] = deque(maxlen=3)
        self._began = 0.0
        self._run_ms = 0.0
        self._miss = 0
        self._recent: deque[Any] = deque()
        self._recent_ms = 0.0

    def begin(self, now: float) -> None:
        """A reply starts (or carries on after a false alarm)."""
        self._began = now
        self._run_ms, self._miss = 0.0, 0
        self._recent.clear()
        self._recent_ms = 0.0
        try:
            self._vad.reset()
        except Exception:  # noqa: BLE001
            pass

    def playing(self, levels: Any, now: float) -> None:
        """One piece of NOVA's voice starts playing now."""
        self._playing.append((now, levels))

    def played(self, now: float) -> float:
        """The loudest NOVA has been in the last WINDOW_S."""
        loudest = 0.0
        for start, levels in self._playing:
            first = max(0, int((now - self.WINDOW_S - start) / LEVEL_HOP_S))
            last = int((now - start) / LEVEL_HOP_S) + 1
            if last > 0 and first < len(levels):
                loudest = max(loudest, float(levels[first:last].max()))
        return loudest

    def frame(self, frame: Any, now: float) -> bool:
        """One slice of microphone sound while NOVA speaks. True: he is cutting in."""
        import numpy as np

        ms = 1000.0 * len(frame) / RATE
        self._recent.append(frame)
        self._recent_ms += ms
        while self._recent and self._recent_ms - 1000.0 * len(self._recent[0]) / RATE >= self.PREROLL_MS:
            self._recent_ms -= 1000.0 * len(self._recent.popleft()) / RATE
        level = float(np.sqrt(np.mean(np.square(np.asarray(frame, dtype=np.float32))) + 1e-12))
        try:
            prob = float(self._vad.process(frame))
        except Exception:  # noqa: BLE001
            prob = 0.0
        played = self.played(now)
        bar = max(self.FLOOR, self.LOUDER * self.strict * self.coupling * played)
        if prob >= self._threshold and level > bar:
            self._run_ms += ms
            self._miss = 0
        else:
            self._miss += 1
            if self._miss > 2:
                self._run_ms = 0.0
        if self._run_ms == 0.0 and played > 1e-3 and now - self._began >= self.SETTLE_S:
            self._ratios.append(level / played)      # what the mic hears of NOVA when he is quiet
            if len(self._ratios) >= 15:
                self.coupling = sorted(self._ratios)[int(0.9 * (len(self._ratios) - 1))]
        return self._run_ms >= self.START_MS

    def preroll(self) -> list[Any]:
        """The last moments heard, so the start of his sentence isn't lost."""
        return list(self._recent)

    def false_alarm(self) -> None:
        """It stopped NOVA for something that wasn't him talking to it: be harder to convince."""
        self.strict = min(self.strict * 2.0, 16.0)

    def confirmed(self) -> None:
        """It stopped NOVA and he really was talking to it: ease back."""
        self.strict = max(1.0, self.strict / 2.0)


class _Reply:
    """One reply's sound: its pieces arrive while the earlier ones play."""

    def __init__(self) -> None:
        self._pieces: list[bytes] = []
        self._complete = False
        self.dropped = False
        self.live = False              # still being written while it plays: its end is announced, not counted
        self.id, self.offset = "", 0   # the hub's name for it, and which of its pieces is ours at 0
        self._cond = threading.Condition()

    def add(self, data: bytes) -> None:
        with self._cond:
            self._pieces.append(data)
            self._cond.notify_all()

    def finish(self) -> None:
        with self._cond:
            self._complete = True
            self._cond.notify_all()

    def drop(self) -> None:
        with self._cond:
            self.dropped = True
            self._cond.notify_all()

    def ready(self, i: int) -> bool:
        with self._cond:
            return len(self._pieces) > i or self._complete or self.dropped

    def get(self, i: int, wait_s: float = 40.0) -> bytes | None:
        """Piece i, waiting for it; None when there is no such piece (or the reply was dropped)."""
        with self._cond:
            self._cond.wait_for(lambda: len(self._pieces) > i or self._complete or self.dropped, timeout=wait_s)
            return self._pieces[i] if len(self._pieces) > i and not self.dropped else None


class Speaker:
    """One reply through one open stream (ADR 0051). Opening and closing the output for every piece put
    about 0.4 s of nothing between them (measured on his monitor's speakers, 2026-12-22): the voice
    sounded broken. While the next piece is still being made, quiet is played, so a monitor or a
    Bluetooth speaker doesn't fall asleep and swallow the next word."""

    BLOCK_S = 0.04

    def __init__(self, open_stream: Callable[[int], Any] | None = None) -> None:
        self._open = open_stream or self._default
        self._stream: Any = None
        self._rate = 0

    @staticmethod
    def _default(rate: int) -> Any:
        import sounddevice as sd

        stream = sd.OutputStream(samplerate=rate, channels=1, dtype="float32", latency=0.12)
        stream.start()
        return stream

    def _ensure(self, rate: int) -> None:
        import numpy as np

        if self._stream is None or rate != self._rate:
            self.close()
            self._stream, self._rate = self._open(rate), rate
            self._stream.write(np.zeros((int(rate * 0.08), 1), dtype=np.float32))     # the speaker wakes on this, not on a word

    def play(self, data: bytes, stop: threading.Event) -> bool:
        """All of a piece (True), or up to where he cut in (False)."""
        import numpy as np

        frames, rate = from_wav(data)
        frames = np.asarray(frames, dtype=np.float32).reshape(-1, 1)
        self._ensure(rate)
        step = max(1, int(rate * self.BLOCK_S))
        for at in range(0, len(frames), step):
            if stop.is_set():
                self.abort()
                return False
            self._stream.write(frames[at: at + step])
        return True

    def quiet(self) -> None:
        import numpy as np

        if self._stream is None:
            time.sleep(self.BLOCK_S)
        else:
            self._stream.write(np.zeros((int(self._rate * self.BLOCK_S), 1), dtype=np.float32))

    def abort(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.abort()
            stream.close()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            stream.stop()             # plays out what is still in the buffer
            stream.close()


class Ears:
    def __init__(
        self,
        send: Callable[..., dict],
        *,
        listening: Callable[[], bool] = lambda: True,
        silence_ms: int = 800,
        max_ms: int = 15000,
        min_speech_ms: int = 300,
        play: Callable[..., Any] | None = None,
        more: Callable[[str, int], dict] | None = None,
        held: Callable[[], bool] | None = None,
        barge_in: bool = True,
        guard: EchoGuard | None = None,
        playing: Callable[[str, int, float, bool], Any] | None = None,
        speaker: Callable[[], Speaker] = Speaker,
    ) -> None:
        self._playing = playing       # told which piece is being heard, so the hub's screen can keep pace
        self._tell: "queue.Queue[tuple]" = queue.Queue()
        self._speaker = speaker if play is None else None      # tests hand in their own `play`
        self._send = send
        self._held = held          # the talk key (ADR 0036): while down, everything heard is for NOVA
        self._holding = False
        self._hold: list[Any] = []
        self._hold_len = 0
        self._more = more
        self._listening = listening
        self._seg_args = dict(silence_ms=silence_ms, max_ms=max_ms, min_speech_ms=min_speech_ms)
        self._play = play or play_wav
        try:
            self._stoppable = "stop" in inspect.signature(self._play).parameters
        except (TypeError, ValueError):
            self._stoppable = False
        self._busy = threading.Event()
        self._deaf_until = 0.0
        self._work: "queue.Queue[tuple | None]" = queue.Queue(maxsize=2)
        # cutting in while NOVA speaks (ADR 0041)
        self._barge_in = barge_in
        self._guard = guard
        self._speaking = threading.Event()     # a reply is being played
        self._waiting = threading.Event()      # NOVA is working on what he said: "stop" still gets through (ADR 0050)
        self._stopping = threading.Event()     # ... one such sentence at a time
        self._stop_play = threading.Event()    # ... and should stop now
        self._cut: str | None = None           # "voice" or "key": the voice stopped for him; his sentence is being taken
        self._cut_at = 0.0
        self._paused: tuple[_Reply, int] | None = None   # the reply that was cut, and the piece it was cut in
        self._hush = False                     # he only wanted quiet: the cut reply is not kept

    # --- the loop (its own thread) ------------------------------------------

    def run(self, stop: threading.Event) -> None:
        from nova.audio.capture import Capture
        from nova.audio.utterance import UtteranceSegmenter
        from nova.audio.vad import Vad

        vad = Vad()
        vad.load()
        if not vad.available:
            _log.error("Ears are off: the speech detector (models/vad/silero_vad.onnx) is missing")
            return
        seg = UtteranceSegmenter(vad, **self._seg_args)
        if self._barge_in and self._guard is None:
            second = Vad()                      # its own detector: the two must not share one memory
            second.load()
            if second.available:
                self._guard = EchoGuard(second)
        try:
            cap = Capture()
            cap.start()
        except Exception as exc:  # noqa: BLE001 -- no mic: say so, keep everything else running
            _log.error("Ears are off: couldn't open the microphone (%s)", exc)
            return
        worker = threading.Thread(target=self._worker, args=(stop,), name="ears-send", daemon=True)
        worker.start()
        _log.info("Listening for \"Nova, ...\"%s", " (or hold the talk key)" if self._held else "")
        try:
            while not stop.is_set():
                try:
                    frame = cap.read(timeout=0.5)
                except queue.Empty:
                    continue
                self.frame(frame, seg)
        finally:
            cap.stop()

    def frame(self, frame: Any, seg: Any) -> None:
        """One slice of microphone sound."""
        now = time.monotonic()
        if self._speaking.is_set() and self._cut is None:
            self._over_nova(frame, seg, now)
            return
        cutting = self._cut is not None        # NOVA went quiet for him: this is his sentence
        if self._waiting.is_set() and not cutting and not self._holding and self._listening():
            if self._stopping.is_set():
                return
            said = seg.process(frame)
            if said is not None and len(said) <= STOP_MAX_S * RATE:       # "stop" is short; a conversation isn't sent
                self._send_stop(to_pcm16(said), bool(self._held is not None and self._held()))
            return
        blocked = (not self._listening() or self._busy.is_set()) and not cutting
        if self._held is not None and self._held() and not blocked:
            if not self._holding:                       # the talk key just went down
                self._holding, self._hold, self._hold_len = True, [], 0
                if seg.in_speech:
                    seg.reset()
            if self._hold_len < HOLD_MAX_S * RATE:
                self._hold.append(frame)
                self._hold_len += len(frame)
            return
        if self._holding:                               # it came up: what was said is for NOVA
            frames, self._hold, self._holding = self._hold, [], False
            if not blocked and self._hold_len >= HOLD_MIN_S * RATE:
                import numpy as np

                self._cut = None
                self.feed(to_pcm16(np.concatenate(frames)), addressed=True, interrupt=cutting)
            elif cutting:
                self._quiet(now)                        # a tap on the key while NOVA talks: just stop talking
            return
        if self._cut == "key":                          # the key was up again before a single frame was held
            self._quiet(now)
            return
        if blocked or (now < self._deaf_until and not cutting):
            if seg.in_speech:
                seg.reset()
            return
        utterance = seg.process(frame)
        if utterance is not None:
            self._cut = None
            self.feed(to_pcm16(utterance), interrupt=cutting)
        elif cutting and not seg.in_speech and now - self._cut_at > CUT_WAIT_S:
            self._false_alarm()                         # a cough, a door: NOVA carries on

    def _over_nova(self, frame: Any, seg: Any, now: float) -> None:
        """NOVA is speaking. Is he cutting in?"""
        if not self._barge_in:
            if seg.in_speech:
                seg.reset()
            return
        if self._held is not None and self._held():
            seg.reset()
            self._cut_in("key", now)
            return
        if self._guard is not None and self._guard.frame(frame, now):
            seg.reset()
            for earlier in self._guard.preroll():       # his first words, already heard
                seg.process(earlier)
            self._cut_in("voice", now)

    def _cut_in(self, how: str, now: float) -> None:
        self._cut, self._cut_at = how, now
        self._stop_play.set()

    def _quiet(self, now: float) -> None:
        """He only wanted NOVA to stop talking."""
        self._cut = None
        self._hush = True                               # in case the player hasn't noticed the stop yet
        paused, self._paused = self._paused, None
        if paused is not None:
            paused[0].drop()
        self._deaf_until = now + AFTER_QUIET_S

    def _false_alarm(self) -> None:
        self._cut = None
        if self._guard is not None:
            self._guard.false_alarm()
        if self._paused is not None:
            try:
                self._busy.set()
                self._work.put_nowait(None)             # carry on speaking
            except queue.Full:
                pass

    def _send_stop(self, pcm16: bytes, addressed: bool) -> None:
        """Something short said while NOVA works. The hub drops it unless it means stop."""
        self._stopping.set()

        def send() -> None:
            try:
                self._send(pcm16, True) if addressed else self._send(pcm16)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._stopping.clear()

        threading.Thread(target=send, name="ears-stop", daemon=True).start()

    def feed(self, pcm16: bytes, addressed: bool = False, interrupt: bool = False) -> None:
        """One finished utterance (16 kHz mono int16). addressed: said with the
        talk key held, so it is for NOVA whatever it starts with. interrupt:
        said over NOVA's voice, which stopped for it."""
        try:
            self._busy.set()
            self._work.put_nowait((pcm16, addressed, interrupt))
        except queue.Full:
            pass

    def say(self, speech_id: str, parts: int) -> bool:
        """NOVA speaks first (ADR 0043): play a line the hub has made, piece by piece. False when
        this isn't the moment: he is being heard or answered, or just cut NOVA off."""
        if self._more is None or parts < 1 or self._busy.is_set() or self._cut is not None or self._holding:
            return False
        try:
            self._busy.set()
            self._work.put_nowait(("say", speech_id, min(parts, 50)))
        except queue.Full:
            return False
        return True

    def _fetch(self, reply: _Reply, speech_id: str, first: int, count: int) -> None:
        """Get pieces first..first+count-1 of a reply in the background, as they are made."""
        reply.id, reply.offset = speech_id, first
        def fetch() -> None:
            i, tried = first, 0
            while i < first + count and not reply.dropped:
                try:
                    got = self._more(speech_id, i)
                    tried = 0
                except Exception as exc:  # noqa: BLE001
                    tried += 1
                    if tried < 3:             # one lost request is not the end of the sentence
                        continue
                    _log.warning("Couldn't get the rest of NOVA's reply (%s)", type(exc).__name__)
                    break
                if got.get("wait") is True:   # still being written
                    continue
                if got.get("audio") or not reply.live:
                    reply.add(base64.b64decode(got.get("audio") or ""))
                if reply.live and got.get("last") is True:
                    break
                i += 1
            reply.finish()

        threading.Thread(target=fetch, name="ears-more", daemon=True).start()

    def _worker(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                item = self._work.get(timeout=0.5)
            except queue.Empty:
                continue
            self._busy.set()
            try:
                if item is None:
                    self._carry_on()
                elif item[0] == "say":
                    reply = _Reply()
                    self._fetch(reply, item[1], 0, item[2])
                    self._speak(reply, 0)
                else:
                    self.handle(*item)
            finally:
                if self._work.empty():
                    self._busy.clear()

    def handle(self, pcm16: bytes, addressed: bool = False, interrupt: bool = False) -> dict:
        try:
            self._waiting.set()
            if interrupt:
                out = self._send(pcm16, addressed, True)
            else:
                out = self._send(pcm16, True) if addressed else self._send(pcm16)
        except Exception as exc:  # noqa: BLE001 -- the hub may be restarting
            _log.warning("Couldn't reach NOVA on the hub (%s)", type(exc).__name__)
            return {}
        finally:
            self._waiting.clear()
        if not isinstance(out, dict) or out.get("ignored"):
            if interrupt and self._paused is not None:   # it wasn't for NOVA after all: carry on
                if self._guard is not None:
                    self._guard.false_alarm()
                self._carry_on()
            return out if isinstance(out, dict) else {}
        paused, self._paused = self._paused, None
        if paused is not None:
            paused[0].drop()                            # he moved on: the rest of that reply is never said
        if interrupt and not addressed and self._guard is not None:
            self._guard.confirmed()
        audio = out.get("audio")
        if not (isinstance(audio, str) and audio):
            return out
        # a reply comes in pieces: fetch the next while this one plays
        reply = _Reply()
        reply.add(base64.b64decode(audio))
        rest = out.get("parts") if isinstance(out.get("parts"), int) else 0
        if self._more is not None and isinstance(out.get("more"), str) and out.get("live") is True:
            reply.live = True
            self._fetch(reply, out["more"], 1, 400)
            reply.offset = 0
        elif self._more is not None and isinstance(out.get("more"), str) and rest > 0:
            self._fetch(reply, out["more"], 0, min(rest, 50))
            reply.id = ""          # an older kind of reply: its pieces are numbered differently, so nothing is reported
        else:
            reply.finish()
        self._speak(reply, 0)
        return out

    def _report(self, reply: _Reply, i: int, data: bytes, cut: bool = False) -> None:
        """Tell the hub what is being heard, without the voice ever waiting for it."""
        if self._playing is None or not reply.id:
            return
        try:
            secs = len(from_wav(data)[0]) / from_wav(data)[1] if data else 0.0
        except Exception:  # noqa: BLE001
            secs = 0.0
        self._tell.put((reply.id, i if i < 0 else i + reply.offset, secs, cut))
        if not getattr(self, "_teller", None):
            def tell() -> None:
                while True:
                    item = self._tell.get()
                    try:
                        self._playing(*item)
                    except Exception:  # noqa: BLE001 -- only the screen's pace
                        pass

            self._teller = threading.Thread(target=tell, name="ears-tell", daemon=True)
            self._teller.start()

    def _carry_on(self) -> None:
        paused, self._paused = self._paused, None
        if paused is not None and not paused[0].dropped:
            self._speak(*paused)

    def _speak(self, reply: _Reply, start: int) -> None:
        """Play a reply from piece `start`. If he cuts in, remember where."""
        self._stop_play.clear()
        self._hush = False
        if self._guard is not None:
            self._guard.begin(time.monotonic())
        self._speaking.set()
        cut = False
        speaker = self._speaker() if self._speaker is not None else None
        i = start
        try:
            while not cut:
                if speaker is not None:
                    while not reply.ready(i) and not self._stop_play.is_set():
                        speaker.quiet()
                    if self._stop_play.is_set() and not reply.ready(i):
                        cut = True
                        if self._hush:
                            reply.drop()
                        else:
                            self._paused = (reply, i)
                        break
                data = reply.get(i)
                if data is None:
                    break
                if data:
                    if self._guard is not None:
                        try:
                            self._guard.playing(piece_levels(data), time.monotonic())
                        except Exception:  # noqa: BLE001 -- a piece it can't measure is simply not guarded
                            pass
                    self._report(reply, i, data)
                    if speaker is not None:
                        cut = speaker.play(data, self._stop_play) is False
                    elif self._stoppable:
                        cut = self._play(data, stop=self._stop_play) is False
                    else:
                        self._play(data)
                    cut = cut or self._stop_play.is_set()
                if cut and self._hush:
                    reply.drop()
                elif cut:
                    self._paused = (reply, i)
                else:
                    i += 1
        except Exception as exc:  # noqa: BLE001
            _log.warning("Couldn't play NOVA's reply (%s)", type(exc).__name__)
        finally:
            if speaker is not None:
                try:
                    speaker.abort() if cut else speaker.close()
                except Exception:  # noqa: BLE001 -- the speaker was unplugged
                    pass
            self._speaking.clear()
            self._report(reply, -1, b"", cut)
            if not cut:
                echo = self._guard is None or self._guard.coupling > 0.02
                self._deaf_until = time.monotonic() + (AFTER_SPEECH_S if echo else AFTER_QUIET_S)


def play_wav(data: bytes, stop: threading.Event | None = None) -> bool:
    """Play a WAV on the default speaker until it's done (True) or `stop` is set (False)."""
    import sounddevice as sd

    frames, rate = from_wav(data)
    sd.play(frames, rate)
    if stop is None:
        sd.wait()
        return True
    stream = sd.get_stream()
    until = time.monotonic() + len(frames) / rate + 2.0
    while stream.active and time.monotonic() < until:
        if stop.wait(0.02):
            sd.stop()
            return False
    return True
