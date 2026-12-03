"""Phase 2 tests — parser facts and chunking invariants.

These tests use the cached raw HTML from Phase 1. If the cache is absent (e.g.
a clean checkout), they skip rather than hit the network.
"""

from __future__ import annotations

import pytest

from config import ALLOWLIST
from ingest import chunker, loader, parser
from ingest.schema import ParsedDoc, Section


@pytest.fixture(scope="module")
def pages():
    loaded = loader.load_all()
    if len(loaded) != len(ALLOWLIST):
        pytest.skip("raw cache incomplete; run `python -m ingest.loader --force`")
    return loaded


@pytest.fixture(scope="module")
def docs(pages):
    parsed = parser.parse_all(pages)
    assert len(parsed) == len(ALLOWLIST)
    return parsed


@pytest.fixture(scope="module")
def chunks(docs, pages):
    fetched = {page.url: page.fetched_at for page in pages}
    return chunker.chunk_all(docs, fetched)


def _texts(chunks, scheme: str, section: str) -> list[str]:
    return [c.text for c in chunks if c.scheme_name == scheme and c.section == section]


def test_elss_has_three_year_lock_in(chunks) -> None:
    texts = _texts(chunks, "elss", "lock_in")
    assert texts, "ELSS lock-in chunk missing"
    assert any("3 years" in text for text in texts)


def test_flexi_expense_ratio_is_exact(chunks) -> None:
    texts = _texts(chunks, "flexi_cap", "expense_ratio")
    assert texts
    assert any("0.74%" in text for text in texts)


def test_mid_cap_minimum_sip(chunks) -> None:
    texts = _texts(chunks, "mid_cap", "minimum_investment")
    assert texts
    assert any("₹100" in text and "SIP" in text for text in texts)


def test_amc_overview_has_amc_facts(chunks) -> None:
    texts = [c.text for c in chunks if c.scheme_name is None and c.section == "overview"]
    assert texts
    joined = " ".join(texts)
    assert "HDFC Mutual Fund" in joined
    assert "9,33,671.14" in joined
    assert "84" in joined


def test_every_scheme_has_core_sections(chunks) -> None:
    for slug in ("large_cap", "flexi_cap", "elss", "mid_cap"):
        present = {c.section for c in chunks if c.scheme_name == slug}
        missing = set(chunker.REQUIRED_SCHEME_SECTIONS) - present
        assert not missing, f"{slug} missing {sorted(missing)}"


def test_chunks_are_allowlisted_and_citable(chunks) -> None:
    allow = set(ALLOWLIST.values())
    for item in chunks:
        assert item.url in allow
        assert item.chunk_id and len(item.chunk_id) == 40
        assert item.text.startswith(item.page_title)
        assert item.last_updated, "citation timestamp missing"


def test_chunk_ids_are_unique(chunks) -> None:
    ids = [c.chunk_id for c in chunks]
    assert len(ids) == len(set(ids))


def test_no_performance_content(chunks) -> None:
    banned = (
        "annualized",
        "1y return",
        "3y return",
        "5y return",
        "historic return",
        "past 3 years",
        "past 5 years",
    )
    for item in chunks:
        lowered = item.text.lower()
        for phrase in banned:
            assert phrase not in lowered, f"performance leak in {item.chunk_id}: {phrase}"


def test_table_chunk_preserves_rows(chunks) -> None:
    tables = [c for c in chunks if c.section == "amc_details"]
    assert tables
    text = tables[0].text
    assert "\n" in text
    assert "AMC Incorporation Date" in text


def test_split_text_respects_size_and_overlap() -> None:
    text = "Alpha one. Beta two. Gamma three. Delta four. Epsilon five. Zeta six."
    pieces = chunker.split_text(text, size=4, overlap=0.5)
    assert len(pieces) > 1
    assert all(len(piece.split()) <= 6 for piece in pieces)
    assert pieces[1].startswith("Beta two."), "expected sentence overlap between pieces"


def test_chunk_doc_keeps_short_sections_whole() -> None:
    doc = ParsedDoc(
        url=ALLOWLIST["elss"],
        page_title="Test Scheme",
        scheme_name="elss",
        source_type="scheme_page",
        sections=[Section(heading="Expense Ratio", text="The expense ratio is 1.18%.", section="expense_ratio")],
    )
    result = chunker.chunk_doc(doc, fetched_at="2026-12-02T00:00:00Z")
    assert len(result) == 1
    assert "Expense Ratio" in result[0].text
    assert result[0].last_updated == "2026-12-02"
