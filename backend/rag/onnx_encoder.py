"""ONNX Runtime MiniLM encoder (slim deployment profile).

This is a drop-in replacement for the ``encode`` part of
``sentence_transformers.SentenceTransformer`` for the pinned
``all-MiniLM-L6-v2`` model: WordPiece tokenisation, mean pooling over the
attention mask, then L2 normalisation.

It exists so the container fits a 512 MB free hosting instance: torch alone
maps roughly 300 MB of shared libraries, while ``onnxruntime`` plus the 88 MB
fp32 graph stays well under half of that.

The vectors are numerically equivalent (within float32 noise) to the torch
encoder, so retrieval scores and thresholds keep the same meaning. The
comparison is covered by ``tests/test_slim_backends.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np

from config import EMBED_DIM


class OnnxEncoderError(RuntimeError):
    """Raised when the ONNX encoder cannot be loaded or used."""


class OnnxEncoder:
    """Sentence-transformer compatible encoder backed by ONNX Runtime."""

    def __init__(
        self,
        model_path: str | Path,
        tokenizer_path: str | Path,
        *,
        max_length: int = 256,
        threads: int = 1,
    ) -> None:
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:  # pragma: no cover - depends on the profile
            raise OnnxEncoderError(
                "onnxruntime and tokenizers are required for EMBED_BACKEND=onnx"
            ) from exc

        model_file = Path(model_path)
        tokenizer_file = Path(tokenizer_path)
        if not model_file.exists():
            raise OnnxEncoderError(f"ONNX model not found: {model_file}")
        if not tokenizer_file.exists():
            raise OnnxEncoderError(f"Tokenizer not found: {tokenizer_file}")

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, threads)
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.log_severity_level = 3

        self._session = ort.InferenceSession(
            str(model_file),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        self._input_names = {item.name for item in self._session.get_inputs()}
        for required in ("input_ids", "attention_mask"):
            if required not in self._input_names:
                raise OnnxEncoderError(
                    f"ONNX graph is missing the {required!r} input"
                )

        self._tokenizer = Tokenizer.from_file(str(tokenizer_file))
        self._tokenizer.enable_truncation(max_length=max_length)
        self._tokenizer.enable_padding(pad_id=0, pad_token="[PAD]", pad_type_id=0)
        self._dim = EMBED_DIM

    # -- SentenceTransformer surface ---------------------------------------- #
    def get_sentence_embedding_dimension(self) -> int:
        return self._dim

    def encode(
        self,
        sentences: Iterable[str],
        *,
        batch_size: int = 32,
        normalize_embeddings: bool = True,
        convert_to_numpy: bool = True,
        show_progress_bar: bool = False,  # accepted for signature parity
    ) -> np.ndarray:
        texts = [s if isinstance(s, str) else str(s) for s in sentences]
        if not texts:
            return np.zeros((0, self._dim), dtype=np.float32)

        chunks: list[np.ndarray] = []
        for start in range(0, len(texts), max(1, batch_size)):
            batch = texts[start : start + max(1, batch_size)]
            encodings = self._tokenizer.encode_batch(batch)
            input_ids = np.asarray([enc.ids for enc in encodings], dtype=np.int64)
            attention = np.asarray(
                [enc.attention_mask for enc in encodings], dtype=np.int64
            )

            feed: dict[str, np.ndarray] = {
                "input_ids": input_ids,
                "attention_mask": attention,
            }
            if "token_type_ids" in self._input_names:
                feed["token_type_ids"] = np.zeros_like(input_ids)

            hidden = self._session.run(None, feed)[0]
            mask = attention[..., None].astype(np.float32)
            pooled = (np.asarray(hidden, dtype=np.float32) * mask).sum(axis=1)
            counts = np.clip(mask.sum(axis=1), 1e-9, None)
            chunks.append(pooled / counts)

        matrix = np.vstack(chunks).astype(np.float32)
        if matrix.shape[1] != self._dim:
            raise OnnxEncoderError(
                f"Expected {self._dim}-dim output, got {matrix.shape}"
            )
        if normalize_embeddings:
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            matrix = matrix / norms
        return matrix.astype(np.float32)
