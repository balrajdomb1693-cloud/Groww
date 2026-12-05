# Permanent hosting (Hugging Face Spaces)

The local demo only works while this PC is on, and a quick tunnel dies with it.
For a link that survives shutdown, deploy the same app to a free
[Hugging Face Space](https://huggingface.co/spaces) running Docker.

## Why Hugging Face Spaces

- Free CPU tier with ~16 GB RAM (MiniLM + Chroma need more than Render's 512 MB)
- One container serves both the Next.js UI and FastAPI; the UI proxies `/api/*`
- Public URL at `https://<user>-<space>.hf.space`
- Secrets are stored by the platform, never in the repo
- The Space is not deleted when idle; it sleeps and wakes on the next request

## One-time setup

1. Create a free account at https://huggingface.co/join (GitHub login works).
2. Create a **Write** token at https://huggingface.co/settings/tokens.
3. Log the CLI in from the project root:

```powershell
.\backend\venv\Scripts\huggingface-cli.exe login
```

Paste the token into the prompt (not into chat). Answer `n` if it asks to add
the token as a git credential.

## Deploy

```powershell
.\deploy\hf\deploy.ps1     # create Space, upload code, set secrets
.\deploy\hf\wait.ps1       # wait for the build, print and check the live URL
```

`deploy.ps1` reads `GROQ_API_KEY` and `GROQ_MODEL` from `backend\.env`, so the
live LLM works without re-entering the key. Add `-Token "hf_xxx"` to skip the
cached-login lookup, or `-GroqKey "gsk_xxx"` to override the key.

The first Docker build takes several minutes: it installs CPU torch,
sentence-transformers, and Chroma, then builds the index. Later restarts are
fast because everything is baked into the image.

## What is baked in

- `Dockerfile` builds the Next.js standalone server and the Python backend.
- `deploy/hf/start.sh` runs FastAPI on `127.0.0.1:8000` and Next on `$PORT` (7860).
- The five Groww pages are snapshotted from `backend/data/raw/*.html` into the
  Space repo and copied into the image, so `python -m ingest.refresh` builds the
  39-chunk Chroma index at image build time without a network fetch.
- The local `.env` is never uploaded; credentials come from Space secrets.

## Manual alternative

If you prefer the web UI:

1. Create a new Space: **Docker** SDK, **Blank** template, public.
2. Add secrets under **Settings -> Variables and secrets**:
   `GROQ_API_KEY`, `GROQ_MODEL`, `DEBUG_ENDPOINTS=false`, `RATE_LIMIT_PER_MIN=60`.
3. Upload the staged repository contents, or push to the Space git remote
   (`https://huggingface.co/spaces/<user>/<space>`).
4. Wait for the build, then open `https://<user>-<space>.hf.space`.

## Limits

- Free Spaces sleep after inactivity; the first request after a sleep wakes the
  container (roughly 30-60 seconds).
- All public traffic goes through Next, so the per-IP rate limit applies to the
  container as a whole. The deploy script sets it to 60/min.
- Groww page content is snapshotted at image build time. Redeploy to refresh.
- The Space is public. Do not add personal data to the corpus or logs.
