"""HTTP routes. Composition only — business rules live in ``rag/*``."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time

from fastapi import APIRouter, Header, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from api.observability import log_event
from api.schemas import (
    ChatMeta,
    ChatRequest,
    ChatResponse,
    Citation,
    DebugHit,
    DebugRetrieveResponse,
    ExamplesResponse,
    HealthDependencies,
    HealthResponse,
    RefreshResponse,
)
from config import ALLOWLIST, AMC_SLUG, SETTINGS, is_allowlisted, title_for
from ingest import indexer
from ingest.schema import AnswerResult, Hit
from rag import answer, guards, retriever

router = APIRouter()

EXAMPLES: tuple[str, ...] = (
    "Expense ratio of HDFC Flexi Cap?",
    "ELSS lock-in?",
    "Minimum SIP for HDFC Mid Cap?",
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _normalise_question(text: str) -> str:
    return " ".join((text or "").split())


def _client_key(request: Request) -> str:
    client = request.client
    return client.host if client and client.host else "unknown"


def _collection(request: Request):
    return getattr(request.app.state, "collection", None)


def _embed_model(request: Request):
    return getattr(request.app.state, "embed_model", None)


def _citation_for(result: AnswerResult) -> Citation:
    url = result.source_url
    if not is_allowlisted(url):
        # Defense in depth: never emit a citation outside the five pages.
        url = ALLOWLIST[AMC_SLUG]
    title = title_for(url) or str(
        (result.metadata or {}).get("citation_title") or url
    )
    return Citation(title=title, url=url)


def _to_response(result: AnswerResult, latency_ms: int) -> ChatResponse:
    metadata = result.metadata or {}
    mode = metadata.get("mode")
    return ChatResponse(
        answer=result.answer,
        citations=[_citation_for(result)],
        last_updated=result.last_updated,
        refused=result.refused,
        meta=ChatMeta(
            scheme=result.scheme,
            intent=str(result.intent or "other"),
            latency_ms=latency_ms,
            mode=str(mode) if mode else None,
            not_found=bool(metadata.get("not_found")),
            mixed=bool(metadata.get("mixed")),
            chunks=[str(chunk) for chunk in metadata.get("chunks") or []],
            scores=[float(score) for score in metadata.get("scores") or []],
            timings={
                str(key): int(value)
                for key, value in (metadata.get("timings") or {}).items()
            },
        ),
    )


def _pii_detail(categories: object) -> str:
    cats = [str(item) for item in categories] if isinstance(categories, list) else []
    return guards.pii_refusal(cats) if cats else (
        "I can't process messages containing personal information. "
        "Please remove it and ask your fund question again."
    )


def _dependency_error(event: str, exc: BaseException) -> HTTPException:
    log_event(
        event,
        level=logging.ERROR,
        error_type=type(exc).__name__,
        exc_info=True,
    )
    return HTTPException(
        503, "The answer service is temporarily unavailable. Please retry."
    )


# --------------------------------------------------------------------------- #
# Chat
# --------------------------------------------------------------------------- #
@router.post("/chat", response_model=ChatResponse)
async def chat(payload: ChatRequest, request: Request) -> ChatResponse:
    started = time.perf_counter()
    question = _normalise_question(payload.question)

    # 400 — body shape / length. The value is never echoed back.
    if not question or len(question) > SETTINGS.max_question_chars:
        raise HTTPException(400, "Invalid question")

    # 422 — PII runs before the rate limiter and before any embedding or LLM.
    categories = guards.detect_pii(question)
    if categories:
        log_event("chat_pii_rejected", question_chars=len(question))
        raise HTTPException(422, detail=_pii_detail(categories))

    # 429 — per-client fixed window.
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None and not limiter.allow(_client_key(request)):
        log_event("chat_rate_limited")
        raise HTTPException(
            429,
            "Too many requests. Please retry shortly.",
            headers={"Retry-After": "60"},
        )

    # Guards, retrieval, generation, and validation all live in the pipeline.
    # Advice/injection short-circuit there before the embedding model loads.
    try:
        result = await asyncio.wait_for(
            run_in_threadpool(
                answer.answer_question,
                question,
                collection=_collection(request),
                model=_embed_model(request),
            ),
            timeout=SETTINGS.request_timeout_s,
        )
    except asyncio.TimeoutError:
        log_event(
            "chat_timeout",
            level=logging.ERROR,
            ms=int((time.perf_counter() - started) * 1000),
        )
        raise HTTPException(
            503, "The answer service timed out. Please retry."
        ) from None
    except (RuntimeError, OSError) as exc:
        raise _dependency_error("chat_dependency_error", exc) from None
    except Exception as exc:  # unexpected bug: generic 500, no internals
        log_event(
            "chat_unexpected_error",
            level=logging.ERROR,
            error_type=type(exc).__name__,
            exc_info=True,
        )
        raise HTTPException(500, "An unexpected error occurred.") from None

    metadata = result.metadata or {}
    if metadata.get("status") == 422:  # defensive: pipeline already rejected
        raise HTTPException(422, detail=_pii_detail(metadata.get("pii")))

    latency_ms = int((time.perf_counter() - started) * 1000)
    response = _to_response(result, latency_ms)

    log_event(
        "chat_answer",
        ms=latency_ms,
        status=200,
        mode=response.meta.mode,
        refused=response.refused,
        scheme=response.meta.scheme,
        intent=response.meta.intent,
        chunk_ids=response.meta.chunks,
        timings=response.meta.timings,
    )
    return response


# --------------------------------------------------------------------------- #
# Health / examples
# --------------------------------------------------------------------------- #
@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    meta = indexer.read_meta()
    collection = _collection(request)
    embedding_ready = _embed_model(request) is not None

    chunks = int(meta.get("chunk_count") or 0)
    chroma_ready = False
    if collection is not None:
        try:
            chunks = int(await run_in_threadpool(collection.count))
            chroma_ready = True
        except Exception:
            chroma_ready = False

    dependencies = HealthDependencies(
        chroma=chroma_ready,
        embedding=embedding_ready,
        groq_key=bool(SETTINGS.groq_api_key),
    )
    return HealthResponse(
        status="ok" if chroma_ready and embedding_ready else "degraded",
        chunks=chunks,
        model=SETTINGS.groq_model,
        built_at=str(meta.get("built_at") or ""),
        embedding_model=str(meta.get("model") or SETTINGS.embed_model),
        collection=str(meta.get("collection") or SETTINGS.collection),
        debug_endpoints=bool(SETTINGS.debug_endpoints),
        dependencies=dependencies,
    )


@router.get("/examples", response_model=ExamplesResponse)
async def examples() -> ExamplesResponse:
    return ExamplesResponse(examples=list(EXAMPLES))


# --------------------------------------------------------------------------- #
# Debug retrieval (gated)
# --------------------------------------------------------------------------- #
@router.get("/debug/retrieve", response_model=DebugRetrieveResponse)
async def debug_retrieve(
    request: Request, q: str = Query(default="")
) -> DebugRetrieveResponse:
    if not SETTINGS.debug_endpoints:
        raise HTTPException(404, "Not found")

    question = _normalise_question(q)
    if not question or len(question) > SETTINGS.max_question_chars:
        raise HTTPException(400, "Invalid question")

    categories = guards.detect_pii(question)
    if categories:
        raise HTTPException(422, detail=_pii_detail(categories))

    scheme = guards.resolve_scheme(question)
    intent = retriever.detect_intent(question)
    try:
        hits: list[Hit] = await run_in_threadpool(
            retriever.retrieve,
            question,
            scheme=scheme,
            intent=intent,
            collection=_collection(request),
            model=_embed_model(request),
        )
    except (RuntimeError, OSError) as exc:
        raise _dependency_error("debug_retrieve_dependency_error", exc) from None

    return DebugRetrieveResponse(
        query=question,
        scheme=scheme,
        intent=intent,
        hits=[
            DebugHit(
                chunk_id=hit.chunk.chunk_id,
                section=hit.chunk.section,
                score=round(hit.score, 4),
                url=hit.chunk.url,
                scheme=hit.chunk.scheme_name or AMC_SLUG,
                title=hit.chunk.page_title,
            )
            for hit in hits
        ],
    )


# --------------------------------------------------------------------------- #
# Admin refresh (token-gated)
# --------------------------------------------------------------------------- #
def refresh_index(*args, **kwargs):
    """Lazy wrapper around ``ingest.refresh``.

    The slim runtime image (FastAPI + ONNX Runtime only) does not ship the
    offline ingest toolchain, so the import happens on first use instead of at
    module import time.
    """
    from ingest.refresh import refresh

    return refresh(*args, **kwargs)


@router.post("/admin/refresh", response_model=RefreshResponse)
async def admin_refresh(
    request: Request,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> RefreshResponse:
    if not x_admin_token or not secrets.compare_digest(
        x_admin_token, SETTINGS.admin_token
    ):
        raise HTTPException(
            401,
            "Invalid admin token",
            headers={"WWW-Authenticate": "X-Admin-Token"},
        )

    lock = getattr(request.app.state, "refresh_lock", None)
    acquired = False
    if lock is not None:
        acquired = lock.acquire(blocking=False)
        if not acquired:
            raise HTTPException(429, "A refresh is already in progress.")

    started = time.perf_counter()
    try:
        try:
            rc = await run_in_threadpool(refresh_index)
        except (RuntimeError, OSError) as exc:
            raise _dependency_error("admin_refresh_dependency_error", exc) from None
        except Exception as exc:
            log_event(
                "admin_refresh_unexpected_error",
                level=logging.ERROR,
                error_type=type(exc).__name__,
                exc_info=True,
            )
            raise HTTPException(500, "An unexpected error occurred.") from None

        if rc != 0:
            raise HTTPException(503, "Index refresh failed. Please retry.")

        meta = indexer.read_meta()
        try:
            request.app.state.collection = await run_in_threadpool(
                retriever.open_collection
            )
        except Exception:
            # Health will report the degraded state; the rebuilt files remain.
            pass

        chunks = int(meta.get("chunk_count") or 0)
        log_event(
            "admin_refresh",
            ms=int((time.perf_counter() - started) * 1000),
            status=200,
            chunk_ids=[],
        )
        return RefreshResponse(
            rebuilt=True,
            chunks=chunks,
            built_at=str(meta.get("built_at") or ""),
        )
    finally:
        if acquired:
            lock.release()
