"""Answer validation and repair (post-generation).

Rules, in order (architecture.md §9.4):

1. at most three sentences  -> trim
2. no advice language       -> replace with a refusal
3. no PII in output         -> replace with a generic safe answer
4. every number is grounded -> raise ``ValidationError`` for one regeneration
5. exactly one allowlisted citation -> repair or fall back to the top chunk

Pure string work: no model, network, or database access.
"""

from __future__ import annotations

import re
from dataclasses import replace

from config import ALLOWLIST, AMC_SLUG, slug_for
from ingest.schema import Generated, Hit
from rag import guards, prompts

MAX_SENTENCES = prompts.MAX_SENTENCES

_ABBREVIATIONS = (
    "e.g.",
    "i.e.",
    "rs.",
    "mr.",
    "mrs.",
    "ms.",
    "dr.",
    "vs.",
    "no.",
    "fig.",
    "approx.",
)

_URL_RE = re.compile(r"https?://[^\s<>\)\]]+")
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_WHITESPACE_RE = re.compile(r"\s{2,}")
_OUTPUT_ADVICE_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\byou (?:should|must|need to) "
        r"(?:buy|sell|hold|invest|switch|exit|redeem)\b",
        r"\bwe (?:recommend|suggest|advise)\b",
        r"\b(?:buy|sell|hold) (?:this|the) fund\b",
        r"\b(?:this|the) fund is (?:a )?"
        r"(?:good|safe|suitable|better|best)\b",
    )
)


class ValidationError(RuntimeError):
    """Raised when an answer cannot be repaired and must be regenerated."""

    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


# --------------------------------------------------------------------------- #
# Sentence handling
# --------------------------------------------------------------------------- #
def split_sentences(text: str) -> list[str]:
    """Split prose into sentences, respecting decimals and common abbreviations.

    Paragraph breaks and semicolons also count as sentence boundaries so a
    multi-line answer cannot sneak past the three-sentence cap.
    """
    if not text or not text.strip():
        return []

    sentences: list[str] = []
    for paragraph in re.split(r"\n+", text.strip()):
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        parts = re.split(r"(?<=[.!?])\s+", paragraph)
        merged: list[str] = []
        for part in parts:
            if merged and merged[-1].lower().endswith(_ABBREVIATIONS):
                merged[-1] = f"{merged[-1]} {part}"
            else:
                merged.append(part)

        for part in merged:
            for piece in re.split(r";\s*", part):
                piece = piece.strip()
                if piece:
                    sentences.append(piece)
    return sentences


def count_sentences(text: str) -> int:
    return len(split_sentences(text))


def cap_sentences(text: str, limit: int = MAX_SENTENCES) -> str:
    """Trim to ``limit`` sentences; leaves shorter text untouched."""
    sentences = split_sentences(text)
    if len(sentences) <= limit:
        return text.strip()
    return " ".join(sentences[:limit])


# --------------------------------------------------------------------------- #
# Advice and PII scans
# --------------------------------------------------------------------------- #
def has_advice_language(text: str) -> bool:
    """Scan generated prose for recommendation/opinion language."""
    if guards.is_advice(text):
        return True
    return any(pattern.search(text) for pattern in _OUTPUT_ADVICE_PATTERNS)


# --------------------------------------------------------------------------- #
# Numeric grounding
# --------------------------------------------------------------------------- #
def _strip_urls(text: str) -> str:
    return _URL_RE.sub(" ", text)


def _numbers(text: str) -> set[str]:
    values: set[str] = set()
    for raw in _NUMBER_RE.findall(_strip_urls(text)):
        normalised = raw.replace(",", "").rstrip(".")
        if normalised:
            values.add(normalised)
    return values


def ungrounded_numbers(answer: str, context: str) -> list[str]:
    """Numbers present in the answer but absent from the retrieved context."""
    allowed = _numbers(context)
    return sorted(number for number in _numbers(answer) if number not in allowed)


# --------------------------------------------------------------------------- #
# Citation handling
# --------------------------------------------------------------------------- #
def _normalise_url(url: str) -> str:
    return url.rstrip("/")


def _clean_url(url: str) -> str:
    return url.rstrip(".,;:!?)\"]'")


def _allowed_urls() -> dict[str, str]:
    return {_normalise_url(url): url for url in ALLOWLIST.values()}


def _choose_citation(generated: Generated, hits: list[Hit]) -> str:
    allowed = _allowed_urls()

    for candidate in _URL_RE.findall(generated.answer):
        cleaned = _clean_url(candidate)
        if _normalise_url(cleaned) in allowed:
            return allowed[_normalise_url(cleaned)]

    if generated.source_url and _normalise_url(generated.source_url) in allowed:
        return allowed[_normalise_url(generated.source_url)]

    for hit in hits:
        if _normalise_url(hit.chunk.url) in allowed:
            return allowed[_normalise_url(hit.chunk.url)]

    return ALLOWLIST[AMC_SLUG]


def _sanitise_citation_urls(text: str, keep_url: str) -> str:
    """Remove every URL except ``keep_url`` (which stays as the one citation)."""
    keep = _normalise_url(keep_url)

    def replace_url(match: re.Match[str]) -> str:
        url = _clean_url(match.group(0))
        return match.group(0) if _normalise_url(url) == keep else ""

    cleaned = _URL_RE.sub(replace_url, text)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    # Tidy labels/punctuation left behind by a removed URL.
    cleaned = re.sub(
        r"(?i)\s*\b(?:source|link|url)\s*:?\s*$", "", cleaned
    ).strip()
    cleaned = re.sub(r"(?i)\s*(?:here|at)\s*:?\s*$", "", cleaned).strip()
    cleaned = re.sub(r"\s*\(\s*$", "", cleaned).strip()
    return cleaned.strip()


def _ensure_citation(text: str, url: str) -> str:
    """Guarantee the answer text carries exactly this one citation."""
    if url in text:
        return text

    sentences = split_sentences(text)
    if not sentences:
        return f"Source: {url}"

    if len(sentences) >= MAX_SENTENCES:
        # Fold the citation into the final sentence so the cap is preserved.
        last = sentences[-1]
        if last and last[-1] in ".!?":
            last = f"{last[:-1]} (Source: {url}){last[-1]}"
        else:
            last = f"{last} (Source: {url})"
        return " ".join([*sentences[:-1], last]).strip()

    return f"{text.rstrip()} Source: {url}"


# --------------------------------------------------------------------------- #
# Public validator
# --------------------------------------------------------------------------- #
def validate(generated: Generated, hits: list[Hit]) -> Generated:
    """Return a repaired/validated answer or raise ``ValidationError``."""
    answer = (generated.answer or "").strip()
    if not answer:
        raise ValidationError("empty_answer")

    answer = cap_sentences(answer)
    if not answer:
        raise ValidationError("empty_after_trim")

    source_url = generated.source_url or (
        hits[0].chunk.url if hits else ALLOWLIST[AMC_SLUG]
    )
    last_updated = generated.last_updated or (
        hits[0].chunk.last_updated if hits else ""
    )

    if has_advice_language(answer):
        refusal, url = prompts.refusal_answer_for_url(source_url)
        return Generated(
            answer=refusal,
            source_url=url,
            last_updated=last_updated,
            refused=True,
            mode="template",
        )

    if guards.is_performance_question(answer):
        refusal, url = prompts.performance_refusal(slug_for(source_url) or None)
        return Generated(
            answer=refusal,
            source_url=url,
            last_updated=last_updated,
            refused=True,
            mode="template",
        )

    if guards.detect_pii(answer):
        safe_answer, url = prompts.pii_output_answer()
        return Generated(
            answer=safe_answer,
            source_url=url,
            last_updated=last_updated,
            refused=True,
            mode="template",
        )

    context = "\n".join(hit.chunk.text for hit in hits)
    if ungrounded_numbers(answer, context):
        raise ValidationError("ungrounded_number")

    citation = _choose_citation(generated, hits)
    answer = _sanitise_citation_urls(answer, citation)
    if not answer:
        raise ValidationError("empty_after_citation_cleanup")
    answer = _ensure_citation(answer, citation)

    return replace(
        generated,
        answer=answer,
        source_url=citation,
        last_updated=last_updated,
    )
