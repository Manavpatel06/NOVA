"""NOVA's ears on a device (ADR 0024): an always-open mic whose sentences go
to NOVA on the hub, and a speaker for the replies.

Used by the laptop helper (nova/link.py, sentences sent over Tailscale) and by
the hub's own mic (phase 3, handed over in-process). Only a small speech
detector (Silero VAD, ~2 MB) runs here; no speech-to-text, no voice model.

Every finished utterance goes to the hub, which transcribes it and acts only
when it starts with NOVA's name (or answers NOVA's question). The hub drops
everything else unlogged and unshown; this side never sees words at all.
The mic is ignored while NOVA is speaking (it must not hear itself) and
while a sentence is being handled.
"""
from __future__ import annotations

import base64
import io
import queue
import threading
import time
import wave
from typing import Any, Callable

from nova.log import get_logger

_log = get_logger("ears")

AFTER_SPEECH_S = 1.0   # keep ignoring the mic this long after NOVA stops talking (its echo; ADR 0035)
RATE = 16000
HOLD_MIN_S = 0.3       # a talk-key press shorter than this was a slip, not a sentence
HOLD_MAX_S = 30.0      # and nothing longer than this is kept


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


class Ears:
    def __init__(
        self,
        send: Callable[[bytes], dict],
        *,
        listening: Callable[[], bool] = lambda: True,
        silence_ms: int = 800,
        max_ms: int = 15000,
        min_speech_ms: int = 300,
        play: Callable[[bytes], None] | None = None,
        more: Callable[[str, int], dict] | None = None,
        held: Callable[[], bool] | None = None,
    ) -> None:
        self._send = send
        self._held = held          # the talk key (ADR 0036): while down, everything heard is for NOVA
        self._holding = False
        self._hold: list[Any] = []
        self._hold_len = 0
        self._more = more
        self._listening = listening
        self._seg_args = dict(silence_ms=silence_ms, max_ms=max_ms, min_speech_ms=min_speech_ms)
        self._play = play or play_wav
        self._busy = threading.Event()
        self._deaf_until = 0.0
        self._work: "queue.Queue[tuple[bytes, bool]]" = queue.Queue(maxsize=2)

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
        blocked = not self._listening() or self._busy.is_set()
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

                self.feed(to_pcm16(np.concatenate(frames)), addressed=True)
            return
        if blocked or time.monotonic() < self._deaf_until:
            if seg.in_speech:
                seg.reset()
            return
        utterance = seg.process(frame)
        if utterance is not None:
            self.feed(to_pcm16(utterance))

    def feed(self, pcm16: bytes, addressed: bool = False) -> None:
        """One finished utterance (16 kHz mono int16). addressed: said with the
        talk key held, so it is for NOVA whatever it starts with."""
        try:
            self._busy.set()
            self._work.put_nowait((pcm16, addressed))
        except queue.Full:
            pass

    def _worker(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                pcm16, addressed = self._work.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.handle(pcm16, addressed)
            finally:
                self._busy.clear()

    def handle(self, pcm16: bytes, addressed: bool = False) -> dict:
        try:
            out = self._send(pcm16, True) if addressed else self._send(pcm16)
        except Exception as exc:  # noqa: BLE001 -- the hub may be restarting
            _log.warning("Couldn't reach NOVA on the hub (%s)", type(exc).__name__)
            return {}
        if not isinstance(out, dict) or out.get("ignored"):
            return out if isinstance(out, dict) else {}
        audio = out.get("audio")
        if not (isinstance(audio, str) and audio):
            return out
        # a long reply comes in pieces: fetch the next while this one plays
        pieces: "queue.Queue[bytes | None]" = queue.Queue()
        pieces.put(base64.b64decode(audio))
        rest = out.get("parts") if isinstance(out.get("parts"), int) else 0
        if self._more is not None and isinstance(out.get("more"), str) and rest > 0:
            def fetch() -> None:
                for i in range(min(rest, 50)):
                    try:
                        got = self._more(out["more"], i)
                        pieces.put(base64.b64decode(got.get("audio") or ""))
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("Couldn't get the rest of NOVA's reply (%s)", type(exc).__name__)
                        break
                pieces.put(None)

            threading.Thread(target=fetch, name="ears-more", daemon=True).start()
        else:
            pieces.put(None)
        try:
            while True:
                try:
                    data = pieces.get(timeout=40)
                except queue.Empty:
                    break
                if data is None:
                    break
                if data:
                    self._play(data)
        except Exception as exc:  # noqa: BLE001
            _log.warning("Couldn't play NOVA's reply (%s)", type(exc).__name__)
        finally:
            self._deaf_until = time.monotonic() + AFTER_SPEECH_S
        return out


def play_wav(data: bytes) -> None:
    """Play a WAV on the default speaker and wait until it's done."""
    import sounddevice as sd

    frames, rate = from_wav(data)
    sd.play(frames, rate)
    sd.wait()
