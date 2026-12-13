"""Central configuration for the Groww MF Facts-Only FAQ Assistant.

Everything that can vary between environments lives here, read from the
process environment (optionally seeded by backend/.env). The corpus allowlist
is deliberately **not** configurable: it is a module constant so the demo can
never accidentally index a page outside the five approved by the PRD.

Import as:  from config import SETTINGS, ALLOWLIST, is_allowlisted
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # python-dotenv is optional at import time so the module works pre-install
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - only hit before dependencies are installed

    def load_dotenv(*_args, **_kwargs):  # type: ignore[misc]
        return False


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
CHUNKS_DIR = DATA_DIR / "chunks"
EMBEDDINGS_DIR = DATA_DIR / "embeddings"
CHROMA_DIR = DATA_DIR / "chroma"
META_PATH = DATA_DIR / "index_meta.json"

# Slim (torch-free) deployment profile: precomputed chunk vectors plus an
# ONNX Runtime copy of the same MiniLM model. Used on hosts with 512 MB RAM.
SLIM_DIR = DATA_DIR / "slim"
SLIM_EMBEDDINGS = SLIM_DIR / "embeddings.npy"
ONNX_MODEL_DIR = DATA_DIR / "models" / "minilm-onnx"

load_dotenv(BASE_DIR / ".env")


# --------------------------------------------------------------------------- #
# Corpus allowlist (PRD §5.2) — hard-coded on purpose. Do not read from env.
# --------------------------------------------------------------------------- #
ALLOWLIST: dict[str, str] = {
    "amc": "https://groww.in/mutual-funds/amc/hdfc-mutual-funds",
    "large_cap": "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
    "flexi_cap": "https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth",
    "elss": "https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth",
    "mid_cap": "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
}

AMC_SLUG = "amc"
SCHEME_SLUGS: tuple[str, ...] = tuple(slug for slug in ALLOWLIST if slug != AMC_SLUG)
EXPECTED_PAGE_COUNT = len(ALLOWLIST)

# Embedding contract (all-MiniLM-L6-v2): fixed dimension and batch size.
EMBED_DIM = 384
EMBED_BATCH_SIZE = 32

# Human-readable titles used in citations and logs.
PAGE_TITLES: dict[str, str] = {
    "amc": "HDFC Mutual Fund — AMC Overview",
    "large_cap": "HDFC Large Cap Fund Direct Growth",
    "flexi_cap": "HDFC Flexi Cap Fund Direct Growth",
    "elss": "HDFC ELSS Tax Saver Fund Direct Plan Growth",
    "mid_cap": "HDFC Mid Cap Fund Direct Growth",
}

SCHEME_DISPLAY_NAMES: dict[str, str] = {
    slug: PAGE_TITLES[slug] for slug in SCHEME_SLUGS
}


# --------------------------------------------------------------------------- #
# Typed environment readers
# --------------------------------------------------------------------------- #
def _env_str(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else value.strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env_str(name, str(default)))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    return _env_str(name, "true" if default else "false").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = _env_str(name, "")
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Settings:
    """Runtime settings. Frozen so stages cannot mutate shared configuration."""

    # Generation
    groq_api_key: str = field(default_factory=lambda: _env_str("GROQ_API_KEY", ""))
    groq_model: str = field(default_factory=lambda: _env_str("GROQ_MODEL", "qwen/qwen3.8-27b"))
    temperature: float = field(default_factory=lambda: _env_float("LLM_TEMPERATURE", 0.15))
    llm_timeout_s: float = field(
        default_factory=lambda: _env_float("LLM_TIMEOUT_S", 6.0)
    )
    llm_max_tokens: int = field(
        default_factory=lambda: _env_int("LLM_MAX_TOKENS", 320)
    )

    # Embedding
    embed_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embed_revision: str = field(
        default_factory=lambda: _env_str("EMBED_REVISION", "main")
    )

    # Vector store
    chroma_dir: Path = CHROMA_DIR
    collection: str = "hdfc_mf_faq"
    top_k: int = field(default_factory=lambda: _env_int("TOP_K", 5))
    min_score: float = field(
        default_factory=lambda: _env_float("RETRIEVAL_MIN_SCORE", 0.30)
    )

    # Backends: "auto" uses torch + Chroma when installed and falls back to the
    # slim ONNX + numpy profile (see deploy/README.md).
    embed_backend: str = field(
        default_factory=lambda: _env_str("EMBED_BACKEND", "auto").lower()
    )
    store_backend: str = field(
        default_factory=lambda: _env_str("STORE_BACKEND", "auto").lower()
    )
    onnx_model_path: str = field(
        default_factory=lambda: _env_str(
            "ONNX_MODEL_PATH", str(ONNX_MODEL_DIR / "model.onnx")
        )
    )
    onnx_tokenizer_path: str = field(
        default_factory=lambda: _env_str(
            "ONNX_TOKENIZER_PATH", str(ONNX_MODEL_DIR / "tokenizer.json")
        )
    )
    slim_embeddings_path: Path = SLIM_EMBEDDINGS

    # Chunking
    chunk_tokens: int = field(default_factory=lambda: _env_int("CHUNK_TOKENS", 700))
    chunk_overlap: float = field(
        default_factory=lambda: _env_float("CHUNK_OVERLAP", 0.12)
    )

    # HTTP / API
    request_timeout_s: float = field(
        default_factory=lambda: _env_float("REQUEST_TIMEOUT_S", 8.0)
    )
    rate_limit_per_min: int = field(
        default_factory=lambda: _env_int("RATE_LIMIT_PER_MIN", 20)
    )
    max_question_chars: int = 500
    allowed_origins: list[str] = field(
        default_factory=lambda: _env_list("ALLOWED_ORIGINS", ["http://localhost:3000"])
    )
    admin_token: str = field(default_factory=lambda: _env_str("ADMIN_TOKEN", "dev-token"))
    debug_endpoints: bool = field(
        default_factory=lambda: _env_bool("DEBUG_ENDPOINTS", False)
    )


SETTINGS = Settings()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _normalise(url: str) -> str:
    return url.rstrip("/")


def is_allowlisted(url: str) -> bool:
    """True only for the five approved Groww URLs (trailing slash insensitive)."""
    return _normalise(url) in {_normalise(u) for u in ALLOWLIST.values()}


def title_for(url: str) -> str:
    """Citation title for an allowlisted URL, or '' when unknown."""
    for slug, candidate in ALLOWLIST.items():
        if _normalise(candidate) == _normalise(url):
            return PAGE_TITLES[slug]
    return ""


def slug_for(url: str) -> str:
    for slug, candidate in ALLOWLIST.items():
        if _normalise(candidate) == _normalise(url):
            return slug
    return ""


def _module_installed(name: str) -> bool:
    """True when an optional heavy dependency can be imported."""
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # pragma: no cover - broken installs
        return False


def resolve_embed_backend() -> str:
    """Return ``"torch"`` or ``"onnx"`` for the active environment."""
    choice = SETTINGS.embed_backend
    if choice == "auto":
        return "torch" if _module_installed("sentence_transformers") else "onnx"
    if choice not in {"torch", "onnx"}:
        raise ValueError(f"EMBED_BACKEND must be torch|onnx|auto, got {choice!r}")
    return choice


def resolve_store_backend() -> str:
    """Return ``"chroma"`` or ``"numpy"`` for the active environment."""
    choice = SETTINGS.store_backend
    if choice == "auto":
        return "chroma" if _module_installed("chromadb") else "numpy"
    if choice not in {"chroma", "numpy"}:
        raise ValueError(f"STORE_BACKEND must be chroma|numpy|auto, got {choice!r}")
    return choice


def validate_allowlist() -> None:
    """Fail fast if the hard-coded corpus drifts from the PRD."""
    if len(ALLOWLIST) != 5:
        raise ValueError(f"Expected 5 allowlisted URLs, found {len(ALLOWLIST)}")
    for slug, url in ALLOWLIST.items():
        if not url.startswith("https://groww.in/mutual-funds/"):
            raise ValueError(f"Non-Groww URL in allowlist: {slug} -> {url}")
    duplicates = len(set(map(_normalise, ALLOWLIST.values()))) != len(ALLOWLIST)
    if duplicates:
        raise ValueError("Duplicate URL in allowlist")


if __name__ == "__main__":  # manual self-check: python config.py
    validate_allowlist()
    print(f"allowlist ok: {EXPECTED_PAGE_COUNT} urls")
    print(f"model: {SETTINGS.groq_model}")
    print(f"chroma: {SETTINGS.chroma_dir}")
    print(f"groq key present: {bool(SETTINGS.groq_api_key)}")
