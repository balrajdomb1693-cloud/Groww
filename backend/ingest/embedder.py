"""Stage 3a — Embedding.

Loads ``all-MiniLM-L6-v2`` once per process and turns chunks into
L2-normalised 384-dim vectors. Vectors are cached per chunk under
``backend/data/embeddings/<sha1>.npy`` so a second run only embeds text that
is new or has changed.

The cache key includes the model id **and** revision: switching models
invalidates the cache instead of silently mixing vector spaces.

Usage (from ``backend/``):
    python -m ingest.embedder            # embed chunks.jsonl, show stats
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from config import CHUNKS_DIR, EMBED_BATCH_SIZE, EMBED_DIM, EMBEDDINGS_DIR, SETTINGS
from ingest.schema import Chunk


class EmbedError(RuntimeError):
    """Raised when the embedding model or its output is unusable."""


@dataclass
class EmbedStats:
    """Counters used for the Phase-3 demo log line."""

    total: int = 0
    embedded: int = 0
    cached: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        return f"embedded {self.embedded} new / {self.cached} cached"


# --------------------------------------------------------------------------- #
# Model + cache
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=1)
def get_model():
    """Load the pinned sentence-transformer exactly once per process."""
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:  # pragma: no cover - only before deps install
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


def cache_key(text: str) -> str:
    """sha1 over model + revision + text, so model changes invalidate the cache."""
    raw = f"{SETTINGS.embed_model}|{SETTINGS.embed_revision}|{text}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def cache_path(text: str, cache_dir: Path | None = None) -> Path:
    return (cache_dir or EMBEDDINGS_DIR) / f"{cache_key(text)}.npy"


def _normalise(vectors: np.ndarray) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def _load_cached(path: Path) -> np.ndarray | None:
    """Return a valid cached unit vector, or None when missing/corrupt/stale."""
    try:
        vector = np.load(path)
    except (OSError, ValueError, EOFError):
        return None
    if vector.shape != (EMBED_DIM,) or not np.all(np.isfinite(vector)):
        return None
    norm = float(np.linalg.norm(vector))
    if not 0.99 <= norm <= 1.01:
        return None
    return vector.astype(np.float32)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def embed_chunks(
    chunks: list[Chunk],
    *,
    cache_dir: Path | None = None,
    model=None,
    batch_size: int = EMBED_BATCH_SIZE,
) -> tuple[np.ndarray, EmbedStats]:
    """Embed chunks in order, reusing cached vectors.

    Returns ``(vectors, stats)`` where ``vectors`` has shape ``(len(chunks), 384)``
    and every row is L2-normalised.
    """
    started = time.perf_counter()
    out_dir = cache_dir or EMBEDDINGS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    vectors = np.zeros((len(chunks), EMBED_DIM), dtype=np.float32)
    pending: list[tuple[int, str, Path]] = []
    stats = EmbedStats(total=len(chunks))

    for index, chunk in enumerate(chunks):
        path = cache_path(chunk.text, out_dir)
        cached = _load_cached(path)
        if cached is not None:
            vectors[index] = cached
            stats.cached += 1
        else:
            pending.append((index, chunk.text, path))

    if pending:
        encoder = model or get_model()
        texts = [text for _, text, _ in pending]
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            encoded = encoder.encode(
                batch,
                batch_size=batch_size,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            encoded = _normalise(np.asarray(encoded))
            if encoded.shape != (len(batch), EMBED_DIM):
                raise EmbedError(
                    f"Encoder returned {encoded.shape}, expected "
                    f"({len(batch)}, {EMBED_DIM})"
                )
            for offset, vector in enumerate(encoded):
                index, _, path = pending[start + offset]
                vectors[index] = vector
                np.save(path, vector.astype(np.float32))

        stats.embedded = len(pending)

    stats.seconds = time.perf_counter() - started
    return vectors, stats


# --------------------------------------------------------------------------- #
# CLI — embeds data/chunks/chunks.jsonl (demo of the stage in isolation)
# --------------------------------------------------------------------------- #
def _read_chunks(path: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            chunks.append(Chunk(**record))
    return chunks


def main() -> int:
    path = CHUNKS_DIR / "chunks.jsonl"
    if not path.exists():
        print(f"[fail] {path} missing; run `python -m ingest.chunker` first")
        return 1
    chunks = _read_chunks(path)
    vectors, stats = embed_chunks(chunks)
    print(f"chunks: {stats.total}")
    print(f"shape:  {vectors.shape}")
    print(f"norm:   {float(np.linalg.norm(vectors[0])):.4f} (first vector)")
    print(f"{stats.summary()} in {stats.seconds:.2f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
