"""Stage 5 — Generation.

Calls Groq Qwen with the prompt contract in ``rag.prompts`` and falls back to a
deterministic extractive answer when the key is missing, the network fails, or
the model times out. The output is always a ``Generated`` record; validation is
a separate stage (``rag.validator``).

Usage (from ``backend/``):
    python -m rag.generator "What is the exit load of HDFC Mid Cap?"

The module never logs the question text, only the model, attempt, token counts,
and latency, so a stray personal value cannot leak through this logger.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time

from config import SETTINGS
from ingest.schema import Generated, Hit
from rag import prompts

logger = logging.getLogger(__name__)

_JSON_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_DASH_RE = re.compile(r"\s[—–-]\s")
_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Question words and corpus-wide terms carry no discriminative value when
# selecting the sentence that answers a question.
_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "am",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "can",
        "do",
        "does",
        "for",
        "from",
        "fund",
        "funds",
        "hdfc",
        "how",
        "i",
        "in",
        "is",
        "it",
        "many",
        "me",
        "much",
        "mutual",
        "my",
        "of",
        "on",
        "or",
        "please",
        "scheme",
        "tell",
        "the",
        "to",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "you",
    }
)

# Light stemming for the words that matter in fund FAQs. This keeps "managed"
# and "manages" aligned so a fund-manager question selects the manager sentence.
_CANONICAL = {
    "managed": "manage",
    "manager": "manage",
    "managers": "manage",
    "manages": "manage",
    "managing": "manage",
    "invested": "invest",
    "investing": "invest",
    "investment": "invest",
    "investments": "invest",
    "invests": "invest",
    "charged": "charge",
    "charges": "charge",
    "redeemed": "redeem",
    "redemption": "redeem",
    "returns": "return",
    "sips": "sip",
}



class GenerationError(RuntimeError):
    """Raised when the model response is unusable and no fallback is available."""


# --------------------------------------------------------------------------- #
# Groq client
# --------------------------------------------------------------------------- #
def _get_client():
    """Create a Groq client only when a key is configured."""
    if not SETTINGS.groq_api_key:
        raise GenerationError("GROQ_API_KEY is not set")
    try:
        from groq import Groq
    except ImportError as exc:  # pragma: no cover - dependency is pinned
        raise GenerationError("groq is not installed") from exc

    # Retries are handled here (one retry with jitter), so disable SDK retries.
    return Groq(
        api_key=SETTINGS.groq_api_key,
        timeout=SETTINGS.llm_timeout_s,
        max_retries=0,
    )


def _parse_payload(content: str) -> tuple[str, str]:
    """Return ``(answer, source_url)`` from the model's JSON (or prose)."""
    if not content or not content.strip():
        raise GenerationError("empty model response")

    text = _JSON_FENCE_RE.sub("", content.strip()).strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            payload = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            answer = payload.get("answer") or payload.get("text") or ""
            url = (
                payload.get("source_url")
                or payload.get("url")
                or payload.get("citation")
                or ""
            )
            if isinstance(answer, str) and answer.strip():
                return answer.strip(), str(url).strip()

    # A model that ignored response_format may still return usable prose.
    return text, ""


def _call_model(
    question: str,
    hits: list[Hit],
    client,
    *,
    temperature: float,
) -> tuple[str, str]:
    response = client.chat.completions.create(
        model=SETTINGS.groq_model,
        messages=prompts.build_messages(question, hits),
        temperature=temperature,
        max_tokens=SETTINGS.llm_max_tokens,
        response_format={"type": "json_object"},
        timeout=SETTINGS.llm_timeout_s,
    )

    usage = getattr(response, "usage", None)
    logger.info(
        "llm_call model=%s tokens_in=%s tokens_out=%s",
        SETTINGS.groq_model,
        getattr(usage, "prompt_tokens", None),
        getattr(usage, "completion_tokens", None),
    )

    try:
        content = response.choices[0].message.content or ""
    except (AttributeError, IndexError, TypeError) as exc:
        raise GenerationError("malformed model response") from exc
    return _parse_payload(content)


# --------------------------------------------------------------------------- #
# Extractive fallback
# --------------------------------------------------------------------------- #
def _terms(text: str) -> set[str]:
    return {
        _CANONICAL.get(token, token)
        for token in _TOKEN_RE.findall((text or "").lower())
        if len(token) > 1 and token not in _STOPWORDS
    }


def _is_heading(line: str, page_title: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if stripped.startswith("#") or stripped.lower().startswith("source:"):
        return True
    # Heading lines look like "<page title> — <section>"; a content sentence may
    # also begin with the page title, so require the separator.
    if stripped == page_title:
        return True
    for separator in (" — ", " – ", " - "):
        if stripped.startswith(f"{page_title}{separator}"):
            return True
    # Cached AMC text contains a mojibake separator ("�?"") from the source
    # encoding; treat those short title lines as headings too.
    if "�?\"" in stripped and len(stripped) < 180:
        return True
    if len(stripped) < 180 and _DASH_RE.search(stripped):
        return True
    return False


def _content_sentences(text: str, page_title: str) -> list[str]:
    """Split chunk prose into candidate sentences, dropping headings."""
    sentences: list[str] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if _is_heading(line, page_title):
            continue
        for part in _SENTENCE_SPLIT_RE.split(line):
            for piece in re.split(r";\s*", part):
                piece = piece.strip()
                if piece:
                    sentences.append(piece)
    return sentences


def _overlap(sentence: str, terms: set[str]) -> int:
    return len(terms & _terms(sentence))


def _attach_citation(sentences: list[str], url: str) -> str:
    """Append the citation as a final sentence (counts toward the cap)."""
    body = " ".join(sentence.strip() for sentence in sentences if sentence.strip())
    if not body:
        return f"Source: {url}"
    if url in body:
        return body
    if body[-1] not in ".!?":
        body = f"{body}."
    return f"{body} Source: {url}"


def extractive_answer(
    question: str,
    hits: list[Hit],
    *,
    intent: str | None = None,
    limit: int = prompts.MAX_SENTENCES,
) -> Generated:
    """Pick question-overlapping sentences from the top chunks.

    No model call is made. The selected sentences come verbatim from the
    retrieved context, so every number is grounded by construction. One of the
    ``limit`` sentences is reserved for the citation.
    """
    if not hits:
        answer, url = prompts.not_found_answer()
        return Generated(
            answer=answer,
            source_url=url,
            last_updated="",
            mode="template",
        )

    terms = _terms(question)
    content_limit = max(1, limit - 1)
    best_hit = hits[0]
    best_sentences: list[str] = []
    best_score = 0

    for hit in hits[:3]:
        sentences = _content_sentences(hit.chunk.text, hit.chunk.page_title)
        scored = [
            (index, sentence, _overlap(sentence, terms))
            for index, sentence in enumerate(sentences)
        ]
        matches = [item for item in scored if item[2] > 0]
        if not matches:
            continue
        # The reranker already favours the intent's section; mirror that here
        # so a manager question does not tie with a riskometer sentence.
        chunk_score = max(item[2] for item in matches)
        if intent and hit.chunk.section == intent:
            chunk_score += 1
        if chunk_score <= best_score and best_sentences:
            continue

        selected = sorted(matches, key=lambda item: (-item[2], item[0]))[
            :content_limit
        ]
        selected.sort(key=lambda item: item[0])
        best_hit = hit
        best_sentences = [item[1] for item in selected]
        best_score = chunk_score

    if not best_sentences:
        best_hit = hits[0]
        best_sentences = _content_sentences(
            best_hit.chunk.text, best_hit.chunk.page_title
        )[:content_limit]

    if not best_sentences:
        answer, url = prompts.not_found_answer(best_hit.chunk.scheme_name)
        return Generated(
            answer=answer,
            source_url=url,
            last_updated=best_hit.chunk.last_updated,
            mode="template",
        )

    return Generated(
        answer=_attach_citation(best_sentences, best_hit.chunk.url),
        source_url=best_hit.chunk.url,
        last_updated=best_hit.chunk.last_updated,
        mode="extractive",
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def generate(
    question: str,
    hits: list[Hit],
    *,
    client=None,
    temperature: float | None = None,
    attempts: int = 2,
    intent: str | None = None,
) -> Generated:
    """Generate an answer, falling back to extraction on any failure."""
    if not hits:
        answer, url = prompts.not_found_answer()
        return Generated(
            answer=answer,
            source_url=url,
            last_updated="",
            mode="template",
        )

    if client is None and not SETTINGS.groq_api_key:
        logger.info("generation fallback: GROQ_API_KEY is not set")
        return extractive_answer(question, hits, intent=intent)

    try:
        client = client or _get_client()
    except GenerationError as exc:
        logger.warning("generation fallback: %s", exc)
        return extractive_answer(question, hits, intent=intent)

    temperature = SETTINGS.temperature if temperature is None else temperature
    last_error = "unknown"

    for attempt in range(1, attempts + 1):
        started = time.perf_counter()
        try:
            answer, source_url = _call_model(
                question, hits, client, temperature=temperature
            )
            logger.info(
                "llm_success attempt=%d ms=%d",
                attempt,
                int((time.perf_counter() - started) * 1000),
            )
            return Generated(
                answer=answer,
                source_url=source_url or hits[0].chunk.url,
                last_updated=hits[0].chunk.last_updated,
                mode="llm",
            )
        except Exception as exc:  # SDK/network/parse errors all trigger fallback
            last_error = type(exc).__name__
            logger.warning(
                "llm_failure attempt=%d error=%s ms=%d",
                attempt,
                last_error,
                int((time.perf_counter() - started) * 1000),
            )
            if attempt < attempts:
                time.sleep(random.uniform(0.25, 0.75))

    logger.warning("generation fallback after llm failure: %s", last_error)
    return extractive_answer(question, hits, intent=intent)
