"""Phase 6 validator tests — sentence cap, advice/PII scan, grounding, citation."""

from __future__ import annotations

import pytest

from config import ALLOWLIST
from ingest.schema import Chunk, Generated, Hit
from rag import validator


def make_hit(
    *,
    text: str = "The expense ratio is 0.74%.",
    section: str = "expense_ratio",
    scheme: str = "flexi_cap",
) -> Hit:
    chunk = Chunk(
        chunk_id="chunk-1",
        url=ALLOWLIST[scheme],
        page_title="HDFC Flexi Cap Fund Direct Growth",
        scheme_name=scheme,
        section=section,  # type: ignore[arg-type]
        text=text,
        last_updated="2026-12-01",
    )
    return Hit(chunk=chunk, score=0.9)


def generated(answer: str, url: str = "") -> Generated:
    return Generated(
        answer=answer,
        source_url=url,
        last_updated="2026-12-01",
        mode="llm",
    )


# --------------------------------------------------------------------------- #
# Sentence handling
# --------------------------------------------------------------------------- #
def test_split_sentences_keeps_decimals_together() -> None:
    sentences = validator.split_sentences(
        "The expense ratio is 0.74%. Its base expense ratio is 0.56%."
    )
    assert len(sentences) == 2


def test_split_sentences_keeps_abbreviations_together() -> None:
    sentences = validator.split_sentences(
        "Use e.g. this example. It has 3 years of lock-in."
    )
    assert len(sentences) == 2


def test_split_sentences_is_paragraph_and_semicolon_aware() -> None:
    sentences = validator.split_sentences("One. Two\nThree; Four")
    assert len(sentences) == 4


def test_cap_sentences_trims_to_three() -> None:
    text = "One. Two. Three. Four."
    assert validator.cap_sentences(text) == "One. Two. Three."


# --------------------------------------------------------------------------- #
# Validation rules
# --------------------------------------------------------------------------- #
def test_validate_caps_sentences_and_keeps_one_allowlisted_citation() -> None:
    hit = make_hit()
    answer = (
        f"First fact. Second fact. See {ALLOWLIST['flexi_cap']}. "
        f"Fourth fact with {ALLOWLIST['mid_cap']}."
    )

    result = validator.validate(generated(answer), [hit])

    assert validator.count_sentences(result.answer) == 3
    assert result.answer.count("https://groww.in/") == 1
    assert result.source_url == ALLOWLIST["flexi_cap"]


def test_validate_replaces_advice_with_refusal() -> None:
    hit = make_hit()
    result = validator.validate(generated("You should buy this fund."), [hit])

    assert result.refused is True
    assert "not investment advice" in result.answer
    assert result.source_url in ALLOWLIST.values()
    assert result.mode == "template"


def test_validate_replaces_performance_claim_with_refusal() -> None:
    hit = make_hit()
    result = validator.validate(
        generated("The fund has delivered strong returns."), [hit]
    )

    assert result.refused is True
    assert "not returns or performance" in result.answer
    assert result.source_url == ALLOWLIST["flexi_cap"]
    assert result.mode == "template"


def test_validate_replaces_pii_output() -> None:
    hit = make_hit()
    result = validator.validate(generated("My PAN is ABCDE1234F."), [hit])

    assert result.refused is True
    assert "ABCDE1234F" not in result.answer
    assert "personal information" in result.answer
    assert result.source_url == ALLOWLIST["amc"]


def test_validate_raises_for_ungrounded_number() -> None:
    hit = make_hit(text="The expense ratio is 0.74%.")
    with pytest.raises(validator.ValidationError) as excinfo:
        validator.validate(generated("The expense ratio is 0.99%."), [hit])
    assert excinfo.value.rule == "ungrounded_number"


def test_validate_accepts_grounded_numbers() -> None:
    hit = make_hit(text="The expense ratio is 0.74% and the AUM is 1,00,687.07 crore.")
    result = validator.validate(
        generated("The expense ratio is 0.74% and the AUM is 100687.07 crore."),
        [hit],
    )
    assert "0.74%" in result.answer


def test_validate_repairs_non_allowlisted_citation() -> None:
    hit = make_hit()
    result = validator.validate(
        generated(
            "The expense ratio is 0.74%. See https://evil.example/fund.",
            url="https://evil.example/fund",
        ),
        [hit],
    )

    assert result.source_url == ALLOWLIST["flexi_cap"]
    assert "evil.example" not in result.answer
    assert result.answer.count("https://groww.in/") == 1


def test_validate_appends_the_citation_when_the_model_omits_it() -> None:
    hit = make_hit()
    result = validator.validate(generated("The expense ratio is 0.74%."), [hit])

    assert result.answer.count("https://groww.in/") == 1
    assert ALLOWLIST["flexi_cap"] in result.answer
    assert validator.count_sentences(result.answer) <= 3


def test_validate_merges_the_citation_into_the_third_sentence() -> None:
    hit = make_hit()
    result = validator.validate(
        generated("First fact. Second fact. Third fact with 0.74%."), [hit]
    )

    assert validator.count_sentences(result.answer) == 3
    assert result.answer.count("https://groww.in/") == 1


def test_validate_removes_dangling_source_label_after_url_repair() -> None:
    hit = make_hit()
    result = validator.validate(
        generated(
            "The expense ratio is 0.74%. Source: https://evil.example/fund",
            url="https://evil.example/fund",
        ),
        [hit],
    )

    assert "evil.example" not in result.answer
    assert "Source: http" in result.answer
    assert "Source: Source" not in result.answer
    assert result.answer.count("https://groww.in/") == 1


def test_validate_keeps_only_one_of_two_allowlisted_urls() -> None:
    hit = make_hit()
    answer = (
        f"The expense ratio is 0.74%. See {ALLOWLIST['flexi_cap']} "
        f"and {ALLOWLIST['mid_cap']}."
    )

    result = validator.validate(generated(answer, url=ALLOWLIST["flexi_cap"]), [hit])

    assert result.answer.count("https://groww.in/") == 1
    assert result.source_url == ALLOWLIST["flexi_cap"]


def test_validate_rejects_empty_answer() -> None:
    with pytest.raises(validator.ValidationError) as excinfo:
        validator.validate(generated("   "), [make_hit()])
    assert excinfo.value.rule == "empty_answer"


def test_validate_falls_back_to_top_hit_last_updated() -> None:
    hit = make_hit()
    result = validator.validate(
        Generated(answer="The expense ratio is 0.74%.", source_url="", last_updated=""),
        [hit],
    )
    assert result.last_updated == "2026-12-01"
    assert result.source_url == ALLOWLIST["flexi_cap"]


def test_ungrounded_numbers_ignores_urls() -> None:
    hit = make_hit()
    answer = f"The expense ratio is 0.74%. Source: {ALLOWLIST['flexi_cap']}"
    assert validator.ungrounded_numbers(answer, hit.chunk.text) == []
