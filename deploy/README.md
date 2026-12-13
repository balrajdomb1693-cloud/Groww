# Permanent hosting

The local demo only works while this PC is on, and a quick Cloudflare tunnel
dies with it. For a link that survives shutdown, deploy the same app to a
hosted container.

Two options are supported. Option A is free and needs no card.

## Option A - Render free web service (recommended)

[Render](https://render.com) offers free Docker web services: 512 MB RAM,
0.1 CPU, 750 instance-hours/month. The service sleeps after 15 idle minutes and
wakes automatically on the next request (about 40-60 seconds).

### One-click deploy

1. Open <https://render.com/deploy?repo=https://github.com/balrajdomb1693-cloud/Groww>
2. Sign in with GitHub (free, no card).
3. Render reads `render.yaml` and asks for `GROQ_API_KEY`. Paste the value from
   `backend\.env` (`GROQ_API_KEY=gsk_...`).
4. Click **Deploy**. The first build takes ~5-10 minutes (torch is installed
   only in the throwaway build stage; the shipped image is torch-free).
5. The URL looks like `https://groww-mf-faq.onrender.com`.

The blueprint sets `DEBUG_ENDPOINTS=false`, generates a random `ADMIN_TOKEN`,
and raises the rate limit to 30/min. Re-deploys happen automatically when
`main` is pushed.

### Manual alternative (Render dashboard)

**New -> Web Service -> Public Git repository**, paste the repo URL, choose
**Docker**, plan **Free**, then add the environment variables from
`render.yaml`. Health check path: `/api/health`.

## Option B - Hugging Face Space (requires PRO)

Hugging Face used to host Docker Spaces on the free `cpu-basic` tier. That tier
now returns **402 Payment Required** for Docker/Gradio Spaces; only Static
Spaces are free. The scripts in `deploy/hf/` still work for a PRO account:

```powershell
$env:PYTHONIOENCODING = "utf-8"
.\backend\venv\Scripts\huggingface-cli.exe login
.\deploy\hf\deploy.ps1     # create Space, upload code, set secrets
.\deploy\hf\wait.ps1       # wait for the build, print and check the live URL
```

`deploy.ps1` reads `GROQ_API_KEY` and `GROQ_MODEL` from `backend\.env`. Pass
`-Token "hf_xxx"` or `-GroqKey "gsk_xxx"` to override, `-DryRun` to only stage.

## The slim runtime profile

The reference build uses torch + sentence-transformers + ChromaDB, which maps
roughly 600-900 MB of memory. That does not fit a 512 MB free instance, so the
image runs a torch-free profile of the same pipeline:

| Layer | Reference | Container |
| --- | --- | --- |
| Query encoder | `sentence_transformers` (torch) | `onnxruntime` + `tokenizers` on the same MiniLM weights |
| Vector store | ChromaDB (persistent) | `data/slim/embeddings.npy` (39x384 float32) + NumPy cosine |
| Chunk vectors | embedded with torch at ingest | embedded with the ONNX encoder at image build |

Both profiles use `all-MiniLM-L6-v2`; ONNX and torch vectors agree to
`min cosine = 1.000000` (checked by `python -m ingest.export_slim --check-torch`
and `tests/test_slim_backends.py`).

Selection is by environment variable, defaulting to `auto` (use torch/Chroma
when installed, otherwise the slim pair):

```text
EMBED_BACKEND=auto|torch|onnx
STORE_BACKEND=auto|chroma|numpy
```

Rebuild the slim assets locally (from `backend/`):

```powershell
.\venv\Scripts\python.exe -m ingest.refresh
.\venv\Scripts\python.exe -m ingest.export_slim --check-torch
```

Runtime memory measured on Windows: ~180 MB RSS / ~240 MB resident for the
FastAPI process, versus ~970 MB private for the torch build.

## What is baked in

- `Dockerfile` has three stages: Next.js standalone build, index build (torch,
  discarded), runtime (FastAPI + ONNX Runtime + prebuilt assets).
- `deploy/hf/start.sh` runs FastAPI on `127.0.0.1:8000` and Next on `$PORT`
  (Render sets it; the default is 7860).
- The five Groww pages are snapshotted in `backend/data/raw/*.html`, so
  `python -m ingest.refresh` builds the 39-chunk index at image build time
  without a live Groww fetch.
- No `.env` is uploaded; secrets come from the platform.

## Limits

- Free instances sleep after 15 idle minutes; the first request wakes the
  container (~40-60 s).
- All public traffic enters through Next, so the per-IP rate limit is shared by
  the whole container. The blueprint sets 30/min.
- Groww content is snapshotted at image build time. Redeploy to refresh.
- Free instances have an ephemeral filesystem; nothing is written at runtime.
- The Space/service is public. Do not add personal data to the corpus or logs.
