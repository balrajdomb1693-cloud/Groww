"""In-memory vector store (slim deployment profile).

The corpus is five pages / 39 chunks, so a 39x384 float32 matrix is 60 KB.
Keeping it in NumPy removes ChromaDB (and its Rust bindings) from the runtime
image, which matters on 512 MB free instances.

``MemoryCollection`` exposes the subset of the Chroma collection API that
``rag.retriever`` and ``api.routes`` use: ``query`` and ``count``. Scores use
the same convention as the Chroma collection (cosine distance = 1 - cosine
similarity), so ``rag.retriever.search`` is unchanged.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from config import CHUNKS_DIR, EMBED_DIM, SETTINGS
from ingest.schema import Chunk


class MemoryStoreError(RuntimeError):
    """Raised when the precomputed matrix or the chunk file is unusable."""


class MemoryCollection:
    """Minimal Chroma-compatible collection backed by a NumPy matrix."""

    def __init__(
        self,
        embeddings_path: str | Path | None = None,
        chunks_path: str | Path | None = None,
    ) -> None:
        vectors_file = Path(embeddings_path or SETTINGS.slim_embeddings_path)
        chunks_file = Path(chunks_path or (CHUNKS_DIR / "chunks.jsonl"))

        if not vectors_file.exists():
            raise MemoryStoreError(
                f"Precomputed embeddings not found: {vectors_file}; "
                "run `python -m ingest.export_slim`"
            )
        if not chunks_file.exists():
            raise MemoryStoreError(
                f"Chunk file not found: {chunks_file}; run `python -m ingest.refresh`"
            )

        matrix = np.load(vectors_file)
        if matrix.ndim != 2 or matrix.shape[1] != EMBED_DIM:
            raise MemoryStoreError(
                f"Embeddings must be (n, {EMBED_DIM}), got {matrix.shape}"
            )
        if not np.all(np.isfinite(matrix)):
            raise MemoryStoreError("Embeddings contain non-finite values")

        chunks: list[Chunk] = []
        with chunks_file.open(encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    chunks.append(Chunk(**json.loads(line)))

        if len(chunks) != matrix.shape[0]:
            raise MemoryStoreError(
                f"{matrix.shape[0]} vectors for {len(chunks)} chunks"
            )

        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        self._vectors = (matrix / norms).astype(np.float32)
        self._chunks = chunks
        self._ids = [chunk.chunk_id for chunk in chunks]

    # -- Chroma surface ----------------------------------------------------- #
    def count(self) -> int:
        return len(self._chunks)

    def query(
        self,
        query_embeddings: Iterable[Iterable[float]],
        *,
        n_results: int = 5,
        include: list[str] | None = None,
        where: dict[str, Any] | None = None,
    ) -> dict[str, list[list[Any]]]:
        rows = np.asarray(list(query_embeddings), dtype=np.float32)
        if rows.ndim == 1:
            rows = rows[None, :]
        if rows.ndim != 2 or rows.shape[1] != EMBED_DIM:
            raise MemoryStoreError(
                f"Query embeddings must be (n, {EMBED_DIM}), got {rows.shape}"
            )

        q = rows[0]
        norm = float(np.linalg.norm(q))
        if norm > 0:
            q = q / norm

        similarities = self._vectors @ q
        order = np.argsort(-similarities, kind="stable")

        allowed = np.ones(len(self._chunks), dtype=bool)
        if where:
            for key, expected in where.items():
                if key == "scheme_name":
                    allowed &= np.asarray(
                        [chunk.scheme_name == expected for chunk in self._chunks],
                        dtype=bool,
                    )
                else:  # pragma: no cover - the retriever only filters by scheme
                    raise MemoryStoreError(f"Unsupported where key: {key}")

        limit = max(0, int(n_results))
        picked = [int(index) for index in order if allowed[index]][:limit]

        documents: list[str] = []
        metadatas: list[dict[str, str]] = []
        distances: list[float] = []
        ids: list[str] = []
        for index in picked:
            chunk = self._chunks[index]
            documents.append(chunk.text)
            metadatas.append(chunk.to_metadata())
            distances.append(float(max(0.0, min(2.0, 1.0 - similarities[index]))))
            ids.append(self._ids[index])

        return {
            "ids": [ids],
            "documents": [documents],
            "metadatas": [metadatas],
            "distances": [distances],
        }


@lru_cache(maxsize=1)
def open_memory_collection() -> MemoryCollection:
    """Load the slim index once per process."""
    return MemoryCollection()
