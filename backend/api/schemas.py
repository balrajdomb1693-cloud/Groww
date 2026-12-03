"""Pydantic contracts for the HTTP API (architecture.md §10).

These models are deliberately thin: the pipeline owns the business rules, the
API only validates transport shape and formats the validated answer.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    """Body of ``POST /api/chat``.

    Length and emptiness are checked in the route so every invalid question
    returns the contract's ``400`` rather than FastAPI's default ``422``.
    """

    model_config = ConfigDict(extra="ignore")

    question: str = ""


class Citation(BaseModel):
    """Exactly one official Groww page per answer."""

    title: str
    url: str


class ChatMeta(BaseModel):
    """Debug-friendly answer metadata. Safe to expose; never contains PII."""

    model_config = ConfigDict(extra="allow")

    scheme: str | None = None
    intent: str = "other"
    latency_ms: int = 0
    mode: str | None = None
    not_found: bool = False
    mixed: bool = False
    chunks: list[str] = Field(default_factory=list)
    scores: list[float] = Field(default_factory=list)
    timings: dict[str, int] = Field(default_factory=dict)


class ChatResponse(BaseModel):
    """Answer object from PRD §9 / architecture.md §10."""

    answer: str
    citations: list[Citation]
    last_updated: str
    refused: bool = False
    meta: ChatMeta = Field(default_factory=ChatMeta)


class HealthDependencies(BaseModel):
    """Boolean-only dependency status; never includes secret values."""

    chroma: bool
    embedding: bool
    groq_key: bool


class HealthResponse(BaseModel):
    """``GET /api/health`` — liveness plus index/dependency status."""

    status: Literal["ok", "degraded"]
    chunks: int
    model: str
    built_at: str
    embedding_model: str
    collection: str
    debug_endpoints: bool
    dependencies: HealthDependencies


class ExamplesResponse(BaseModel):
    """``GET /api/examples`` — the three empty-state chips."""

    examples: list[str]


class DebugHit(BaseModel):
    """One retrieval hit for the gated debug endpoint."""

    chunk_id: str
    section: str
    score: float
    url: str
    scheme: str
    title: str


class DebugRetrieveResponse(BaseModel):
    """``GET /api/debug/retrieve`` — retrieval transparency for demos."""

    query: str
    scheme: str | None = None
    intent: str
    hits: list[DebugHit]


class RefreshResponse(BaseModel):
    """``POST /api/admin/refresh`` — rebuild result."""

    rebuilt: bool
    chunks: int
    built_at: str
