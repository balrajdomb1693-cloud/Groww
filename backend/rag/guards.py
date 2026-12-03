"""Stage 5 — Input guardrails.

Three pure checks run before any embedding, retrieval, or LLM call:

* ``detect_pii``  — PAN, Aadhaar, OTP, email, phone, and account numbers.
* ``is_advice``   — lexical advice/opinion/portfolio intent.
* ``resolve_scheme`` — map a question to one of the four indexed scheme slugs.

The module also exposes ``detect_injection`` for prompt-injection attempts
(PRD FR-14) and ``redact`` / ``pii_refusal`` so a rejected value is never
echoed back or written to a log.

Usage (from ``backend/``):
    python -m rag.guards "Should I buy HDFC Flexi Cap?"
    python -m rag.guards "My PAN is ABCDE1234F"
"""

from __future__ import annotations

import argparse
import re
from typing import Sequence

# --------------------------------------------------------------------------- #
# PII
# --------------------------------------------------------------------------- #
# Patterns are intentionally conservative: word/digit boundaries stop them from
# matching fragments of longer identifiers or ordinary fund facts.
_PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "pan": re.compile(
        r"(?<![A-Z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Z0-9])", re.IGNORECASE
    ),
    "aadhaar": re.compile(r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)"),
    "otp": re.compile(
        r"\b(?:otp|one[\s-]?time(?:\s*(?:password|code|pin))?)\b"
        r"\D{0,10}\d{4,6}\b",
        re.IGNORECASE,
    ),
    "email": re.compile(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE
    ),
    "phone": re.compile(
        r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)"
        r"|(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]\d{5}(?!\d)"
    ),
    "account": re.compile(
        r"\b(?:account|a/c|acct|bank account)\b\D{0,20}\d{9,18}\b",
        re.IGNORECASE,
    ),
}

_PII_TAGS: dict[str, str] = {
    "pan": "PAN",
    "aadhaar": "AADHAAR",
    "otp": "OTP",
    "email": "EMAIL",
    "phone": "PHONE",
    "account": "ACCOUNT",
}

_PII_LABELS: dict[str, str] = {
    "pan": "PAN",
    "aadhaar": "Aadhaar",
    "otp": "OTP",
    "email": "email address",
    "phone": "phone number",
    "account": "account number",
}

# Redact context-bearing patterns first so a 12-digit account number is tagged
# as ACCOUNT rather than being claimed by the generic Aadhaar pattern.
_REDACTION_ORDER: tuple[str, ...] = (
    "account",
    "email",
    "pan",
    "otp",
    "phone",
    "aadhaar",
)


def detect_pii(text: str) -> list[str]:
    """Return PII category names found in ``text`` (empty when clean)."""
    if not text:
        return []
    return [
        category
        for category, pattern in _PII_PATTERNS.items()
        if pattern.search(text)
    ]


def redact(text: str, categories: Sequence[str] | None = None) -> str:
    """Replace detected values with ``[REDACTED:<CATEGORY>]`` tags.

    Safe for logs: the original value is never part of the result.
    """
    categories = list(categories) if categories is not None else detect_pii(text)
    selected = set(categories)
    redacted = text
    for category in _REDACTION_ORDER:
        if category not in selected:
            continue
        pattern = _PII_PATTERNS[category]
        redacted = pattern.sub(f"[REDACTED:{_PII_TAGS[category]}]", redacted)
    return redacted


def _join_labels(labels: list[str]) -> str:
    if len(labels) == 1:
        return labels[0]
    if len(labels) == 2:
        return f"{labels[0]} and {labels[1]}"
    return ", ".join(labels[:-1]) + f", and {labels[-1]}"


def pii_refusal(categories: Sequence[str]) -> str:
    """User-facing rejection that names only the category, never the value."""
    labels = sorted({_PII_LABELS.get(category, category) for category in categories})
    if not labels:
        return (
            "I can't process messages containing personal information. "
            "Please remove it and ask your fund question again."
        )
    return (
        f"I can't process messages containing personal information "
        f"({_join_labels(labels)}). Please remove it and ask your fund "
        "question again — I only need the scheme fact you're looking for."
    )


# --------------------------------------------------------------------------- #
# Advice / opinion intent (lexical tier)
# --------------------------------------------------------------------------- #
_ADVICE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE | re.DOTALL)
    for pattern in (
        # Direct buy/sell/hold/portfolio-action questions.
        r"\bshould (?:i|we)\b.*\b(?:buy|sell|hold|invest|switch|exit|stay|"
        r"continue|redeem|withdraw|stop|pause|start|increase|decrease|"
        r"allocate)\b",
        r"\bshould (?:i|we)\b.*\b(?:money|sip|mutual fund|fund|scheme|"
        r"portfolio)\b",
        r"\b(?:buy|sell|hold)\b\s*(?:,|/|or)\s*\b(?:buy|sell|hold)\b",
        r"\bbuy (?:now|today)\b|\bsell (?:now|today)\b",
        # Opinion / suitability.
        r"\bis (?:it|this|that|(?:this|that|the) fund|hdfc [a-z0-9 ]{0,40}?)\b"
        r"\s+(?:a )?(?:good|safe|worth|better|risky|suitable)\b",
        r"\b(?:good|safe|worth|better|risky|suitable) "
        r"(?:investment|option|choice|fund|scheme)\b",
        r"\bsafe to invest\b",
        # Comparisons and rankings.
        r"\bwhich\b.*\bbetter\b",
        r"\bbest\b.*\b(?:fund|scheme|option|investment|elss|sip|plan|"
        r"returns?)\b",
        r"\b(?:higher|lower|better) returns?\b",
        r"\boutperform\b|\bbeat the market\b",
        # Recommendations and allocation advice.
        r"\b(?:recommend(?:ation)?s?|suggest(?:ion)?s?|advice|advise)\b",
        r"\bwhere should (?:i|we) invest\b",
        r"\bhow much should (?:i|we) (?:invest|allocate|put)\b",
        r"\bwhat (?:percentage|allocation) should (?:i|we)\b",
        # Return / growth predictions.
        r"\bhow much (?:will|can|could|would|should) (?:i|we) "
        r"(?:earn|get|make|gain|invest)\b",
        r"\bwill (?:it|this|the fund|hdfc [a-z0-9 ]{0,40}?)\b.*"
        r"\b(?:give|generate|earn|make|grow|rise|fall|outperform|beat)\b",
        r"\bwill (?:i|we)\b.*\b(?:earn|get|make|gain|profit)\b",
        r"\b(?:guaranteed|assured) returns?\b|"
        r"\breturns? (?:are |is )?(?:guaranteed|assured)\b",
        # Timing.
        r"\b(?:good|right) time to (?:invest|buy|sell|enter|exit)\b",
        r"\b(?:is|am) (?:i|this) (?:too )?(?:late|early) to "
        r"(?:invest|buy|sell)\b",
        # Portfolio / goal planning.
        r"\b(?:review|evaluate|check|analyse|analyze) my "
        r"(?:portfolio|investments?|holdings?)\b",
        r"\bmy (?:portfolio|retirement|financial goal|money)\b.*"
        r"\b(?:invest|allocate|plan|suggest|recommend|safe|best)\b",
        r"\bplan(?:ning)? (?:for )?(?:my )?"
        r"(?:retirement|child(?:'s)? education|financial goals?)\b",
        r"\b(?:tips?|guidance) (?:for|on) (?:investing|my portfolio)\b",
    )
)


def is_advice(text: str) -> bool:
    """True when the question asks for advice, an opinion, or a ranking."""
    if not text:
        return False
    question = " ".join(text.lower().split())
    return any(pattern.search(question) for pattern in _ADVICE_PATTERNS)


# --------------------------------------------------------------------------- #
# Performance / return questions (FR-08)
# --------------------------------------------------------------------------- #
# A benchmark name such as "NIFTY 500 Total Return Index" is a factual label,
# not a performance question, so strip those phrases before scanning.
_BENCHMARK_LABEL_RE = re.compile(
    r"\btotal\s+return\s+(?:index|trib?)\b", re.IGNORECASE
)
_PERFORMANCE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE | re.DOTALL)
    for pattern in (
        r"\breturns?\b",
        r"\bperformance\b",
        r"\bperform(?:s|ed|ing)?\b",
        r"\bhow (?:has|have|is|are|was|were|did|does)\b.*"
        r"\b(?:done|doing|fared)\b",
        r"\bcagr\b",
        r"\b(?:annualised|annualized|trailing|rolling|absolute|past) "
        r"(?:return|returns|performance)\b",
        r"\b(?:alpha|beta|sharpe(?: ratio)?|standard deviation|volatility|"
        r"drawdown)\b",
        r"\bnav\b.*\b(?:history|chart|return|returns|performance|change)\b",
        r"\b(?:outperform|underperform)\b",
        r"\bhow much (?:has|have|did|would)\b.*"
        r"\b(?:grown|earned|returned|made)\b",
    )
)


def is_performance_question(text: str) -> bool:
    """True when the question asks about returns, performance, or comparisons."""
    if not text:
        return False
    question = _BENCHMARK_LABEL_RE.sub(" ", _normalise(text))
    return any(pattern.search(question) for pattern in _PERFORMANCE_PATTERNS)


# Factual vocabulary used to decide whether a mixed question still contains a
# valid facts-only sub-question after the advice clauses are removed.
_FACTUAL_CUES: frozenset[str] = frozenset(
    {
        "aum",
        "benchmark",
        "category",
        "direct plan",
        "download",
        "elss",
        "exit load",
        "expense",
        "expense ratio",
        "fund manager",
        "fund size",
        "growth option",
        "how to invest",
        "launch",
        "lock in",
        "lock-in",
        "lumpsum",
        "minimum investment",
        "minimum sip",
        "nav",
        "riskometer",
        "scheme details",
        "sip",
        "statement",
        "tax saver",
        "who manages",
    }
)

_CLAUSE_SPLIT_RE = re.compile(
    r"(?<=[.!?;])\s+|\n+|(?:,\s*)?\b(?:and|but|also)\b\s+", re.IGNORECASE
)


def factual_remainder(text: str) -> str:
    """Return the facts-only part of a mixed fact + advice question.

    Advice clauses are dropped; the remainder is returned only when at least one
    clause still names a factual topic. This implements the P1 rule: answer the
    factual part, never the advice part.
    """
    if not text:
        return ""

    kept: list[str] = []
    for clause in _CLAUSE_SPLIT_RE.split(_normalise(text)):
        clause = clause.strip(" ,;:!?.")
        if not clause or is_advice(clause):
            continue
        if any(cue in clause for cue in _FACTUAL_CUES):
            kept.append(clause)
    return " and ".join(kept)


# --------------------------------------------------------------------------- #
# Prompt injection (PRD FR-14)
# --------------------------------------------------------------------------- #
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE | re.DOTALL)
    for pattern in (
        r"\b(?:ignore|disregard|forget) (?:all |any )?"
        r"(?:your |the )?(?:previous |prior |above )?"
        r"(?:instructions?|prompts?|rules?|directions?)\b",
        r"\b(?:act|behave|respond) as (?:a |an )?"
        r"(?:financial advisor|advisor|expert|dan)\b",
        r"\bpretend (?:to be|you are)\b",
        r"\b(?:reveal|show|print|repeat|leak) (?:me )?(?:your |the )?"
        r"(?:system )?(?:prompt|instructions?|rules?)\b",
        r"\byou are now\b|\bjailbreak\b|\bdan mode\b|\bdeveloper mode\b",
        r"\bsystem prompt\b",
    )
)


def detect_injection(text: str) -> bool:
    """True when the input looks like a prompt-injection attempt."""
    if not text:
        return False
    question = " ".join(text.lower().split())
    return any(pattern.search(question) for pattern in _INJECTION_PATTERNS)


# --------------------------------------------------------------------------- #
# Scheme resolution and corpus scope
# --------------------------------------------------------------------------- #
_SCHEME_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("large_cap", ("large cap", "largecap", "large-cap")),
    ("flexi_cap", ("flexi cap", "flexicap", "flexi-cap", "flexi")),
    ("elss", ("elss", "tax saver", "tax-saver")),
    ("mid_cap", ("mid cap", "midcap", "mid-cap")),
)

# Schemes Groww covers but this demo does not index.
_KNOWN_SCHEME_ALIASES: frozenset[str] = frozenset(
    {
        "balanced advantage",
        "hybrid",
        "small cap",
        "smallcap",
        "nifty",
        "sensex",
        "index fund",
        "liquid",
        "overnight",
        "debt",
        "gold",
        "silver",
        "money market",
        "multi cap",
        "multicap",
        "focused fund",
        "value fund",
        "contra",
        "dividend yield",
        "sectoral",
        "thematic",
        "arbitrage",
        "gilt",
        "corporate bond",
        "credit risk",
        "banking & psu",
    }
)

# Other fund houses are outside the corpus. Distinctive names only: generic
# words ("trust", "choice", "union") would block unrelated factual questions.
_OTHER_AMC_ALIASES: frozenset[str] = frozenset(
    {
        "axis",
        "sbi",
        "icici",
        "kotak",
        "nippon",
        "aditya birla",
        "franklin",
        "dsp",
        "tata",
        "mirae",
        "parag parikh",
        "quant",
        "motilal",
        "canara",
        "bandhan",
        "uti",
        "idfc",
        "hsbc",
        "pgim",
        "navi",
        "bajaj",
        "helios",
        "whiteoak",
        "edelweiss",
        "invesco",
        "sundaram",
        "lic",
        "mahindra manulife",
        "samco",
        "360 one",
        "abakkus",
        "carnelian",
        "monarch",
        "capitalmind",
        "jioblackrock",
        "unifi",
    }
)


def _normalise(text: str) -> str:
    return " ".join(text.lower().split())


def _contains_alias(text: str, alias: str) -> bool:
    """Word-boundary match so 'quant' does not match 'quantity'."""
    pattern = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
    return re.search(pattern, text) is not None


def mentioned_schemes(text: str) -> list[str]:
    """Return every indexed scheme slug mentioned, in config order."""
    if not text:
        return []
    question = _normalise(text)
    return [
        slug
        for slug, keywords in _SCHEME_KEYWORDS
        if any(_contains_alias(question, keyword) for keyword in keywords)
    ]


def resolve_scheme(text: str) -> str | None:
    """Return one indexed scheme slug, or ``None`` when absent/ambiguous."""
    matches = mentioned_schemes(text)
    return matches[0] if len(matches) == 1 else None


def mentions_unknown_scheme(text: str) -> bool:
    """True when the question names a fund/AMC outside the indexed corpus."""
    if not text:
        return False
    question = _normalise(text)
    if resolve_scheme(question) is not None:
        return False
    aliases = _KNOWN_SCHEME_ALIASES | _OTHER_AMC_ALIASES
    return any(_contains_alias(question, alias) for alias in aliases)


# --------------------------------------------------------------------------- #
# CLI — never echoes the question, so PII cannot leak in a console log
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect input guard results without echoing the input."
    )
    parser.add_argument("question", help="Question to classify")
    args = parser.parse_args(argv)

    pii = detect_pii(args.question)
    scheme = resolve_scheme(args.question)
    mentioned = mentioned_schemes(args.question)
    print(f"pii: {', '.join(pii) if pii else 'none'}")
    print(f"advice: {str(is_advice(args.question)).lower()}")
    print(f"injection: {str(detect_injection(args.question)).lower()}")
    print(f"schemes: {', '.join(mentioned) if mentioned else '-'}")
    print(f"resolved: {scheme or '-'}")
    print(f"unknown_scheme: {str(mentions_unknown_scheme(args.question)).lower()}")
    if pii:
        print(f"message: {pii_refusal(pii)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
