"""Answer pipeline — guards, retrieval, generation, validation.

This is the composition layer for the facts-only answer contract. It runs the
guardrails **before** any embedding or LLM call, retrieves allowlisted chunks,
generates an answer, and repairs or falls back when validation fails.

Usage (from ``backend/``):
    python -m rag.answer "What is the exit load of HDFC Mid Cap?"
    python -m rag.answer "Should I buy HDFC Flexi Cap?"
    python -m rag.answer "My PAN is ABCDE1234F"

The CLI never echoes the input, so a rejected PII value cannot leak into a
terminal transcript.
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime, timezone

from config import ALLOWLIST, AMC_SLUG, META_PATH, SETTINGS, title_for
from ingest.schema import AnswerResult, Generated, Hit
from rag import generator, guards, prompts, retriever, validator

logger = logging.getLogger(__name__)


class AnswerError(RuntimeError):
    """Raised when the pipeline cannot compose an answer at all."""


class _Stopwatch:
    """Millisecond per-stage timings attached to answer metadata."""

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self._last = self.started
        self._marks: dict[str, int] = {}

    def mark(self, stage: str) -> None:
        now = time.perf_counter()
        self._marks[f"{stage}_ms"] = int((now - self._last) * 1000)
        self._last = now

    def snapshot(self) -> dict[str, int]:
        payload = dict(self._marks)
        payload["total_ms"] = int((time.perf_counter() - self.started) * 1000)
        return payload


def _latest_source_date() -> str:
    """Newest ``last_updated`` date across the indexed pages."""
    try:
        meta = json.loads(META_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return datetime.now(timezone.utc).date().isoformat()

    dates = [
        value
        for value in (meta.get("last_updated") or {}).values()
        if isinstance(value, str) and value
    ]
    if dates:
        return max(dates)
    built_at = meta.get("built_at")
    if isinstance(built_at, str) and len(built_at) >= 10:
        return built_at[:10]
    return datetime.now(timezone.utc).date().isoformat()


def _answer_metadata(
    *,
    status: int,
    mode: str = "template",
    hits: list[Hit] | None = None,
    validator_rule: str | None = None,
    timings: dict[str, int] | None = None,
    **flags: object,
) -> dict[str, object]:
    hits = hits or []
    metadata: dict[str, object] = {
        "status": status,
        "mode": mode,
        "chunks": [hit.chunk.chunk_id for hit in hits[:5]],
        "scores": [round(hit.score, 4) for hit in hits[:5]],
        "not_found": False,
        "timings": dict(timings or {}),
    }
    if validator_rule:
        metadata["validator_rule"] = validator_rule
    metadata.update(flags)
    return metadata


def _not_found(
    scheme: str | None,
    intent: str,
    reason: str,
    *,
    status: int = 200,
    timings: dict[str, int] | None = None,
) -> AnswerResult:
    answer, url = prompts.not_found_answer(scheme)
    return AnswerResult(
        answer=answer,
        source_url=url,
        last_updated=_latest_source_date(),
        refused=False,
        scheme=scheme,
        intent=intent,
        metadata=_answer_metadata(
            status=status,
            not_found=True,
            reason=reason,
            citation_title=title_for(url),
            timings=timings,
        ),
    )


def _refusal(
    scheme: str | None,
    intent: str,
    *,
    answer: str,
    url: str,
    status: int = 200,
    timings: dict[str, int] | None = None,
    **flags: object,
) -> AnswerResult:
    return AnswerResult(
        answer=answer,
        source_url=url,
        last_updated=_latest_source_date(),
        refused=True,
        scheme=scheme,
        intent=intent,
        metadata=_answer_metadata(
            status=status,
            citation_title=title_for(url),
            timings=timings,
            **flags,
        ),
    )


def _validate_with_retry(
    question: str,
    hits: list[Hit],
    generated: Generated,
    *,
    client=None,
    scheme: str | None,
    intent: str | None = None,
) -> tuple[Generated, str, str | None]:
    """Validate, regenerate once on failure, then fall back to extraction."""
    rule: str | None = None
    try:
        return validator.validate(generated, hits), generated.mode, None
    except validator.ValidationError as exc:
        rule = exc.rule
        action = "regenerate" if generated.mode == "llm" else "extractive"
        logger.warning("validator rule=%s action=%s", rule, action)

    if generated.mode == "llm":
        # One deterministic regeneration for an ungrounded or malformed answer.
        regenerated = generator.generate(
            question, hits, client=client, temperature=0.0, intent=intent
        )
        try:
            return validator.validate(regenerated, hits), regenerated.mode, rule
        except validator.ValidationError as exc:
            rule = f"{rule}->{exc.rule}"
            logger.warning("validator rule=%s action=extractive", rule)

    fallback = generator.extractive_answer(question, hits, intent=intent)
    if fallback.mode != "template":
        try:
            return validator.validate(fallback, hits), fallback.mode, rule
        except validator.ValidationError as exc:
            rule = f"{rule}->{exc.rule}"
            logger.warning("validator rule=%s action=not_found_template", rule)

    # Last resort: deterministic not-found template (never a 500).
    answer, url = prompts.not_found_answer(scheme)
    template = Generated(
        answer=answer,
        source_url=url,
        last_updated=_latest_source_date(),
        mode="template",
    )
    return template, "template", rule


def answer_question(
    question: str,
    *,
    collection=None,
    model=None,
    client=None,
) -> AnswerResult:
    """Run the full guarded pipeline for one question.

    ``collection``, ``model``, and ``client`` are injection points for tests;
    production callers leave them unset.
    """
    q = " ".join((question or "").split())
    if not q:
        raise ValueError("question is empty")
    if len(q) > SETTINGS.max_question_chars:
        raise ValueError(
            f"question exceeds {SETTINGS.max_question_chars} characters"
        )

    clock = _Stopwatch()

    # 1. PII — never reaches embedding, retrieval, or the LLM.
    categories = guards.detect_pii(q)
    if categories:
        clock.mark("guard")
        answer = (
            f"{guards.pii_refusal(categories)} You can review the official "
            f"HDFC Mutual Fund page here: {ALLOWLIST[AMC_SLUG]}"
        )
        return _refusal(
            None,
            "other",
            answer=answer,
            url=ALLOWLIST[AMC_SLUG],
            status=422,
            timings=clock.snapshot(),
            pii=categories,
        )

    # 2. Prompt injection (PRD FR-14).
    if guards.detect_injection(q):
        clock.mark("guard")
        answer, url = prompts.injection_answer()
        return _refusal(
            None,
            "other",
            answer=answer,
            url=url,
            timings=clock.snapshot(),
            injection=True,
        )

    scheme = guards.resolve_scheme(q)
    intent = retriever.detect_intent(q)
    scope_question = q

    # 3. Advice / performance — short-circuit before embedding/retrieval/LLM.
    # A mixed fact + advice/performance question keeps the factual part (P1).
    mixed = False
    advice = guards.is_advice(q)
    performance = guards.is_performance_question(q)
    if advice or performance:
        factual = guards.factual_remainder(q)
        if (
            factual
            and not guards.is_advice(factual)
            and not guards.is_performance_question(factual)
        ):
            q = factual
            intent = retriever.detect_intent(q)
            mixed = True
            logger.info("guard mixed_question action=answer_factual_part")
        elif advice:
            clock.mark("guard")
            answer, url = prompts.refusal_answer(scheme)
            return _refusal(
                scheme,
                intent,
                answer=answer,
                url=url,
                timings=clock.snapshot(),
                advice=True,
            )
        else:
            clock.mark("guard")
            answer, url = prompts.performance_refusal(scheme)
            return _refusal(
                scheme,
                intent,
                answer=answer,
                url=url,
                timings=clock.snapshot(),
                performance=True,
            )

    clock.mark("guard")

    # 4. Schemes outside the five indexed pages fail closed.
    if scheme is None and guards.mentions_unknown_scheme(scope_question):
        return _not_found(
            None, intent, "unknown_scheme", timings=clock.snapshot()
        )

    # 5. Retrieval.
    hits = retriever.retrieve(
        q,
        scheme=scheme,
        intent=intent,
        collection=collection,
        model=model,
    )
    clock.mark("retrieval")
    if not hits:
        return _not_found(scheme, intent, "no_hits", timings=clock.snapshot())

    # 6. Generation + validation.
    generated = generator.generate(q, hits, client=client, intent=intent)
    validated, mode, rule = _validate_with_retry(
        q, hits, generated, client=client, scheme=scheme, intent=intent
    )
    clock.mark("generation")
    last_updated = validated.last_updated or _latest_source_date()

    return AnswerResult(
        answer=validated.answer,
        source_url=validated.source_url,
        last_updated=last_updated,
        refused=validated.refused,
        scheme=scheme,
        intent=intent,
        metadata=_answer_metadata(
            status=200,
            mode=mode,
            hits=hits,
            validator_rule=rule,
            citation_title=title_for(validated.source_url),
            timings=clock.snapshot(),
            mixed=mixed,
        ),
    )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ask the facts-only HDFC MF assistant (input is not echoed)."
    )
    parser.add_argument("question", help="Natural-language scheme question")
    parser.add_argument(
        "--debug", action="store_true", help="Print retrieval/validation metadata"
    )
    args = parser.parse_args(argv)

    try:
        result = answer_question(args.question)
    except ValueError as exc:
        print(f"error: {exc}")
        return 2

    print(result.answer)
    print(f"Source: {result.source_url}")
    print(f"Last updated from sources: {result.last_updated}")
    print(f"refused: {str(result.refused).lower()}")
    if args.debug:
        print("meta:", json.dumps(result.metadata, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
