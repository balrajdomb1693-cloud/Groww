"""Shared data types for every RAG stage.

These dataclasses are the contracts between Loading, Chunking, Embedding,
Retrieval, and Generation (see architecture.md §6). They are intentionally
dependency-free so each stage can be imported and tested in isolation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

SectionName = Literal[
    "overview",
    "expense_ratio",
    "exit_load",
    "minimum_investment",
    "lock_in",
    "riskometer",
    "benchmark",
    "fund_manager",
    "aum",
    "amc_details",
    "how_to_invest",
    "statement_help",
    "other",
]

SourceType = Literal["amc_overview", "scheme_page"]


@dataclass(frozen=True)
class RawPage:
    """Output of the Loading stage (Stage 1)."""

    url: str
    html: str
    fetched_at: str
    status: int
    slug: str = ""

    @property
    def ok(self) -> bool:
        return self.status == 200 and bool(self.html)


@dataclass
class Section:
    """One heading-delimited block of a parsed page."""

    heading: str
    text: str
    section: SectionName = "other"
    is_table: bool = False


@dataclass
class ParsedDoc:
    """Output of the Parsing step; input to Chunking (Stage 2)."""

    url: str
    page_title: str
    scheme_name: str | None
    source_type: SourceType
    sections: list[Section] = field(default_factory=list)


@dataclass(frozen=True)
class Chunk:
    """Output of Chunking; unit stored in and retrieved from ChromaDB."""

    chunk_id: str
    url: str
    page_title: str
    scheme_name: str | None
    section: SectionName
    text: str
    last_updated: str

    def to_metadata(self) -> dict[str, str]:
        """Chroma metadata: string-only values, omit null scheme for the AMC page."""
        meta: dict[str, str] = {
            "url": self.url,
            "page_title": self.page_title,
            "section": self.section,
            "source_type": "amc_overview" if self.scheme_name is None else "scheme_page",
            "last_updated": self.last_updated,
        }
        if self.scheme_name is not None:
            meta["scheme_name"] = self.scheme_name
        return meta

    @classmethod
    def from_metadata(
        cls, document: str, metadata: dict[str, Any], chunk_id: str = ""
    ) -> "Chunk":
        return cls(
            chunk_id=chunk_id or str(metadata.get("chunk_id", "")),
            url=str(metadata.get("url", "")),
            page_title=str(metadata.get("page_title", "")),
            scheme_name=metadata.get("scheme_name") or None,
            section=metadata.get("section", "other"),  # type: ignore[arg-type]
            text=document,
            last_updated=str(metadata.get("last_updated", "")),
        )


@dataclass
class Hit:
    """One retrieval result with its cosine similarity in [0, 1]."""

    chunk: Chunk
    score: float

    def sort_key(self) -> tuple[float, str]:
        return (-self.score, self.chunk.chunk_id)


@dataclass
class Generated:
    """Raw output of the Generation stage, before validation."""

    answer: str
    source_url: str
    last_updated: str
    refused: bool = False
    mode: Literal["llm", "extractive", "template"] = "llm"


@dataclass
class AnswerResult:
    """Validated, response-ready answer (input to the API formatter)."""

    answer: str
    source_url: str
    last_updated: str
    refused: bool = False
    scheme: str | None = None
    intent: str = "other"
    metadata: dict[str, Any] = field(default_factory=dict)
