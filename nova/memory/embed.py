"""Turning a sentence into numbers so memories can be found by meaning
(route step 2, ADR 0037).

A small open model, bge-small-en-v1.5 (BAAI, MIT; the 34 MB 8-bit ONNX build),
run on the hub's CPU with onnxruntime and tokenizers -- both already there for
NOVA's voice and hearing, so nothing new is installed. Two files in
models/embed/, fetched once by `nova-hub update` and checked against their
checksums. Measured on a laptop CPU: 30 ms for ten sentences, 4-8 ms a
question. Nothing leaves the hub.

Not available (files missing, or on the laptop where no model is wanted):
`available()` is False and the caller falls back to matching words.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from nova.log import get_logger

_log = get_logger("memory.embed")

MODEL_FILE = "model_quantized.onnx"
TOKENIZER_FILE = "tokenizer.json"
DIM = 384
MAX_TOKENS = 256
#: the model's own instruction for short questions looking for longer passages
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder:
    def __init__(self, model_dir: Path) -> None:
        self.dir = Path(model_dir)
        self._lock = threading.Lock()
        self._session: Any = None
        self._tok: Any = None
        self._failed = False

    def available(self) -> bool:
        return (not self._failed and (self.dir / MODEL_FILE).is_file() and (self.dir / TOKENIZER_FILE).is_file())

    def _load(self) -> bool:
        if self._session is not None:
            return True
        if not self.available():
            return False
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer

            tok = Tokenizer.from_file(str(self.dir / TOKENIZER_FILE))
            tok.enable_truncation(MAX_TOKENS)
            tok.enable_padding()
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 2          # the hub is also listening and speaking
            self._session = ort.InferenceSession(str(self.dir / MODEL_FILE), opts, providers=["CPUExecutionProvider"])
            self._tok = tok
            self._names = {i.name for i in self._session.get_inputs()}
            return True
        except Exception as exc:  # noqa: BLE001 -- memory still works by words
            self._failed = True
            _log.warning("Finding memories by meaning is off (%s)", type(exc).__name__)
            return False

    def embed(self, texts: list[str], *, query: bool = False) -> Any:
        """One unit-length row per text (float32, DIM wide), or None if unavailable."""
        import numpy as np

        if not texts:
            return np.zeros((0, DIM), dtype=np.float32)
        with self._lock:
            if not self._load():
                return None
            enc = self._tok.encode_batch([(QUERY_PREFIX + t) if query else t for t in texts])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64)}
            if "token_type_ids" in self._names:
                feed["token_type_ids"] = np.zeros_like(ids)
            out = self._session.run(None, feed)[0][:, 0]
        norm = np.linalg.norm(out, axis=1, keepdims=True)
        return (out / np.where(norm == 0, 1, norm)).astype(np.float32)
