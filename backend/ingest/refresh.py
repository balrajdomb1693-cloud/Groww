"""Stage 3 orchestrator — rebuild the whole index in one command.

    load -> parse -> chunk -> embed -> index -> index_meta.json

The demo can run this file to prove the offline pipeline end-to-end. It is
idempotent: a second run reuses cached HTML, cached vectors, and upserts the
same IDs, so the reported counts do not change.

Usage (from ``backend/``):
    python -m ingest.refresh                 # normal rebuild (uses caches)
    python -m ingest.refresh --force         # refetch all raw HTML first
    python -m ingest.refresh --rebuild       # drop vectors + collection, then rebuild
    python -m ingest.refresh --size 500 --overlap 0.15
"""

from __future__ import annotations

import argparse
import time

from config import ALLOWLIST, CHUNKS_DIR, EMBEDDINGS_DIR, META_PATH
from ingest import chunker, embedder, indexer, loader, parser


def clear_embedding_cache(cache_dir=EMBEDDINGS_DIR) -> int:
    removed = 0
    if cache_dir.exists():
        for path in cache_dir.glob("*.npy"):
            path.unlink()
            removed += 1
    return removed


def refresh(
    *,
    force: bool = False,
    rebuild: bool = False,
    size: int | None = None,
    overlap: float | None = None,
) -> int:
    started = time.perf_counter()

    if rebuild:
        removed = clear_embedding_cache()
        dropped = indexer.reset_collection()
        print(
            f"[rebuild] dropped collection={dropped}, "
            f"cleared {removed} cached vectors"
        )

    pages = loader.load_all(force=force)
    if len(pages) != len(ALLOWLIST):
        print(f"[fail] loaded {len(pages)}/{len(ALLOWLIST)} pages")
        return 1

    docs = parser.parse_all(pages)
    if len(docs) != len(ALLOWLIST):
        print(f"[fail] parsed {len(docs)}/{len(ALLOWLIST)} pages")
        return 1

    fetched = {page.url: page.fetched_at for page in pages}
    chunks = chunker.chunk_all(docs, fetched, size=size, overlap=overlap)
    if not chunks:
        print("[fail] no chunks produced")
        return 1
    chunker.write_outputs(chunks)
    print(f"[chunk] {len(chunks)} chunks -> {CHUNKS_DIR / 'chunks.jsonl'}")

    vectors, stats = embedder.embed_chunks(chunks)
    print(f"[embed] shape={vectors.shape} {stats.summary()} in {stats.seconds:.2f}s")

    result = indexer.index_chunks(chunks, vectors)
    print(
        f"[index] upserted {result['upserted']}, deleted {result['deleted']}, "
        f"collection count {result['count']}"
    )

    meta = indexer.write_meta(chunks, embedding_dim=vectors.shape[1])
    print(f"[meta]  built_at={meta['built_at']} -> {META_PATH}")
    print(f"[done]  {len(chunks)} chunks in {time.perf_counter() - started:.2f}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    arg_parser = argparse.ArgumentParser(
        description="Rebuild the HDFC MF index: load, parse, chunk, embed, index."
    )
    arg_parser.add_argument(
        "--force", action="store_true", help="Refetch raw HTML instead of using cache"
    )
    arg_parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Drop the Chroma collection and embedding cache before rebuilding",
    )
    arg_parser.add_argument("--size", type=int, required=False, help="Chunk size in words")
    arg_parser.add_argument(
        "--overlap", type=float, required=False, help="Chunk overlap fraction (0-0.5)"
    )
    args = arg_parser.parse_args(argv)
    return refresh(
        force=args.force,
        rebuild=args.rebuild,
        size=args.size,
        overlap=args.overlap,
    )


if __name__ == "__main__":
    raise SystemExit(main())
