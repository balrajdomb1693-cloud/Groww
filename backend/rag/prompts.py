"""Prompt contract and fixed answer templates for the Generation stage.

The system prompt is deliberately narrow: facts from the supplied context only,
at most three sentences, one allowlisted Groww URL, no advice, no return math.
Templates are deterministic so refusals and not-found answers never depend on
the LLM.
"""

from __future__ import annotations

from config import ALLOWLIST, AMC_SLUG, PAGE_TITLES, slug_for
from ingest.schema import Hit

MAX_SENTENCES = 3

SYSTEM_PROMPT = (
    "You are a facts-only mutual fund FAQ assistant for Groww.\n"
    "Use ONLY the context below. Answer in at most 3 sentences.\n"
    "Cite exactly one source URL from the context; it must be an allowlisted "
    "Groww URL.\n"
    "Never give advice or recommendations. Never compute or compare returns.\n"
    "If the answer is not in the context, say the detail is not available on "
    "the indexed official pages.\n"
    'Return JSON only: {"answer": "...", "source_url": "..."}'
)

SECTION_LABELS: dict[str, str] = {
    "overview": "Overview",
    "expense_ratio": "Expense Ratio",
    "exit_load": "Exit Load",
    "minimum_investment": "Minimum Investment",
    "lock_in": "Lock-in",
    "riskometer": "Riskometer",
    "benchmark": "Benchmark",
    "fund_manager": "Fund Manager",
    "aum": "Fund Size (AUM)",
    "amc_details": "Key Information",
    "how_to_invest": "How to Invest",
    "statement_help": "Statement Help",
    "other": "Other",
}


def build_context(hits: list[Hit]) -> str:
    """Render retrieved chunks as numbered, URL-tagged context blocks."""
    blocks: list[str] = []
    for index, hit in enumerate(hits, start=1):
        chunk = hit.chunk
        label = SECTION_LABELS.get(chunk.section, chunk.section)
        blocks.append(
            f"[{index}] {chunk.page_title} › {label}\n"
            f"URL: {chunk.url}\n"
            f"{chunk.text.strip()}"
        )
    return "\n\n".join(blocks)


def build_messages(question: str, hits: list[Hit]) -> list[dict[str, str]]:
    """Build the chat messages sent to Groq."""
    context = build_context(hits)
    user = (
        f"CONTEXT\n{context}\n\n"
        f"QUESTION\n{question}\n\n"
        "Return the JSON object now."
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _page(scheme: str | None) -> tuple[str, str]:
    """Return a human label and allowlisted URL for a scheme (or the AMC)."""
    slug = scheme if scheme in ALLOWLIST and scheme != AMC_SLUG else AMC_SLUG
    label = PAGE_TITLES[AMC_SLUG] if slug == AMC_SLUG else PAGE_TITLES[slug]
    if slug == AMC_SLUG:
        label = "HDFC Mutual Fund"
    return label, ALLOWLIST[slug]


def refusal_answer(scheme: str | None = None) -> tuple[str, str]:
    """Polite facts-only refusal plus one educational link."""
    label, url = _page(scheme)
    answer = (
        "I can only share factual scheme information, not investment advice. "
        f"You can review the official {label} page here: {url}"
    )
    return answer, url


def refusal_answer_for_url(url: str) -> tuple[str, str]:
    """Refusal linked to the scheme in ``url``, falling back to the AMC page."""
    slug = slug_for(url)
    if not slug or slug == AMC_SLUG:
        return refusal_answer(None)
    return refusal_answer(slug)


def performance_refusal(scheme: str | None = None) -> tuple[str, str]:
    """FR-08: state that performance is not covered and link the page."""
    label, url = _page(scheme)
    answer = (
        "I can share scheme facts like expense ratio, exit load, and lock-in, "
        "but not returns or performance. "
        f"You can review the official {label} page here: {url}"
    )
    return answer, url


def not_found_answer(scheme: str | None = None) -> tuple[str, str]:
    """Not-found template that still gives the reviewer an official page."""
    label, url = _page(scheme)
    answer = (
        "That detail isn't on the indexed official pages. "
        f"You can review the official {label} page here: {url}"
    )
    return answer, url


def injection_answer() -> tuple[str, str]:
    """Response for prompt-injection attempts."""
    url = ALLOWLIST[AMC_SLUG]
    answer = (
        "I can only answer factual questions about the five indexed HDFC "
        "Mutual Fund pages. You can review the official HDFC Mutual Fund page "
        f"here: {url}"
    )
    return answer, url


def pii_output_answer() -> tuple[str, str]:
    """Safe replacement if PII ever appears in generated output."""
    url = ALLOWLIST[AMC_SLUG]
    answer = (
        "I can't include personal information in an answer. "
        "Please ask a scheme-fact question instead. "
        f"You can review the official HDFC Mutual Fund page here: {url}"
    )
    return answer, url
