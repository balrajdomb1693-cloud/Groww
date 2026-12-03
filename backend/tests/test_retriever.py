"""Phase 4 tests — retrieval scoring, filtering, rerank, and thresholding.

These tests use an in-memory fake Chroma collection and a deterministic fake
encoder, so they run fast and never depend on the real demo index or the
downloaded MiniLM weights.
"""

from __future__ import annotations

import numpy as np
import pytest

from config import ALLOWLIST, EMBED_DIM, SETTINGS
from ingest.schema import Chunk, Hit
from rag import retriever


# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #
class FakeEncoder:
    """Deterministic stand-in for SentenceTransformer."""

    def __init__(self) -> None:
        self.calls = 0

    def get_sentence_embedding_dimension(self) -> int:
        return EMBED_DIM

    def encode(self, texts, **_kwargs) -> np.ndarray:
        self.calls += 1
        rows = []
        for text in texts:
            seed = sum(ord(character) for character in text) % (2**32)
            rng = np.random.default_rng(seed)
            rows.append(rng.standard_normal(EMBED_DIM).astype(np.float32))
        return np.asarray(rows, dtype=np.float32)


class FakeCollection:
    """Minimal Chroma collection supporting ``query`` and a metadata filter."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.calls: list[dict] = []

    def query(
        self,
        *,
        query_embeddings,
        n_results,
        include=None,
        where=None,
    ) -> dict:
        self.calls.append(
            {
                "query_embeddings": query_embeddings,
                "n_results": n_results,
                "include": include,
                "where": where,
            }
        )
        rows = [
            row
            for row in self.rows
            if not where
            or all(row["metadata"].get(key) == value for key, value in where.items())
        ]
        rows = sorted(rows, key=lambda row: row["distance"])[:n_results]
        return {
            "ids": [[row["id"] for row in rows]],
            "documents": [[row["document"] for row in rows]],
            "metadatas": [[row["metadata"] for row in rows]],
            "distances": [[row["distance"] for row in rows]],
        }


def make_row(
    *,
    row_id: str,
    section: str,
    distance: float,
    scheme: str | None = "flexi_cap",
    text: str = "A fact about the fund.",
) -> dict:
    url = ALLOWLIST["amc"] if scheme is None else ALLOWLIST[scheme]
    metadata = {
        "url": url,
        "page_title": "HDFC Fund page",
        "section": section,
        "last_updated": "2026-12-01",
    }
    if scheme is not None:
        metadata["scheme_name"] = scheme
    return {
        "id": row_id,
        "document": text,
        "metadata": metadata,
        "distance": distance,
    }


def make_hit(section: str, score: float, scheme: str | None = "flexi_cap") -> Hit:
    url = ALLOWLIST["amc"] if scheme is None else ALLOWLIST[scheme]
    chunk = Chunk(
        chunk_id=f"{section}-{score}",
        url=url,
        page_title="HDFC Fund page",
        scheme_name=scheme,
        section=section,  # type: ignore[arg-type]
        text="A fact about the fund.",
        last_updated="2026-12-01",
    )
    return Hit(chunk=chunk, score=score)


# --------------------------------------------------------------------------- #
# Intent and scheme heuristics
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What is the expense ratio?", "expense_ratio"),
        ("What exit load applies?", "exit_load"),
        ("Minimum SIP amount?", "minimum_investment"),
        ("What is the ELSS lock-in?", "lock_in"),
        ("Show the riskometer", "riskometer"),
        ("What is the benchmark index?", "benchmark"),
        ("Who is the fund manager?", "fund_manager"),
        ("What is the AUM?", "aum"),
        ("How to download a capital gains statement?", "statement_help"),
        ("How to invest in HDFC Mutual Fund?", "how_to_invest"),
        ("Tell me about the AMC", "amc_details"),
        ("Tell me a joke", "other"),
    ],
)
def test_detect_intent(question: str, expected: str) -> None:
    assert retriever.detect_intent(question) == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("HDFC Large Cap expense ratio", "large_cap"),
        ("HDFC Flexi Cap exit load", "flexi_cap"),
        ("ELSS lock-in", "elss"),
        ("HDFC Tax Saver lock-in", "elss"),
        ("HDFC Mid Cap minimum SIP", "mid_cap"),
        ("Expense ratio of the fund", None),
    ],
)
def test_resolve_scheme(question: str, expected: str | None) -> None:
    assert retriever.resolve_scheme(question) == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Expense ratio of HDFC Small Cap Fund?", True),
        ("Exit load of Axis Bluechip Fund?", True),
        ("Expense ratio of SBI Small Cap Fund?", True),
        ("How to download my statement?", False),
        ("What is the quantity of units?", False),  # 'quant' must not match
        ("Expense ratio of HDFC Flexi Cap?", False),
    ],
)
def test_mentions_unknown_scheme(question: str, expected: bool) -> None:
    assert retriever.mentions_unknown_scheme(question) is expected


# --------------------------------------------------------------------------- #
# Search / rerank / threshold
# --------------------------------------------------------------------------- #
def test_search_converts_distance_to_score_and_sorts() -> None:
    collection = FakeCollection(
        [
            make_row(row_id="far", section="expense_ratio", distance=0.30),
            make_row(row_id="near", section="exit_load", distance=0.05),
        ]
    )
    hits = retriever.search([0.0] * EMBED_DIM, collection=collection)

    assert [hit.chunk.chunk_id for hit in hits] == ["near", "far"]
    assert hits[0].score == pytest.approx(0.95)
    assert hits[1].score == pytest.approx(0.70)
    assert collection.calls[0]["include"] == [
        "documents",
        "metadatas",
        "distances",
    ]


def test_search_clamps_scores_to_unit_interval() -> None:
    collection = FakeCollection(
        [
            make_row(row_id="negative", section="aum", distance=-0.5),
            make_row(row_id="over", section="aum", distance=3.0),
        ]
    )
    hits = retriever.search([0.0] * EMBED_DIM, collection=collection)

    assert hits[0].score == 1.0
    assert hits[1].score == 0.0


def test_search_passes_top_k_and_where() -> None:
    collection = FakeCollection([])
    retriever.search(
        [0.0] * EMBED_DIM,
        top_k=2,
        where={"scheme_name": "elss"},
        collection=collection,
    )
    call = collection.calls[0]
    assert call["n_results"] == 2
    assert call["where"] == {"scheme_name": "elss"}


def test_rerank_boosts_matching_section() -> None:
    hits = [make_hit("expense_ratio", 0.80), make_hit("exit_load", 0.74)]
    ranked = retriever.rerank(hits, "exit_load")
    assert [hit.chunk.section for hit in ranked] == ["exit_load", "expense_ratio"]
    # original list is untouched
    assert [hit.chunk.section for hit in hits] == ["expense_ratio", "exit_load"]


def test_rerank_without_intent_preserves_order() -> None:
    hits = [make_hit("expense_ratio", 0.80), make_hit("exit_load", 0.74)]
    assert retriever.rerank(hits, None) == hits
    assert retriever.rerank(hits, "other") == hits


def test_apply_threshold_uses_default_and_override() -> None:
    hits = [make_hit("aum", 0.90), make_hit("aum", 0.35), make_hit("aum", 0.10)]
    assert [hit.score for hit in retriever.apply_threshold(hits)] == [0.90, 0.35]
    assert [hit.score for hit in retriever.apply_threshold(hits, 0.50)] == [0.90]
    assert retriever.apply_threshold(hits, 0.0) == hits


# --------------------------------------------------------------------------- #
# High-level retrieve
# --------------------------------------------------------------------------- #
def test_retrieve_filters_by_named_scheme() -> None:
    collection = FakeCollection(
        [
            make_row(
                row_id="flexi",
                section="exit_load",
                distance=0.05,
                scheme="flexi_cap",
            ),
            make_row(
                row_id="elss",
                section="exit_load",
                distance=0.10,
                scheme="elss",
            ),
        ]
    )
    hits = retriever.retrieve(
        "What is the exit load of HDFC ELSS?",
        collection=collection,
        model=FakeEncoder(),
    )
    assert [hit.chunk.scheme_name for hit in hits] == ["elss"]
    assert collection.calls[0]["where"] == {"scheme_name": "elss"}


def test_retrieve_without_named_scheme_does_not_filter() -> None:
    collection = FakeCollection(
        [
            make_row(row_id="flexi", section="expense_ratio", distance=0.10),
            make_row(
                row_id="elss",
                section="expense_ratio",
                distance=0.20,
                scheme="elss",
            ),
        ]
    )
    retriever.retrieve(
        "What is the expense ratio?",
        collection=collection,
        model=FakeEncoder(),
    )
    assert collection.calls[0]["where"] is None


def test_retrieve_reranks_toward_intent() -> None:
    collection = FakeCollection(
        [
            make_row(row_id="expense", section="expense_ratio", distance=0.20),
            make_row(row_id="exit", section="exit_load", distance=0.22),
        ]
    )
    hits = retriever.retrieve(
        "What is the exit load?",
        collection=collection,
        model=FakeEncoder(),
    )
    assert hits[0].chunk.section == "exit_load"


def test_retrieve_drops_hits_below_threshold() -> None:
    collection = FakeCollection(
        [make_row(row_id="weak", section="aum", distance=0.75)]
    )
    hits = retriever.retrieve(
        "What is the AUM?",
        collection=collection,
        model=FakeEncoder(),
    )
    assert hits == []


def test_retrieve_fails_closed_for_unknown_fund_without_querying() -> None:
    collection = FakeCollection(
        [make_row(row_id="noise", section="expense_ratio", distance=0.05)]
    )
    encoder = FakeEncoder()
    hits = retriever.retrieve(
        "Expense ratio of HDFC Small Cap Fund?",
        collection=collection,
        model=encoder,
    )
    assert hits == []
    assert collection.calls == []
    assert encoder.calls == 0


def test_retrieve_fails_closed_for_other_amc() -> None:
    collection = FakeCollection(
        [make_row(row_id="noise", section="expense_ratio", distance=0.05)]
    )
    assert (
        retriever.retrieve(
            "Expense ratio of Axis Bluechip Fund?",
            collection=collection,
            model=FakeEncoder(),
        )
        == []
    )
    assert collection.calls == []


def test_retrieve_empty_question_is_a_no_op() -> None:
    collection = FakeCollection([])
    encoder = FakeEncoder()
    assert retriever.retrieve("   ", collection=collection, model=encoder) == []
    assert collection.calls == []
    assert encoder.calls == 0


def test_retrieve_returns_hits_with_citation_metadata() -> None:
    collection = FakeCollection(
        [
            make_row(
                row_id="flexi-expense",
                section="expense_ratio",
                distance=0.10,
                scheme="flexi_cap",
            )
        ]
    )
    hits = retriever.retrieve(
        "Expense ratio of HDFC Flexi Cap?",
        collection=collection,
        model=FakeEncoder(),
    )
    assert len(hits) == 1
    hit = hits[0]
    assert hit.chunk.url == ALLOWLIST["flexi_cap"]
    assert hit.chunk.last_updated == "2026-12-01"
    assert hit.score >= SETTINGS.min_score
