"""Phase 1 unit tests — loader cache behaviour and corpus lock-down."""

from __future__ import annotations

import inspect

import pytest

from config import ALLOWLIST
from ingest import loader
from ingest.loader import FetchResult, load_all


def test_allowlist_is_exactly_five_groww_urls() -> None:
    assert len(ALLOWLIST) == 5
    assert len(set(ALLOWLIST.values())) == 5
    for url in ALLOWLIST.values():
        assert url.startswith("https://groww.in/mutual-funds/")


def test_loader_has_no_link_following_surface() -> None:
    """The loader must not even contain the vocabulary of crawling."""
    source = inspect.getsource(loader).lower()
    assert "urljoin" not in source
    assert "href" not in source
    assert "beautifulsoup" not in source


def test_load_all_uses_cache_on_second_run(tmp_path, monkeypatch) -> None:
    calls = {"n": 0}
    payload = b"<html><body>" + b"Expense Ratio " + b"x" * 20_000 + b"</body></html>"

    def fake_fetch(url: str, timeout: float = 15.0) -> FetchResult:
        calls["n"] += 1
        return FetchResult(
            content=payload, status=200, fetched_at="2026-12-02T00:00:00+00:00"
        )

    monkeypatch.setattr(loader, "_fetch", fake_fetch)

    first = load_all(cache_dir=tmp_path, force=True)
    assert len(first) == 5
    assert calls["n"] == 5
    assert all(page.ok for page in first)
    assert len(list(tmp_path.glob("*.html"))) == 5

    second = load_all(cache_dir=tmp_path)
    assert len(second) == 5
    assert calls["n"] == 5, "second run must not hit the network"
    assert all(page.status == 200 for page in second)
    assert all(page.html for page in second)


def test_unknown_slug_is_rejected(tmp_path) -> None:
    with pytest.raises(loader.LoadError):
        load_all(cache_dir=tmp_path, slugs=["not_a_scheme"])


def test_fetch_rejects_tiny_responses(monkeypatch) -> None:
    monkeypatch.setattr(
        loader,
        "_fetch_once",
        lambda url, timeout: FetchResult(content=b"tiny", status=200, fetched_at="now"),
    )
    with pytest.raises(loader.LoadError):
        loader._fetch("https://groww.in/mutualfunds/x")


def test_fetch_detects_challenge_page(monkeypatch) -> None:
    body = b"<html><body>Just a moment... checking your browser</body></html>"
    monkeypatch.setattr(
        loader,
        "_fetch_once",
        lambda url, timeout: FetchResult(
            content=body + b" " * 20_000, status=200, fetched_at="now"
        ),
    )
    with pytest.raises(loader.LoadError):
        loader._fetch("https://groww.in/mutualfunds/x")
