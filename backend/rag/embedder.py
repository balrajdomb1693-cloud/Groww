"""Query-time embedding (Stage 4).

Uses the same pinned MiniLM model as the offline ingest embedder, but keeps
its own process-local cache so ``rag/*`` does not import ``ingest/*`` internals
(architecture.md §7 rule).
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from config import EMBED_DIM, SETTINGS, resolve_embed_backend


class EmbedError(RuntimeError):
    """Raised when the query embedding model cannot be loaded or used."""


def backend() -> str:
    """Active encoder: ``"torch"`` (sentence-transformers) or ``"onnx"``."""
    return resolve_embed_backend()


@lru_cache(maxsize=1)
def get_model():
    """Load the pinned MiniLM encoder once per process.

    ``EMBED_BACKEND=onnx`` swaps sentence-transformers for an ONNX Runtime copy
    of the same weights, which is what the 512 MB deployment profile uses.
    """
    if backend() == "onnx":
        from rag.onnx_encoder import OnnxEncoder, OnnxEncoderError

        try:
            model = OnnxEncoder(
                SETTINGS.onnx_model_path, SETTINGS.onnx_tokenizer_path
            )
        except OnnxEncoderError as exc:
            raise EmbedError(str(exc)) from exc

        dimension = model.get_sentence_embedding_dimension()
        if dimension != EMBED_DIM:
            raise EmbedError(
                f"Expected a {EMBED_DIM}-dim model, ONNX graph reports {dimension}"
            )
        return model

    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:  # pragma: no cover
        raise EmbedError(
            "sentence-transformers is not installed; "
            "run `pip install -r requirements.txt`"
        ) from exc

    model = SentenceTransformer(
        SETTINGS.embed_model, revision=SETTINGS.embed_revision
    )
    dimension = model.get_sentence_embedding_dimension()
    if dimension != EMBED_DIM:
        raise EmbedError(
            f"Expected a {EMBED_DIM}-dim model, "
            f"{SETTINGS.embed_model} reports {dimension}"
        )
    return model


def embed_query(text: str, *, model=None) -> list[float]:
    """Embed a single query as a normalised 384-dim vector."""
    text = " ".join((text or "").split())
    if not text:
        raise ValueError("query text is empty")

    encoder = model or get_model()
    vector = encoder.encode(
        [text],
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=False,
    )
    matrix = np.asarray(vector, dtype=np.float32)
    if matrix.shape != (1, EMBED_DIM):
        raise EmbedError(
            f"Encoder returned {matrix.shape}, expected (1, {EMBED_DIM})"
        )
    row = matrix[0]
    norm = float(np.linalg.norm(row))
    if not 0.99 <= norm <= 1.01:
        row = row / max(norm, 1e-12)
    return row.astype(np.float32).tolist()
