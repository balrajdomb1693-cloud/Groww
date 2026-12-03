"""Stage 1 — Loading.

Fetches exactly the five allowlisted Groww pages and caches their raw HTML
under ``backend/data/raw/<slug>.html``.

Hard rules (PRD §5.2, architecture.md §7):
  * Only URLs from ``config.ALLOWLIST`` are fetched.
  * The loader has no concept of a link: it never parses anchors and never
    follows a discovered URL.

Usage (from ``backend/``):
    python -m ingest.loader --force
    python -m ingest.loader --slug elss --slug mid_cap
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from config import ALLOWLIST, RAW_DIR, validate_allowlist
from ingest.schema import RawPage

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)

REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
    "Cache-Control": "no-cache",
}

DEFAULT_TIMEOUT_S = 15.0
MIN_PAGE_BYTES = 10_000

# Markers that usually indicate an anti-bot challenge page instead of content.
CHALLENGE_MARKERS = (
    "just a moment",
    "cf-challenge",
    "enable javascript and cookies",
    "checking your browser",
)


class LoadError(RuntimeError):
    """Raised when a page cannot be fetched or looks unusable."""


@dataclass(frozen=True)
class FetchResult:
    content: bytes
    status: int
    fetched_at: str


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, requests.HTTPError):
        response = exc.response
        code = response.status_code if response is not None else 0
        return code == 429 or code >= 500
    return isinstance(exc, (requests.ConnectionError, requests.Timeout))


@retry(
    retry=retry_if_exception(_retryable),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    reraise=True,
)
def _fetch_once(url: str, timeout: float) -> FetchResult:
    response = requests.get(url, headers=REQUEST_HEADERS, timeout=timeout)
    response.raise_for_status()
    return FetchResult(
        content=response.content,
        status=response.status_code,
        fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def _fetch(url: str, timeout: float = DEFAULT_TIMEOUT_S) -> FetchResult:
    """Fetch one URL with retries. Separated so tests can monkeypatch it."""
    result = _fetch_once(url, timeout)
    if len(result.content) < MIN_PAGE_BYTES:
        raise LoadError(
            f"Response too small ({len(result.content)} bytes) for {url}; "
            "possible block or empty page"
        )
    head = result.content[:4096].decode("utf-8", errors="ignore").lower()
    if any(marker in head for marker in CHALLENGE_MARKERS):
        raise LoadError(f"Anti-bot challenge page returned for {url}")
    return result


# --------------------------------------------------------------------------- #
# Cache helpers
# --------------------------------------------------------------------------- #
def cache_path(slug: str, cache_dir: Path | None = None) -> Path:
    return (cache_dir or RAW_DIR) / f"{slug}.html"


def _mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(
        path.stat().st_mtime, tz=timezone.utc
    ).isoformat(timespec="seconds")


def _read_cached(slug: str, url: str, path: Path) -> RawPage:
    return RawPage(
        url=url,
        html=path.read_text(encoding="utf-8", errors="replace"),
        fetched_at=_mtime_iso(path),
        status=200,
        slug=slug,
    )


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def load_all(
    allowlist: dict[str, str] | None = None,
    cache_dir: Path | None = None,
    *,
    force: bool = False,
    slugs: list[str] | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> list[RawPage]:
    """Load allowlisted pages, using the on-disk cache unless ``force``.

    Failures are skipped (with a printed reason) so one bad page does not
    discard the others; callers can inspect ``RawPage.ok`` / list length.
    """
    validate_allowlist()
    pages: list[RawPage] = []
    selected = allowlist or ALLOWLIST
    targets = {
        slug: url
        for slug, url in selected.items()
        if slugs is None or slug in slugs
    }

    unknown = set(slugs or []) - set(selected)
    if unknown:
        raise LoadError(f"Unknown slug(s): {', '.join(sorted(unknown))}")

    for slug, url in targets.items():
        path = cache_path(slug, cache_dir)
        path.parent.mkdir(parents=True, exist_ok=True)

        if path.exists() and not force:
            try:
                page = _read_cached(slug, url, path)
            except OSError as exc:  # unreadable cache -> refetch
                print(f"[warn] cache read failed for {slug}: {exc}")
            else:
                pages.append(page)
                print(f"[cache] {slug:<10} {len(page.html):>9} chars  {url}")
                continue

        try:
            result = _fetch(url, timeout=timeout)
        except (requests.RequestException, LoadError) as exc:
            print(f"[fail] {slug:<10} {exc}", file=sys.stderr)
            continue

        text = result.content.decode("utf-8", errors="replace")
        path.write_text(text, encoding="utf-8")
        page = RawPage(
            url=url,
            html=text,
            fetched_at=result.fetched_at,
            status=result.status,
            slug=slug,
        )
        pages.append(page)
        print(f"[ok]    {slug:<10} {len(text):>9} chars  {url}")

    return pages


def print_summary(pages: list[RawPage], expected: int = 5) -> None:
    print()
    print(f"{'slug':<10} {'status':>6} {'chars':>9}  {'fetched_at':<25} url")
    print("-" * 96)
    for page in pages:
        print(
            f"{page.slug:<10} {page.status:>6} {len(page.html):>9}  "
            f"{page.fetched_at:<25} {page.url}"
        )
    print("-" * 96)
    print(f"loaded {len(pages)}/{expected} pages")

    for page in pages:
        lowered = page.html[:200_000].lower()
        if "expense ratio" not in lowered:
            print(
                f"[warn] {page.slug}: 'Expense Ratio' not found in first 200k chars "
                "— page may be JS-rendered (see implementation.md P2 risk)"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch the 5 allowlisted Groww pages.")
    parser.add_argument("--force", action="store_true", help="Ignore cache and refetch")
    parser.add_argument(
        "--slug",
        action="append",
        choices=sorted(ALLOWLIST),
        help="Fetch only this slug (repeatable)",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    args = parser.parse_args(argv)

    pages = load_all(force=args.force, slugs=args.slug, timeout=args.timeout)
    expected = len(set(args.slug)) if args.slug else len(ALLOWLIST)
    print_summary(pages, expected=expected)
    return 0 if len(pages) == expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
