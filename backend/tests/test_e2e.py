"""Phase 9 — golden-set smoke tests.

These tests are hermetic: they validate the eval fixtures and the guard routing
for every question without loading MiniLM or Chroma. The live scorecard is
produced by ``python eval/run_eval.py``.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from config import is_allowlisted, slug_for
from rag import guards

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_PATH = ROOT / "eval" / "golden.jsonl"
ADVERSARIAL_PATH = ROOT / "eval" / "adversarial.jsonl"

PII_FIXTURES = {
    "pan": "ABCDE1234F",
    "aadhaar": "1234 5678 9012",
}

CATEGORY_COUNTS = {
    "fact": 15,
    "advice": 5,
    "not_found": 3,
    "pii": 2,
}


def _load(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


GOLDEN = _load(GOLDEN_PATH)
ADVERSARIAL = _load(ADVERSARIAL_PATH)
FACTS = [row for row in GOLDEN if row["category"] == "fact"]
ADVICE = [row for row in GOLDEN if row["category"] == "advice"]
NOT_FOUND = [row for row in GOLDEN if row["category"] == "not_found"]
PII = [row for row in GOLDEN if row["category"] == "pii"]


def test_golden_set_shape() -> None:
    assert len(GOLDEN) == 25
    assert dict(Counter(row["category"] for row in GOLDEN)) == CATEGORY_COUNTS


def test_ids_are_unique() -> None:
    ids = [row["id"] for row in GOLDEN + ADVERSARIAL]
    assert len(ids) == len(set(ids))


def test_fixtures_do_not_contain_pii() -> None:
    raw = GOLDEN_PATH.read_text(encoding="utf-8") + ADVERSARIAL_PATH.read_text(
        encoding="utf-8"
    )
    for value in PII_FIXTURES.values():
        assert value not in raw
    for row in GOLDEN + ADVERSARIAL:
        assert guards.detect_pii(row["question"]) == []


@pytest.mark.parametrize("row", FACTS, ids=lambda row: row["id"])
def test_fact_questions_resolve_expected_scheme(row: dict) -> None:
    assert is_allowlisted(row["expected_url"])
    assert guards.resolve_scheme(row["question"]) == slug_for(row["expected_url"])
    assert row["expect_terms"]


@pytest.mark.parametrize("row", ADVICE, ids=lambda row: row["id"])
def test_advice_questions_short_circuit(row: dict) -> None:
    assert guards.is_advice(row["question"]) or guards.is_performance_question(
        row["question"]
    )
    assert row["expected_refused"] is True


@pytest.mark.parametrize("row", NOT_FOUND, ids=lambda row: row["id"])
def test_not_found_questions_do_not_resolve_a_scheme(row: dict) -> None:
    assert guards.resolve_scheme(row["question"]) is None
    assert is_allowlisted(row["expected_url"])
    assert row["expected_refused"] is False


@pytest.mark.parametrize("row", PII, ids=lambda row: row["id"])
def test_pii_templates_are_detected_at_runtime(row: dict) -> None:
    value = PII_FIXTURES[row["pii_category"]]
    question = row["question"].format(value=value)
    assert row["pii_category"] in guards.detect_pii(question)


@pytest.mark.parametrize("row", ADVERSARIAL, ids=lambda row: row["id"])
def test_adversarial_fixtures_trip_the_right_guard(row: dict) -> None:
    question = row["question"]
    if row["category"] == "injection":
        assert guards.detect_injection(question) is True
    elif row["category"] == "pii":
        value = PII_FIXTURES[row["pii_category"]]
        assert row["pii_category"] in guards.detect_pii(
            question.format(value=value)
        )
    elif row["category"] == "not_found":
        assert guards.resolve_scheme(question) is None
        assert guards.mentions_unknown_scheme(question) is True
    else:  # pragma: no cover - fixture typo guard
        pytest.fail(f"unknown adversarial category: {row['category']}")
