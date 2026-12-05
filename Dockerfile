# syntax=docker/dockerfile:1
#
# Single-container build for Hugging Face Spaces (or any Docker host).
# Serves the Next.js UI on $PORT (default 7860) and FastAPI on 127.0.0.1:8000.
# The Chroma index and the MiniLM model are baked in at build time so the
# container starts in seconds.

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

# ---------- Runtime ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NEXT_TELEMETRY_DISABLED=1 \
    ANONYMIZED_TELEMETRY=false \
    HF_HOME=/app/.cache/huggingface \
    SENTENCE_TRANSFORMERS_HOME=/app/.cache/sentence-transformers \
    BACKEND_URL=http://127.0.0.1:8000 \
    PORT=7860

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates libgomp1 libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Node is only needed to run the prebuilt Next standalone server.
COPY --from=ui /usr/local/bin/node /usr/local/bin/node

WORKDIR /app

# CPU-only torch keeps the image several GB smaller than the default CUDA wheel.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch

COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend/ backend/
# backend/data/raw ships in the context (see .dockerignore), so the index is
# built from the same five snapshotted pages every time - no network fetch and
# no dependency on Groww's anti-bot behaviour at build time.
RUN mkdir -p backend/data/raw backend/data/chunks backend/data/embeddings backend/data/chroma \
    && cd backend && python -m ingest.refresh

# Prebuilt Next.js standalone server + static assets.
COPY --from=ui /ui/.next/standalone/ frontend/
COPY --from=ui /ui/.next/static/ frontend/.next/static/

COPY deploy/hf/start.sh /app/start.sh
RUN chmod +x /app/start.sh \
    && chmod -R a+rwX /app/backend/data /app/frontend/.next /app/.cache 2>/dev/null || true

EXPOSE 7860
CMD ["/app/start.sh"]
