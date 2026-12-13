"""Stage 4 — Retrieval.

Queries the vector store (persistent Chroma collection by default, or the
slim in-memory NumPy index when ``STORE_BACKEND=numpy``), applies optional
scheme filters and intent reranking, then drops hits below
``SETTINGS.min_score``.

The high-level ``retrieve`` function takes a plain question and returns
``list[Hit]``. Lower-level helpers are exposed so the API and tests can
compose them differently.

Usage (from ``backend/``):
    python -m rag.retriever "What is the expense ratio of HDFC Flexi Cap?"
    python -m rag.retriever "ELSS lock-in" --scheme elss --explain
"""

from __future__ import annotations

import argparse
from typing import Any

from config import CHROMA_DIR, SCHEME_SLUGS, SETTINGS, resolve_store_backend
from ingest.schema import Chunk, Hit
from rag import embedder
from rag.guards import mentions_unknown_scheme, resolve_scheme

RERANK_BOOST = 0.08

_INTENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("expense_ratio", ("expense ratio", "expense", "total expense")),
    ("exit_load", ("exit load", "exit-load", "redemption charge")),
    ("minimum_investment", ("minimum sip", "min sip", "sip amount", "minimum investment", "minimum lump", "lumpsum")),
    ("lock_in", ("lock-in", "lock in", "lockin", "tax saver lock")),
    ("riskometer", ("riskometer", "risk level", "risk rating", "how risky")),
    ("benchmark", ("benchmark", "index benchmark")),
    ("fund_manager", ("fund manager", "who manages", "managed by")),
    ("aum", ("aum", "fund size", "assets under management")),
    ("statement_help", ("statement", "capital gain", "capital gains", "download", "tax document")),
    ("how_to_invest", ("how to invest", "invest in hdfc", "buy hdfc mf")),
    ("amc_details", ("amc", "asset management company", "fund house")),
)


# --------------------------------------------------------------------------- #
# Lightweight intent heuristic (scheme resolution lives in rag.guards)
# --------------------------------------------------------------------------- #
def detect_intent(question: str) -> str:
    q = " ".join(question.lower().split())
    for intent, keywords in _INTENT_KEYWORDS:
        if any(keyword in q for keyword in keywords):
            return intent
    return "other"


# --------------------------------------------------------------------------- #
# Retrieval primitives
# --------------------------------------------------------------------------- #
def store_backend() -> str:
    """Active vector store: ``"chroma"`` or ``"numpy"``."""
    return resolve_store_backend()


def _get_collection(collection=None):
    if collection is not None:
        return collection
    if store_backend() == "numpy":
        from rag.memory_store import open_memory_collection

        return open_memory_collection()
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    client = chromadb.PersistentClient(
        path=str(CHROMA_DIR),
        settings=ChromaSettings(anonymized_telemetry=False),
    )
    try:
        return client.get_collection(name=SETTINGS.collection)
    except Exception as exc:  # missing collection is an actionable setup error
        raise RuntimeError(
            f"Collection '{SETTINGS.collection}' not found; run "
            "`python -m ingest.refresh` first"
        ) from exc


def open_collection(collection=None):
    """Public handle for warm-up: open (or pass through) the vector store.

    The API stores the returned handle in ``app.state`` so each request reuses
    the same client instead of reopening it.
    """
    return _get_collection(collection)


def search(
    query_vector: list[float],
    *,
    top_k: int | None = None,
    where: dict[str, Any] | None = None,
    collection=None,
) -> list[Hit]:
    """Low-level Chroma query returning scored hits (no rerank, no threshold)."""
    k = top_k or SETTINGS.top_k
    collection = _get_collection(collection)
    kwargs: dict[str, Any] = {
        "query_embeddings": [query_vector],
        "n_results": k,
        "include": ["documents", "metadatas", "distances"],
    }
    if where:
        kwargs["where"] = where
    result = collection.query(**kwargs)

    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    ids = (result.get("ids") or [[]])[0]

    hits: list[Hit] = []
    for doc, meta, distance, chunk_id in zip(documents, metadatas, distances, ids):
        score = 1.0 - float(distance)
        # cosine distance should be in [0, 2]; clamp for safety
        score = max(0.0, min(1.0, score))
        chunk = Chunk.from_metadata(doc, meta or {}, chunk_id=str(chunk_id))
        hits.append(Hit(chunk=chunk, score=score))
    hits.sort(key=lambda hit: hit.sort_key())
    return hits


def rerank(hits: list[Hit], intent: str | None) -> list[Hit]:
    """Boost hits whose section matches the detected intent; stable sort."""
    if not intent or intent == "other":
        return list(hits)
    ranked = list(enumerate(hits))
    ranked.sort(
        key=lambda pair: (
            -(pair[1].score + (RERANK_BOOST if pair[1].chunk.section == intent else 0.0)),
            pair[0],
        )
    )
    return [hit for _, hit in ranked]


def apply_threshold(
    hits: list[Hit], min_score: float | None = None
) -> list[Hit]:
    threshold = SETTINGS.min_score if min_score is None else min_score
    return [hit for hit in hits if hit.score >= threshold]


# --------------------------------------------------------------------------- #
# High-level API
# --------------------------------------------------------------------------- #
def retrieve(
    question: str,
    *,
    scheme: str | None = None,
    intent: str | None = None,
    top_k: int | None = None,
    min_score: float | None = None,
    collection=None,
    model=None,
) -> list[Hit]:
    """End-to-end retrieval for a user question."""
    question = " ".join((question or "").split())
    if not question:
        return []

    resolved_scheme = scheme if scheme is not None else resolve_scheme(question)
    resolved_intent = intent if intent is not None else detect_intent(question)

    # A question naming a scheme outside our corpus should not fall back to
    # unrelated HDFC chunks. The threshold below also catches low-similarity
    # noise, but this makes the "not indexed" case explicit.
    if resolved_scheme is None and mentions_unknown_scheme(question):
        return []

    vector = embedder.embed_query(question, model=model)
    where = {"scheme_name": resolved_scheme} if resolved_scheme else None
    hits = search(vector, top_k=top_k, where=where, collection=collection)
    hits = rerank(hits, resolved_intent)
    return apply_threshold(hits, min_score=min_score)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _format_table(hits: list[Hit], *, intent: str, scheme: str | None) -> str:
    lines = [
        f"intent={intent} scheme={scheme or '-'} hits={len(hits)}",
        "",
        f"{'rank':<5} {'score':>7} {'section':<20} {'scheme':<10} title",
        "-" * 92,
    ]
    for index, hit in enumerate(hits, start=1):
        scheme_name = hit.chunk.scheme_name or "amc"
        lines.append(
            f"{index:<5} {hit.score:>7.4f} {hit.chunk.section:<20} "
            f"{scheme_name:<10} {hit.chunk.page_title[:38]}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Retrieve HDFC MF FAQ chunks.")
    parser.add_argument("question", help="Natural-language question")
    parser.add_argument("--top-k", type=int, default=SETTINGS.top_k)
    parser.add_argument("--scheme", choices=sorted(SCHEME_SLUGS), default=None)
    parser.add_argument("--intent", default=None)
    parser.add_argument("--min-score", type=float, default=SETTINGS.min_score)
    parser.add_argument("--explain", action="store_true", help="Show chunk previews")
    args = parser.parse_args(argv)

    intent = args.intent or detect_intent(args.question)
    scheme = args.scheme if args.scheme is not None else resolve_scheme(args.question)
    hits = retrieve(
        args.question,
        scheme=args.scheme,
        intent=args.intent,
        top_k=args.top_k,
        min_score=args.min_score,
    )
    print(_format_table(hits, intent=intent, scheme=scheme))
    if args.explain:
        for index, hit in enumerate(hits, start=1):
            print()
            print(f"[{index}] {hit.chunk.url}")
            preview = " ".join(hit.chunk.text.split())
            print(preview[:320] + ("..." if len(preview) > 320 else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
