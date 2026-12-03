"""Stage 2b — Chunking.

Splits parsed sections into retrieval units, preserving the rules from
architecture.md §7.2:

* heading-aware: every chunk keeps its page title + section heading prefix;
* table-safe: table sections are never split, even if long;
* ~700 words by default with 12 % overlap, configurable via config/env;
* deterministic chunk IDs (sha1 of url + section + heading + index);
* each chunk carries citation metadata (url, scheme, section, last_updated).

Usage (from ``backend/``):
    python -m ingest.chunker
    python -m ingest.chunker --size 500 --overlap 0.15
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from config import ALLOWLIST, CHUNKS_DIR, SETTINGS
from ingest import loader, parser
from ingest.schema import Chunk, ParsedDoc, Section

REQUIRED_SCHEME_SECTIONS = (
    "expense_ratio",
    "exit_load",
    "minimum_investment",
    "lock_in",
    "benchmark",
    "aum",
    "riskometer",
    "fund_manager",
)


# --------------------------------------------------------------------------- #
# Splitting
# --------------------------------------------------------------------------- #
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def split_text(text: str, size: int, overlap: float) -> list[str]:
    """Split text into word-bounded pieces of ~``size`` words with overlap.

    Splits on sentence/list boundaries so facts are never cut mid-sentence.
    A single oversized sentence is kept whole rather than truncated.
    """
    text = "\n".join(
        _clean(line) for line in text.splitlines() if _clean(line)
    )
    if not text:
        return []
    if len(text.split()) <= size:
        return [text]

    units = [u.strip() for u in _SENTENCE_SPLIT.split(text) if u.strip()]
    pieces: list[str] = []
    current: list[str] = []
    current_words = 0
    overlap_target = max(1, int(size * overlap))

    for unit in units:
        unit_words = len(unit.split())
        if current and current_words + unit_words > size:
            pieces.append(" ".join(current))
            carry: list[str] = []
            carried = 0
            for previous in reversed(current):
                previous_words = len(previous.split())
                if carried + previous_words > overlap_target:
                    break
                carry.insert(0, previous)
                carried += previous_words
            current = carry
            current_words = carried
        current.append(unit)
        current_words += unit_words

    if current:
        pieces.append(" ".join(current))

    # Remove empties and accidental duplicates created by overlap.
    seen: set[str] = set()
    unique: list[str] = []
    for piece in pieces:
        piece = _clean(piece)
        if piece and piece not in seen:
            seen.add(piece)
            unique.append(piece)
    return unique


def _chunk_id(url: str, section: str, heading: str, index: int) -> str:
    raw = f"{url}|{section}|{heading}|{index}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


def _last_updated(doc: ParsedDoc, fetched_at: str) -> str:
    match = re.match(r"(\d{4}-\d{2}-\d{2})", fetched_at or "")
    return match.group(1) if match else ""


def chunk_doc(
    doc: ParsedDoc,
    *,
    fetched_at: str = "",
    size: int | None = None,
    overlap: float | None = None,
) -> list[Chunk]:
    size = size or SETTINGS.chunk_tokens
    overlap = SETTINGS.chunk_overlap if overlap is None else overlap
    updated = _last_updated(doc, fetched_at)
    chunks: list[Chunk] = []
    seen_text: set[str] = set()

    for section in doc.sections:
        body = "\n".join(
            _clean(line) for line in section.text.splitlines() if _clean(line)
        )
        if not body:
            continue
        pieces = [body] if section.is_table else split_text(body, size, overlap)
        for index, piece in enumerate(pieces):
            text = f"{doc.page_title} — {section.heading}\n{piece}"
            if text in seen_text:
                continue
            seen_text.add(text)
            chunks.append(
                Chunk(
                    chunk_id=_chunk_id(doc.url, section.section, section.heading, index),
                    url=doc.url,
                    page_title=doc.page_title,
                    scheme_name=doc.scheme_name,
                    section=section.section,
                    text=text,
                    last_updated=updated,
                )
            )
    return chunks


def chunk_all(
    docs: list[ParsedDoc],
    pages_by_url: dict[str, str] | None = None,
    *,
    size: int | None = None,
    overlap: float | None = None,
) -> list[Chunk]:
    pages_by_url = pages_by_url or {}
    chunks: list[Chunk] = []
    for doc in docs:
        chunks.extend(
            chunk_doc(
                doc,
                fetched_at=pages_by_url.get(doc.url, ""),
                size=size,
                overlap=overlap,
            )
        )
    return chunks


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def write_outputs(chunks: list[Chunk], out_dir: Path = CHUNKS_DIR) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "chunks.jsonl"
    with jsonl.open("w", encoding="utf-8") as handle:
        for item in chunks:
            record = {
                "chunk_id": item.chunk_id,
                "url": item.url,
                "page_title": item.page_title,
                "scheme_name": item.scheme_name,
                "section": item.section,
                "text": item.text,
                "last_updated": item.last_updated,
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    grouped: dict[str, list[Chunk]] = {}
    for item in chunks:
        grouped.setdefault(item.url, []).append(item)
    for url, items in grouped.items():
        slug = next((s for s, u in ALLOWLIST.items() if u == url), "page")
        lines = [f"# {items[0].page_title}", f"Source: {url}", ""]
        for item in items:
            lines.append(f"## [{item.section}] {item.text.splitlines()[0]}")
            lines.append("")
            lines.append(item.text)
            lines.append("")
        (out_dir / f"{slug}.md").write_text("\n".join(lines), encoding="utf-8")


def print_stats(chunks: list[Chunk], docs: list[ParsedDoc]) -> None:
    print()
    print(f"{'page':<28} {'scheme':<10} {'chunks':>7}")
    print("-" * 50)
    for doc in docs:
        count = sum(1 for item in chunks if item.url == doc.url)
        print(f"{doc.page_title[:27]:<28} {doc.scheme_name or 'amc':<10} {count:>7}")
    print("-" * 50)
    print(f"total chunks: {len(chunks)}")

    histogram: dict[str, int] = {}
    for item in chunks:
        histogram[item.section] = histogram.get(item.section, 0) + 1
    print("\nsections:", ", ".join(f"{k}={v}" for k, v in sorted(histogram.items())))

    for doc in docs:
        if doc.scheme_name is None:
            continue
        present = {c.section for c in chunks if c.url == doc.url}
        missing = [s for s in REQUIRED_SCHEME_SECTIONS if s not in present]
        if missing:
            print(f"[warn] {doc.scheme_name}: missing sections {missing}")

    longest = max((len(c.text.split()) for c in chunks), default=0)
    print(f"longest chunk: {longest} words")


def main(argv: list[str] | None = None) -> int:
    arg_parser = argparse.ArgumentParser(description="Parse cached pages and build chunks.")
    arg_parser.add_argument("--size", type=int, default=SETTINGS.chunk_tokens)
    arg_parser.add_argument("--overlap", type=float, default=SETTINGS.chunk_overlap)
    args = arg_parser.parse_args(argv)

    pages = loader.load_all()
    if not pages:
        print("[fail] no pages loaded; run `python -m ingest.loader --force`")
        return 1

    docs = parser.parse_all(pages)
    fetched = {page.url: page.fetched_at for page in pages}
    chunks = chunk_all(docs, fetched, size=args.size, overlap=args.overlap)
    write_outputs(chunks)
    print_stats(chunks, docs)
    print(f"\nwrote {CHUNKS_DIR / 'chunks.jsonl'}")
    print(f"wrote per-page markdown in {CHUNKS_DIR}")
    return 0 if chunks else 1


if __name__ == "__main__":
    raise SystemExit(main())
