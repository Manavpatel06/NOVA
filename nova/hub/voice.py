"""NOVA's ears and voice on the hub (ADR 0023).

Speech to text: faster-whisper on the CPU (int8; `hub.stt_model`, small.en by
default -- the laptop's large-v3-turbo is far too slow without a GPU).
Text to speech: Kokoro, the same voice as on the laptop.

Both models are read from ~/NOVA/models only (`nova-hub voice` downloads
them once); nothing here ever downloads, and audio is never written to disk.

Audio in: 16 kHz mono 16-bit PCM (what the talk page sends). Audio out: a
WAV file's bytes. One sentence at a time (a lock), and both models load on
first use, or ahead of it with warm_up().
"""
from __future__ import annotations

import io
import re
import threading
import time
import wave
from typing import Any

from nova import MODELS_DIR
from nova.log import get_logger

_log = get_logger("hub.voice")

SAMPLE_RATE = 16_000
MAX_SECONDS = 60
#: where `nova-hub voice` puts the Whisper model (Hugging Face cache layout)
STT_DIR = MODELS_DIR / "hf"


class VoiceUnavailable(RuntimeError):
    pass


class HubVoice:
    def __init__(self, *, stt_model: str = "small.en", voice: str = "af_heart", threads: int = 4,
                 prompt: Any = None, lang: str = "en-us", say_as: Any = None) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,39}", stt_model or ""):
            raise ValueError(f"not a Whisper model name: {stt_model!r}")
        self.stt_model = stt_model
        self.voice = voice
        self.lang = lang          # the language the sounds are worked out in (ADR 0042)
        #: text -> text as it should be said ("Manav" -> "Mahnuv"); nova.hub.saying.Saying.say_as
        self._say_as = say_as
        self._threads = threads
        #: the words NOVA should hear right (nova.hub.vocabulary.Vocabulary.prompt)
        self._prompt = prompt
        self._stt = None
        self._tts = None
        # hearing and speaking each have their own lock (2026-11-26): a sentence said while the rest of
        # a reply is being voiced is heard at once instead of waiting seconds behind that piece
        self._stt_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        # speech-to-text goes before voicing the later pieces of an earlier reply (2026-11-26:
        # a sentence said right after a long answer waited ~3 s behind them)
        self._turn = threading.Condition()
        self._hearing = 0

    # --- readiness --------------------------------------------------------

    def missing(self) -> list[str]:
        """What `nova-hub voice` still has to install, in plain words."""
        from nova import TTS_MODEL_PATH, TTS_VOICES_PATH

        out = []
        for module, what in (("numpy", "numpy"), ("faster_whisper", "faster-whisper"), ("kokoro_onnx", "kokoro-onnx")):
            try:
                __import__(module)
            except Exception:  # noqa: BLE001 -- any import failure means "not usable"
                out.append(what)
        if not TTS_MODEL_PATH.exists() or not TTS_VOICES_PATH.exists():
            out.append("the Kokoro voice files")
        if not any(STT_DIR.glob(f"models--*faster-whisper-{self.stt_model}*")):
            out.append(f"the Whisper {self.stt_model} model")
        return out

    def ready(self) -> bool:
        return not self.missing()

    def warm_up(self) -> None:
        """Load both models now so the first sentence isn't slow."""
        with self._stt_lock:
            self._load_stt()
        with self._tts_lock:
            self._load_tts()

    # --- speech to text ---------------------------------------------------

    def _load_stt(self):
        if self._stt is None:
            try:
                from faster_whisper import WhisperModel
            except Exception as exc:  # noqa: BLE001
                raise VoiceUnavailable(f"speech recognition isn't installed ({type(exc).__name__})") from exc
            t0 = time.monotonic()
            try:
                self._stt = WhisperModel(self.stt_model, device="cpu", compute_type="int8", cpu_threads=self._threads,
                                         download_root=str(STT_DIR), local_files_only=True)
            except Exception as exc:  # noqa: BLE001
                raise VoiceUnavailable(f"the Whisper model isn't downloaded ({type(exc).__name__})") from exc
            _log.info("Whisper %s loaded on the CPU in %.1fs", self.stt_model, time.monotonic() - t0)
        return self._stt

    def transcribe(self, pcm16: bytes) -> str:
        """16 kHz mono int16 PCM -> text ("" for silence)."""
        return self.transcribe_scored(pcm16)[0]

    def transcribe_scored(self, pcm16: bytes) -> tuple[str, float]:
        """(text, confidence): Whisper's average log-probability for the least
        sure part of what it heard -- 0 is certain, -1 is a guess (ADR 0035)."""
        import numpy as np

        if len(pcm16) % 2:
            pcm16 = pcm16[:-1]
        if len(pcm16) > SAMPLE_RATE * 2 * MAX_SECONDS:
            raise ValueError(f"audio longer than {MAX_SECONDS} seconds")
        audio = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        if audio.size < SAMPLE_RATE // 4:  # under a quarter second: nothing was said
            return "", 0.0
        with self._turn:
            self._hearing += 1
        try:
            return self._transcribe(audio)
        finally:
            with self._turn:
                self._hearing -= 1
                self._turn.notify_all()

    def _transcribe(self, audio) -> tuple[str, float]:
        from nova.stt.transcriber import _is_silence_hallucination

        with self._stt_lock:
            model = self._load_stt()
            # accuracy first (2026-11-27, ADR 0034): beam 5 and Manav's own words as the prompt took word
            # errors from 7.1 % to 2.8 % on NOVA's test commands; no false "Nova" in chatter or noise
            words = ""
            if self._prompt is not None:
                try:
                    words = self._prompt() or ""
                except Exception:  # noqa: BLE001 -- hearing never fails over the word list
                    words = ""
            segments, _info = model.transcribe(audio, language="en", condition_on_previous_text=False,
                                               initial_prompt=words or None,
                                               hotwords=None if words else "Nova Manav", vad_filter=True,
                                               beam_size=5, without_timestamps=True)
            kept = [s for s in segments if not _is_silence_hallucination(s)]
            text = "".join(s.text for s in kept).strip()
            # how sure Whisper was: the least sure part (ADR 0035). Real commands measured -0.41 at
            # worst; garbled sound that came out as words, -0.46 to -1.3
            confidence = min((float(s.avg_logprob) for s in kept), default=0.0)
            if text and _parrots(text, words):
                confidence = -9.0   # the word list read back, not speech ("Canvas, Tempe, Canvas")
            return text, confidence

    # --- text to speech ---------------------------------------------------

    def _load_tts(self):
        if self._tts is None:
            from nova import TTS_MODEL_PATH, TTS_VOICES_PATH

            try:
                from kokoro_onnx import Kokoro

                self._tts = Kokoro(str(TTS_MODEL_PATH), str(TTS_VOICES_PATH))
            except Exception as exc:  # noqa: BLE001
                raise VoiceUnavailable(f"the Kokoro voice isn't installed ({type(exc).__name__})") from exc
            _log.info("Kokoro voice loaded")
        return self._tts

    def speak_later(self, text: str) -> bytes:
        """speak(), but only once nobody is waiting to be heard: for the later
        pieces of a reply, which have until the earlier ones finish playing."""
        with self._turn:
            self._turn.wait_for(lambda: self._hearing == 0, timeout=30)
        return self.speak(text)

    def speak(self, text: str) -> bytes:
        """Text -> a WAV file's bytes."""
        import numpy as np

        text = " ".join((text or "").split())[:2000]
        if not text:
            return b""
        if self._say_as is not None:
            try:
                text = self._say_as(text)
            except Exception:  # noqa: BLE001 -- a broken word list never silences NOVA
                pass
        with self._tts_lock:
            pcm, rate = self._load_tts().create(text, voice=self.voice, lang=self.lang)
        samples = np.clip(np.asarray(pcm, dtype=np.float32), -1.0, 1.0)
        return to_wav((samples * 32767.0).astype("<i2").tobytes(), int(rate))


def _parrots(text: str, prompt: str) -> bool:
    """Whisper repeating its own word list back on non-speech: every word is
    from the list, or one word over and over."""
    ws = re.findall(r"[a-z0-9']+", text.lower())
    if not ws:
        return False
    listed = set(re.findall(r"[a-z0-9']+", (prompt or "").lower())) - {"words"}
    if len(ws) >= 2 and listed and all(w in listed for w in ws) and ws[0] != "nova":
        return True
    return len(ws) >= 3 and len(set(ws)) <= max(1, len(ws) // 3)


def to_wav(pcm16: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm16)
    return buf.getvalue()
