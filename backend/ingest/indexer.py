"""Stage 3b — Indexing.

Persists chunk vectors into the persistent ChromaDB collection
``hdfc_mf_faq`` (cosine distance) and writes ``data/index_meta.json``, the
single source of truth for the ``Last updated from sources:`` line.

Indexing is idempotent: the same chunk set produces the same collection count.
IDs that disappeared from the current chunk set are deleted so stale chunks can
never surface as phantom citations.

Usage (from ``backend/``):
    python -m ingest.indexer            # index chunks.jsonl using cached vectors
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from config import ALLOWLIST, CHROMA_DIR, EMBED_DIM, META_PATH, SETTINGS
from ingest.schema import Chunk

UPSERT_BATCH = 128


class IndexError(RuntimeError):
    """Raised when ChromaDB is unavailable or inputs are inconsistent."""


# --------------------------------------------------------------------------- #
# Chroma client / collection
# --------------------------------------------------------------------------- #
def get_client(path: Path | None = None):
    """Open the on-disk Chroma client (telemetry disabled)."""
    try:
        import chromadb
        from chromadb.config import Settings as ChromaSettings
    except ImportError as exc:  # pragma: no cover - only before deps install
        raise IndexError(
            "chromadb is not installed; run `pip install -r requirements.txt`"
        ) from exc

    return chromadb.PersistentClient(
        path=str(path or CHROMA_DIR),
        settings=ChromaSettings(anonymized_telemetry=False),
    )


def get_collection(client=None, name: str | None = None):
    client = client or get_client()
    name = name or SETTINGS.collection
    try:
        # Chroma >= 1.0 collection configuration.
        return client.get_or_create_collection(
            name=name,
            configuration={"hnsw": {"space": "cosine"}},
        )
    except TypeError:  # pragma: no cover - chromadb < 1.0 fallback
        return client.get_or_create_collection(
            name=name,
            metadata={"hnsw:space": "cosine"},
        )


def reset_collection(client=None, name: str | None = None) -> bool:
    """Drop the collection if it exists. Returns True when something was removed."""
    client = client or get_client()
    try:
        client.delete_collection(name or SETTINGS.collection)
    except Exception:  # chroma raises when the collection is absent
        return False
    return True


# --------------------------------------------------------------------------- #
# Indexing
# --------------------------------------------------------------------------- #
def index_chunks(
    chunks: list[Chunk],
    vectors: np.ndarray,
    collection=None,
) -> dict[str, int]:
    """Upsert all chunks and delete IDs that are no longer present."""
    if len(chunks) != len(vectors):
        raise IndexError(f"{len(chunks)} chunks but {len(vectors)} vectors")
    if vectors.ndim != 2 or vectors.shape[1] != EMBED_DIM:
        raise IndexError(f"Expected vectors shaped (N, {EMBED_DIM}), got {vectors.shape}")

    ids = [chunk.chunk_id for chunk in chunks]
    if len(ids) != len(set(ids)):
        raise IndexError("Duplicate chunk ids in input")

    collection = collection or get_collection()
    existing = set(collection.get()["ids"])
    stale = sorted(existing - set(ids))
    if stale:
        collection.delete(ids=stale)

    for start in range(0, len(chunks), UPSERT_BATCH):
        batch = chunks[start : start + UPSERT_BATCH]
        batch_vectors = np.asarray(
            vectors[start : start + UPSERT_BATCH], dtype=np.float32
        )
        collection.upsert(
            ids=[chunk.chunk_id for chunk in batch],
            embeddings=batch_vectors.tolist(),
            documents=[chunk.text for chunk in batch],
            metadatas=[chunk.to_metadata() for chunk in batch],
        )

    return {
        "upserted": len(chunks),
        "deleted": len(stale),
        "count": int(collection.count()),
    }


# --------------------------------------------------------------------------- #
# index_meta.json
# --------------------------------------------------------------------------- #
def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def build_meta(
    chunks: list[Chunk],
    *,
    embedding_dim: int = EMBED_DIM,
    built_at: str | None = None,
) -> dict[str, Any]:
    dates: dict[str, str] = {}
    for chunk in chunks:
        if chunk.last_updated:
            dates.setdefault(chunk.url, chunk.last_updated)
    return {
        "built_at": built_at or _now_iso(),
        "model": SETTINGS.embed_model,
        "revision": SETTINGS.embed_revision,
        "collection": SETTINGS.collection,
        "embedding_dim": embedding_dim,
        "chunk_count": len(chunks),
        "urls": list(ALLOWLIST.values()),
        "last_updated": {url: dates.get(url, "") for url in ALLOWLIST.values()},
    }


def write_meta(
    chunks: list[Chunk],
    *,
    embedding_dim: int = EMBED_DIM,
    path: Path | None = None,
    built_at: str | None = None,
) -> dict[str, Any]:
    """Atomically write the metadata file and return the payload."""
    target = path or META_PATH
    meta = build_meta(chunks, embedding_dim=embedding_dim, built_at=built_at)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(target)
    return meta


def read_meta(path: Path | None = None) -> dict[str, Any]:
    target = path or META_PATH
    if not target.exists():
        return {}
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def last_updated_for(url: str, meta: dict[str, Any] | None = None) -> str:
    """Date to show for a citation URL (FR-06)."""
    payload = meta if meta is not None else read_meta()
    dates = payload.get("last_updated") or {}
    if isinstance(dates, dict):
        return str(dates.get(url, ""))
    urls = payload.get("urls") or []
    if isinstance(dates, list) and url in urls:
        index = urls.index(url)
        if index < len(dates):
            return str(dates[index])
    return ""


# --------------------------------------------------------------------------- #
# CLI — index data/chunks/chunks.jsonl using cached vectors
# --------------------------------------------------------------------------- #
def main() -> int:
    from config import CHUNKS_DIR

    chunks_path = CHUNKS_DIR / "chunks.jsonl"
    if not chunks_path.exists():
        print(f"[fail] {chunks_path} missing; run `python -m ingest.chunker` first")
        return 1

    chunks: list[Chunk] = []
    with chunks_path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                chunks.append(Chunk(**json.loads(line)))

    from ingest import embedder

    vectors, stats = embedder.embed_chunks(chunks)
    result = index_chunks(chunks, vectors)
    meta = write_meta(chunks, embedding_dim=vectors.shape[1])
    print(f"chunks:  {len(chunks)}")
    print(f"vectors: {stats.summary()}")
    print(f"index:   upserted {result['upserted']}, deleted {result['deleted']}, "
          f"count {result['count']}")
    print(f"meta:    {meta['built_at']}  {META_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
