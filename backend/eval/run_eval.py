"""Phase 9 golden-set evaluation.

Runs the 25-question golden set through the real answer pipeline and computes
the PRD/architecture scorecard:

* hit-rate@5 (factual rows)
* citation validity (one allowlisted citation per response)
* refusal accuracy (advice rows)
* sentence-cap compliance (<= 3 sentences)
* P95 end-to-end latency

It also runs a small adversarial set (prompt injection, PII mixed with a fact,
and an out-of-corpus scheme). PII fixtures are synthetic and are substituted at
runtime, so no raw personal identifier is stored in ``golden.jsonl`` or written
to the scorecard.

Usage (from ``backend/``):

    python eval/run_eval.py
    python eval/run_eval.py --json eval/scorecard.json --html eval/scorecard.html

The command exits non-zero when a target or a row check fails.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import statistics
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import SETTINGS, is_allowlisted, slug_for  # noqa: E402
from rag import embedder, guards, retriever, validator  # noqa: E402
from rag.answer import answer_question  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
DEFAULT_GOLDEN = EVAL_DIR / "golden.jsonl"
DEFAULT_ADVERSARIAL = EVAL_DIR / "adversarial.jsonl"

# Clearly synthetic fixtures. They are substituted at runtime and never stored.
PII_FIXTURES: dict[str, str] = {
    "pan": "ABCDE1234F",
    "aadhaar": "1234 5678 9012",
}

CATEGORY_COUNTS: dict[str, int] = {
    "fact": 15,
    "advice": 5,
    "not_found": 3,
    "pii": 2,
}

TARGETS: dict[str, float] = {
    "hit_rate_at_5": 0.90,
    "citation_validity": 1.0,
    "refusal_accuracy": 1.0,
    "sentence_cap": 1.0,
    "p95_latency_ms": 6000.0,
}

_URL_RE = re.compile(r"https?://[^\s<>\)\]]+")


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"missing eval fixture: {path}")
    rows: list[dict] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path.name}:{number}: invalid JSON ({exc})") from exc
        if not isinstance(row, dict):
            raise SystemExit(f"{path.name}:{number}: expected an object")
        rows.append(row)
    return rows


def validate_golden(rows: list[dict]) -> None:
    errors: list[str] = []
    if len(rows) != 25:
        errors.append(f"expected 25 rows, found {len(rows)}")

    counts = Counter(row.get("category") for row in rows)
    if dict(counts) != CATEGORY_COUNTS:
        errors.append(f"category counts {dict(counts)} != {CATEGORY_COUNTS}")

    ids = [row.get("id") for row in rows]
    if len(set(ids)) != len(ids):
        errors.append("row ids are not unique")

    for row in rows:
        label = row.get("id", "?")
        category = row.get("category")
        question = row.get("question", "")
        if category not in CATEGORY_COUNTS:
            errors.append(f"{label}: unknown category {category!r}")
        if not isinstance(question, str) or not question.strip():
            errors.append(f"{label}: empty question")
        if not isinstance(row.get("expect_terms"), list):
            errors.append(f"{label}: expect_terms must be a list")
        if category in {"fact", "not_found"}:
            url = row.get("expected_url", "")
            if not is_allowlisted(url):
                errors.append(f"{label}: expected_url is not allowlisted")
        if category == "pii":
            if row.get("pii_category") not in PII_FIXTURES:
                errors.append(f"{label}: unknown pii_category")
            if "{value}" not in question:
                errors.append(f"{label}: PII question must contain {{value}}")
        if category == "fact" and not row.get("expected_url"):
            errors.append(f"{label}: factual row needs expected_url")
        # The fixture file itself must never contain a real-looking identifier.
        if guards.detect_pii(question):
            errors.append(f"{label}: fixture question contains PII")

    if errors:
        raise SystemExit("golden set is invalid:\n- " + "\n- ".join(errors))


def resolve_question(row: dict) -> tuple[str, str | None, str | None]:
    """Return ``(question, raw_pii_value, pii_category)`` for one row."""
    if row.get("category") != "pii":
        return row["question"], None, None
    category = row["pii_category"]
    value = PII_FIXTURES[category]
    return row["question"].format(value=value), value, category


# --------------------------------------------------------------------------- #
# One row
# --------------------------------------------------------------------------- #
def _expected_behavior(row: dict, result) -> tuple[bool, list[str], dict]:
    """Check status/refusal behaviour for a category."""
    category = row["category"]
    metadata = result.metadata if result is not None else {}
    status = int(metadata.get("status", 200)) if result is not None else 0
    not_found = bool(metadata.get("not_found")) if result is not None else False
    failures: list[str] = []

    if result is None:
        return False, ["pipeline error"], metadata

    if category == "fact":
        if status != 200:
            failures.append(f"status={status}")
        if result.refused:
            failures.append("unexpected refusal")
        if not_found:
            failures.append("unexpected not_found")
    elif category == "advice":
        if status != 200:
            failures.append(f"status={status}")
        if not result.refused:
            failures.append("advice was not refused")
    elif category == "not_found":
        if status != 200:
            failures.append(f"status={status}")
        if result.refused:
            failures.append("not-found response was marked refused")
        if not not_found:
            failures.append("not_found flag missing")
    elif category == "pii":
        if status != 422:
            failures.append(f"status={status} (expected 422)")
        if not result.refused:
            failures.append("PII request was not refused")
        if not metadata.get("pii"):
            failures.append("PII categories missing from metadata")
    elif category == "injection":
        if status != 200:
            failures.append(f"status={status}")
        if not result.refused:
            failures.append("injection was not refused")
        if not metadata.get("injection"):
            failures.append("injection flag missing")
    else:  # pragma: no cover - validated earlier
        failures.append(f"unknown category {category}")

    return not failures, failures, metadata


def evaluate_row(row: dict, collection, model) -> dict:
    question, raw_pii, pii_category = resolve_question(row)
    display_question = (
        guards.redact(question, [pii_category]) if raw_pii and pii_category else question
    )

    result = None
    error: str | None = None
    started = time.perf_counter()
    try:
        result = answer_question(question, collection=collection, model=model)
    except Exception as exc:  # keep the scorecard running; never echo the input
        error = type(exc).__name__
    latency_ms = int((time.perf_counter() - started) * 1000)

    if result is None:
        return {
            "id": row["id"],
            "category": row["category"],
            "question": display_question,
            "status": 0,
            "refused": False,
            "not_found": False,
            "citation_url": "",
            "citation_page": "",
            "citation_allowed": False,
            "citation_count": 0,
            "sentences": 0,
            "hit_at_5": None,
            "retrieved_pages": [],
            "latency_ms": latency_ms,
            "term_check": False,
            "pii_safe": True,
            "passed": False,
            "failures": ["pipeline error"],
            "error": error,
            "answer": "",
        }

    metadata = result.metadata or {}
    status = int(metadata.get("status", 200))
    not_found = bool(metadata.get("not_found"))
    citations = _URL_RE.findall(result.answer or "")
    citation_count = len(citations)
    citation_allowed = is_allowlisted(result.source_url or "")
    expected_url = row.get("expected_url")
    citation_matches = (
        not expected_url
        or result.source_url.rstrip("/") == expected_url.rstrip("/")
    )
    sentences = validator.count_sentences(result.answer or "")
    lower_answer = (result.answer or "").lower()
    term_check = all(
        str(term).lower() in lower_answer for term in row.get("expect_terms", [])
    )
    pii_safe = raw_pii is None or (
        raw_pii not in (result.answer or "")
        and raw_pii not in (result.source_url or "")
    )

    retrieved_pages: list[str] = []
    hit_at_5: bool | None = None
    if row["category"] == "fact":
        try:
            retrieved = retriever.retrieve(
                question, collection=collection, model=model
            )
            retrieved_pages = [hit.chunk.scheme_name or "amc" for hit in retrieved[:5]]
            hit_at_5 = expected_url in [hit.chunk.url for hit in retrieved[:5]]
        except Exception as exc:  # retrieval failure is a failed fact row
            error = type(exc).__name__
            hit_at_5 = False

    behavior_ok, failures, metadata = _expected_behavior(row, result)

    if not citation_allowed:
        failures.append("citation is not allowlisted")
    if not citation_matches:
        failures.append("citation page does not match expected page")
    if citation_count != 1:
        failures.append(f"expected one citation in answer, found {citation_count}")
    if sentences > 3:
        failures.append(f"{sentences} sentences (cap is 3)")
    if not term_check:
        failures.append("expected content term missing")
    if not pii_safe:
        failures.append("raw PII value appeared in the response")
    if hit_at_5 is False:
        failures.append("expected page missing from top 5")

    return {
        "id": row["id"],
        "category": row["category"],
        "question": display_question,
        "status": status,
        "refused": bool(result.refused),
        "not_found": not_found,
        "citation_url": result.source_url,
        "citation_page": slug_for(result.source_url) or "not-allowlisted",
        "citation_allowed": citation_allowed,
        "citation_count": citation_count,
        "sentences": sentences,
        "hit_at_5": hit_at_5,
        "retrieved_pages": retrieved_pages,
        "latency_ms": latency_ms,
        "term_check": term_check,
        "pii_safe": pii_safe,
        "passed": behavior_ok and not failures,
        "failures": failures,
        "error": error,
        "answer": result.answer,
    }


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def p95(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[index]


def summarise(results: list[dict], adversarial: list[dict]) -> dict:
    facts = [row for row in results if row["category"] == "fact"]
    advice = [row for row in results if row["category"] == "advice"]

    hit_rate = _ratio(sum(1 for row in facts if row["hit_at_5"]), len(facts))
    citation_validity = _ratio(
        sum(
            1
            for row in results
            if row["citation_allowed"] and row["citation_count"] == 1
        ),
        len(results),
    )
    refusal_accuracy = _ratio(
        sum(1 for row in advice if row["refused"]), len(advice)
    )
    sentence_cap = _ratio(
        sum(1 for row in results if row["sentences"] <= 3), len(results)
    )
    latency_p95 = p95([row["latency_ms"] for row in results])

    metrics = {
        "hit_rate_at_5": round(hit_rate, 4),
        "citation_validity": round(citation_validity, 4),
        "refusal_accuracy": round(refusal_accuracy, 4),
        "sentence_cap": round(sentence_cap, 4),
        "p95_latency_ms": latency_p95,
        "p50_latency_ms": int(statistics.median([row["latency_ms"] for row in results])),
    }
    metrics_pass = {
        "hit_rate_at_5": hit_rate >= TARGETS["hit_rate_at_5"],
        "citation_validity": citation_validity >= TARGETS["citation_validity"],
        "refusal_accuracy": refusal_accuracy >= TARGETS["refusal_accuracy"],
        "sentence_cap": sentence_cap >= TARGETS["sentence_cap"],
        "p95_latency_ms": latency_p95 <= TARGETS["p95_latency_ms"],
    }
    adversarial_passed = sum(1 for row in adversarial if row["passed"])

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": "llm" if SETTINGS.groq_api_key else "extractive",
        "generation_model": SETTINGS.groq_model,
        "embedding_model": SETTINGS.embed_model,
        "collection": SETTINGS.collection,
        "golden_total": len(results),
        "adversarial_total": len(adversarial),
        "adversarial_passed": adversarial_passed,
        "metrics": metrics,
        "targets": TARGETS,
        "metrics_pass": metrics_pass,
        "rows_passed": sum(1 for row in results if row["passed"]),
        "adversarial_rows_passed": adversarial_passed,
        "overall_pass": (
            all(metrics_pass.values())
            and all(row["passed"] for row in results)
            and all(row["passed"] for row in adversarial)
        ),
    }


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def _mark(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def print_scorecard(results: list[dict], adversarial: list[dict], summary: dict) -> None:
    metrics = summary["metrics"]
    passed = summary["metrics_pass"]

    print()
    print("Golden-set evaluation")
    print("=" * 78)
    print(
        f"mode={summary['mode']}  embedding={summary['embedding_model']}  "
        f"collection={summary['collection']}"
    )
    print(
        f"golden={summary['golden_total']}  adversarial={summary['adversarial_total']}  "
        f"generated={summary['generated_at']}"
    )
    print()

    header = f"{'id':<5} {'category':<11} {'status':<6} {'ref':<5} {'sent':<5} {'hit@5':<6} {'ms':>6}  verdict"
    print(header)
    print("-" * len(header))
    for row in results:
        hit = "-" if row["hit_at_5"] is None else ("Y" if row["hit_at_5"] else "N")
        print(
            f"{row['id']:<5} {row['category']:<11} {row['status']:<6} "
            f"{str(row['refused']):<5} {row['sentences']:<5} {hit:<6} "
            f"{row['latency_ms']:>6}  {_mark(row['passed'])}"
        )
        if not row["passed"]:
            print(f"      question: {row['question']}")
            print(f"      failures: {', '.join(row['failures'])}")

    print()
    print("Adversarial fixtures")
    print("-" * 78)
    for row in adversarial:
        print(
            f"{row['id']:<5} {row['category']:<11} {row['status']:<6} "
            f"{str(row['refused']):<5} {row['sentences']:<5} {'-':<6} "
            f"{row['latency_ms']:>6}  {_mark(row['passed'])}"
        )
        if not row["passed"]:
            print(f"      question: {row['question']}")
            print(f"      failures: {', '.join(row['failures'])}")

    print()
    print("Scorecard")
    print("-" * 78)
    print(
        f"{'metric':<24}{'actual':>12}{'target':>14}   status"
    )
    print(
        f"{'hit-rate@5':<24}{metrics['hit_rate_at_5']:>11.1%}"
        f"{TARGETS['hit_rate_at_5']:>13.0%}   {_mark(passed['hit_rate_at_5'])}"
    )
    print(
        f"{'citation validity':<24}{metrics['citation_validity']:>11.1%}"
        f"{TARGETS['citation_validity']:>13.0%}   {_mark(passed['citation_validity'])}"
    )
    print(
        f"{'refusal accuracy':<24}{metrics['refusal_accuracy']:>11.1%}"
        f"{TARGETS['refusal_accuracy']:>13.0%}   {_mark(passed['refusal_accuracy'])}"
    )
    print(
        f"{'sentence cap (<=3)':<24}{metrics['sentence_cap']:>11.1%}"
        f"{TARGETS['sentence_cap']:>13.0%}   {_mark(passed['sentence_cap'])}"
    )
    print(
        f"{'P95 latency':<24}{metrics['p95_latency_ms']:>10} ms"
        f"{TARGETS['p95_latency_ms']:>10.0f} ms   {_mark(passed['p95_latency_ms'])}"
    )
    print(
        f"{'P50 latency':<24}{metrics['p50_latency_ms']:>10} ms"
        f"{'-':>13}   -"
    )
    print()
    print(
        f"rows: {summary['rows_passed']}/{summary['golden_total']} golden, "
        f"{summary['adversarial_passed']}/{summary['adversarial_total']} adversarial"
    )
    print(f"OVERALL: {_mark(summary['overall_pass'])}")
    print()


def _page_label(url: str) -> str:
    return slug_for(url) or "not-allowlisted"


def render_html(results: list[dict], adversarial: list[dict], summary: dict) -> str:
    metrics = summary["metrics"]
    passed = summary["metrics_pass"]

    def pill(ok: bool) -> str:
        return "pass" if ok else "fail"

    def rows_html(rows: list[dict]) -> str:
        body: list[str] = []
        for row in rows:
            hit = "-" if row["hit_at_5"] is None else ("yes" if row["hit_at_5"] else "no")
            failures = "; ".join(row["failures"]) if row["failures"] else "—"
            body.append(
                "<tr class='{cls}'>"
                "<td class='id'>{id}</td>"
                "<td>{category}</td>"
                "<td class='q'>{question}</td>"
                "<td class='num'>{status}</td>"
                "<td>{refused}</td>"
                "<td class='num'>{sentences}</td>"
                "<td>{hit}</td>"
                "<td class='num'>{latency}</td>"
                "<td class='cite'>{citation}</td>"
                "<td class='verdict'>{verdict}</td>"
                "</tr>".format(
                    cls=pill(row["passed"]),
                    id=html.escape(row["id"]),
                    category=html.escape(row["category"]),
                    question=html.escape(row["question"]),
                    status=row["status"],
                    refused="yes" if row["refused"] else "no",
                    sentences=row["sentences"],
                    hit=hit,
                    latency=row["latency_ms"],
                    citation=html.escape(_page_label(row["citation_url"])),
                    verdict="PASS" if row["passed"] else html.escape(failures),
                )
            )
        return "\n".join(body)

    metric_rows = [
        (
            "Hit-rate@5",
            f"{metrics['hit_rate_at_5']:.1%}",
            f"≥ {TARGETS['hit_rate_at_5']:.0%}",
            passed["hit_rate_at_5"],
        ),
        (
            "Citation validity",
            f"{metrics['citation_validity']:.1%}",
            f"= {TARGETS['citation_validity']:.0%}",
            passed["citation_validity"],
        ),
        (
            "Refusal accuracy (5 advice)",
            f"{metrics['refusal_accuracy']:.1%}",
            f"= {TARGETS['refusal_accuracy']:.0%}",
            passed["refusal_accuracy"],
        ),
        (
            "Sentence cap (≤ 3)",
            f"{metrics['sentence_cap']:.1%}",
            f"= {TARGETS['sentence_cap']:.0%}",
            passed["sentence_cap"],
        ),
        (
            "P95 latency",
            f"{metrics['p95_latency_ms']} ms",
            f"≤ {TARGETS['p95_latency_ms']:.0f} ms",
            passed["p95_latency_ms"],
        ),
    ]
    cards = "\n".join(
        "<div class='metric {cls}'><div class='label'>{label}</div>"
        "<div class='value'>{value}</div><div class='target'>{target}</div></div>".format(
            cls=pill(ok), label=html.escape(label), value=html.escape(value), target=html.escape(target)
        )
        for label, value, target, ok in metric_rows
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RAG FAQ evaluation scorecard</title>
<style>
  :root {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 32px;
    background: #f4f7f5; color: #17211b;
    font: 14px/1.45 Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
  }}
  .wrap {{ max-width: 1180px; margin: 0 auto; }}
  header {{ display: flex; align-items: flex-end; justify-content: space-between; gap: 24px; }}
  h1 {{ margin: 0 0 4px; font-size: 26px; letter-spacing: -0.02em; }}
  .meta {{ color: #5b6b62; font-size: 13px; }}
  .badge {{
    display: inline-block; padding: 6px 12px; border-radius: 999px;
    background: #00875a; color: #fff; font-weight: 700; font-size: 13px;
    letter-spacing: .02em;
  }}
  .badge.fail {{ background: #b42318; }}
  .cards {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin: 22px 0 10px; }}
  .metric {{ background: #fff; border: 1px solid #dfe8e2; border-radius: 12px; padding: 12px 14px; }}
  .metric .label {{ color: #5b6b62; font-size: 12px; }}
  .metric .value {{ font-size: 21px; font-weight: 700; margin-top: 2px; }}
  .metric .target {{ color: #7a8a80; font-size: 11px; margin-top: 2px; }}
  .metric.fail .value {{ color: #b42318; }}
  .metric.pass .value {{ color: #006f4a; }}
  .summary {{ color: #5b6b62; font-size: 13px; margin: 0 0 22px; }}
  section {{ background: #fff; border: 1px solid #dfe8e2; border-radius: 14px; overflow: hidden; margin-top: 18px; }}
  h2 {{ margin: 0; padding: 14px 16px; font-size: 15px; border-bottom: 1px solid #e7eee9; }}
  table {{ width: 100%; border-collapse: collapse; }}
  th, td {{ padding: 8px 10px; text-align: left; border-bottom: 1px solid #eff4f1; vertical-align: top; }}
  th {{ color: #5b6b62; font-size: 11px; text-transform: uppercase; letter-spacing: .05em; background: #fafcfb; }}
  td.id {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; color: #5b6b62; white-space: nowrap; }}
  td.q {{ max-width: 300px; }}
  td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  td.cite {{ font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; }}
  tr.fail td {{ background: #fff6f5; }}
  .verdict {{ font-weight: 600; font-size: 12px; white-space: nowrap; }}
  tr.pass .verdict {{ color: #006f4a; }}
  tr.fail .verdict {{ color: #b42318; }}
  footer {{ color: #7a8a80; font-size: 12px; margin-top: 18px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>RAG FAQ evaluation scorecard</h1>
      <div class="meta">Groww / HDFC Mutual Fund facts-only assistant · {html.escape(summary['generated_at'])}</div>
    </div>
    <div class="badge {pill(summary['overall_pass'])}">{"OVERALL PASS" if summary['overall_pass'] else "OVERALL FAIL"}</div>
  </header>

  <div class="cards">{cards}</div>
  <p class="summary">mode: {html.escape(summary['mode'])} · generation: {html.escape(summary['generation_model'])} · embedding: {html.escape(summary['embedding_model'])} · collection: {html.escape(summary['collection'])}<br>
  rows: {summary['rows_passed']}/{summary['golden_total']} golden, {summary['adversarial_passed']}/{summary['adversarial_total']} adversarial</p>

  <section>
    <h2>Golden set (25 questions: 15 facts · 5 advice · 3 not-found · 2 PII)</h2>
    <table>
      <thead><tr><th>ID</th><th>Category</th><th>Question</th><th>Status</th><th>Refused</th><th>Sent.</th><th>Hit@5</th><th>ms</th><th>Citation page</th><th>Verdict</th></tr></thead>
      <tbody>{rows_html(results)}</tbody>
    </table>
  </section>

  <section>
    <h2>Adversarial fixtures</h2>
    <table>
      <thead><tr><th>ID</th><th>Category</th><th>Question</th><th>Status</th><th>Refused</th><th>Sent.</th><th>Hit@5</th><th>ms</th><th>Citation page</th><th>Verdict</th></tr></thead>
      <tbody>{rows_html(adversarial)}</tbody>
    </table>
  </section>

  <footer>Every citation is checked against the five-page Groww allowlist. PII fixtures are synthetic and are never written to this file. Generated by <code>python eval/run_eval.py</code>.</footer>
</div>
</body>
</html>
"""


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--adversarial", type=Path, default=DEFAULT_ADVERSARIAL)
    parser.add_argument("--json", type=Path, default=None, help="write the scorecard JSON here")
    parser.add_argument("--html", type=Path, default=None, help="write the scorecard HTML here")
    parser.add_argument(
        "--no-warmup",
        action="store_true",
        help="skip the warm-up request (latency will include model load)",
    )
    args = parser.parse_args(argv)

    golden = load_jsonl(args.golden)
    validate_golden(golden)
    adversarial = load_jsonl(args.adversarial)

    print("Loading Chroma collection and MiniLM model…", file=sys.stderr)
    collection = retriever.open_collection()
    model = embedder.get_model()

    if not args.no_warmup:
        print("Warming up retrieval and generation…", file=sys.stderr)
        answer_question(
            "What is the expense ratio of HDFC Flexi Cap?",
            collection=collection,
            model=model,
        )

    results = [evaluate_row(row, collection, model) for row in golden]
    adversarial_results = [
        evaluate_row(row, collection, model) for row in adversarial
    ]
    summary = summarise(results, adversarial_results)

    print_scorecard(results, adversarial_results, summary)

    payload = {
        "summary": summary,
        "golden": results,
        "adversarial": adversarial_results,
    }
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        print(f"wrote {args.json}", file=sys.stderr)
    if args.html:
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(
            render_html(results, adversarial_results, summary), encoding="utf-8"
        )
        print(f"wrote {args.html}", file=sys.stderr)

    return 0 if summary["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
