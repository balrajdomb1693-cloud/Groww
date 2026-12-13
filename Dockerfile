# syntax=docker/dockerfile:1
#
# Single-container build for Docker hosts (Render free, Hugging Face Spaces,
# Fly.io, ...). Serves the Next.js UI on $PORT (default 7860) and FastAPI on
# 127.0.0.1:8000.
#
# Two-stage backend build:
#   * "index" keeps the full toolchain (torch, Chroma) and rebuilds the 39-chunk
#     index from the five snapshotted pages, then exports the slim assets.
#   * "runtime" ships only FastAPI + ONNX Runtime + the precomputed matrix, so
#     the live process fits a 512 MB instance (torch alone maps ~300 MB).

# ---------- UI build ----------
FROM node:22-bookworm-slim AS ui
WORKDIR /ui
ENV NEXT_TELEMETRY_DISABLED=1 \
    NEXT_OUTPUT=standalone \
    BACKEND_URL=http://127.0.0.1:8000
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------- Index build (never shipped) ----------
FROM python:3.12-slim AS index

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/build/.cache/huggingface

WORKDIR /src

RUN pip install --index-url https://download.pytorch.org/whl/cpu torch

COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend/ backend/
# backend/data/raw ships in the context (see .dockerignore), so the index is
# built from the same five snapshotted pages every time - no live Groww fetch.
RUN mkdir -p backend/data/raw backend/data/chunks backend/data/embeddings backend/data/chroma \
    && cd backend \
    && python -m ingest.refresh \
    && python -m ingest.export_slim

# ---------- Runtime ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NEXT_TELEMETRY_DISABLED=1 \
    TOKENIZERS_PARALLELISM=false \
    OMP_NUM_THREADS=1 \
    EMBED_BACKEND=onnx \
    STORE_BACKEND=numpy \
    BACKEND_URL=http://127.0.0.1:8000 \
    PORT=7860

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

# Node is only needed to run the prebuilt Next standalone server.
COPY --from=ui /usr/local/bin/node /usr/local/bin/node

WORKDIR /app

COPY backend/requirements-slim.txt backend/requirements-slim.txt
RUN pip install -r backend/requirements-slim.txt

COPY backend/ backend/

# Generated assets: chunk text, precomputed vectors, ONNX encoder, index meta.
COPY --from=index /src/backend/data/chunks/ backend/data/chunks/
COPY --from=index /src/backend/data/slim/ backend/data/slim/
COPY --from=index /src/backend/data/models/ backend/data/models/
COPY --from=index /src/backend/data/index_meta.json backend/data/index_meta.json

# Prebuilt Next.js standalone server + static assets.
COPY --from=ui /ui/.next/standalone/ frontend/
COPY --from=ui /ui/.next/static/ frontend/.next/static/

COPY deploy/hf/start.sh /app/start.sh
RUN chmod +x /app/start.sh \
    && chmod -R a+rwX /app/backend/data /app/frontend/.next 2>/dev/null || true

EXPOSE 7860
CMD ["/app/start.sh"]
