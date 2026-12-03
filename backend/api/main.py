"""FastAPI application factory and process wiring.

Run from ``backend/``:

    uvicorn api.main:app --reload --port 8000

The lifespan hook loads MiniLM and opens the persistent Chroma collection once,
so the first user question does not pay the model-load cost. A failed warm-up
does not stop the process: the API stays up, ``/api/health`` reports
``degraded``, and ``/api/chat`` returns ``503`` until the dependency recovers.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.middleware import (
    MAX_BODY_BYTES,
    BodySizeLimitMiddleware,
    RateLimiter,
    RequestContextMiddleware,
)
from api.observability import configure_logging, log_event
from api.routes import router
from config import SETTINGS
from rag import embedder, retriever


async def _warmup(app: FastAPI) -> None:
    started = time.perf_counter()

    try:
        app.state.embed_model = await run_in_threadpool(embedder.get_model)
        log_event(
            "warmup_embedding",
            stage="embedding",
            ms=int((time.perf_counter() - started) * 1000),
            status=200,
        )
    except Exception as exc:  # keep serving; health/chat report the failure
        app.state.embed_model = None
        app.state.startup_error = f"embedding:{type(exc).__name__}"
        log_event(
            "warmup_embedding_failed",
            stage="embedding",
            level=logging.ERROR,
            error_type=type(exc).__name__,
            exc_info=True,
        )

    collection_started = time.perf_counter()
    try:
        app.state.collection = await run_in_threadpool(retriever.open_collection)
        log_event(
            "warmup_chroma",
            stage="retrieval",
            ms=int((time.perf_counter() - collection_started) * 1000),
            status=200,
        )
    except Exception as exc:
        app.state.collection = None
        app.state.startup_error = (
            f"{app.state.startup_error + ',' if app.state.startup_error else ''}"
            f"chroma:{type(exc).__name__}"
        )
        log_event(
            "warmup_chroma_failed",
            stage="retrieval",
            level=logging.ERROR,
            error_type=type(exc).__name__,
            exc_info=True,
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    if getattr(app.state, "warmup", True):
        await _warmup(app)
    yield


def create_app(
    *,
    warmup: bool = True,
    rate_limit_per_min: int | None = None,
) -> FastAPI:
    """Build an app. Tests pass ``warmup=False`` to skip model loading."""
    configure_logging()

    app = FastAPI(
        title="Groww MF Facts-Only FAQ API",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.warmup = warmup
    app.state.embed_model = None
    app.state.collection = None
    app.state.startup_error = None
    app.state.rate_limiter = RateLimiter(
        SETTINGS.rate_limit_per_min
        if rate_limit_per_min is None
        else rate_limit_per_min
    )
    app.state.refresh_lock = threading.Lock()

    # Addition order is inner -> outer in Starlette: CORS ends up outermost so
    # error responses still carry the configured origin headers.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_BODY_BYTES)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(SETTINGS.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Request-ID", "X-Admin-Token"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )

    app.include_router(router, prefix="/api")

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Contract uses 422 only for PII, so malformed transport is a 400.
        # Never echo the submitted value or Pydantic's input payload.
        log_event("request_invalid", status=400, error_type=type(exc).__name__)
        return JSONResponse(status_code=400, content={"detail": "Invalid request body"})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled_error(_request: Request, exc: Exception) -> JSONResponse:
        log_event(
            "unhandled_error",
            level=logging.ERROR,
            error_type=type(exc).__name__,
            exc_info=True,
        )
        return JSONResponse(
            status_code=500, content={"detail": "An unexpected error occurred."}
        )

    return app


app = create_app()
