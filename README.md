# rag-faq — Groww MF Facts-Only FAQ Assistant

RAG demo that answers factual questions about five HDFC Mutual Fund pages on
Groww, with exactly one citation per answer and no investment advice.

**Status:** Phases 0–9 complete (skeleton, loader, parser + chunker, embeddings + Chroma index, retriever, guardrails, generator + validator + answer CLI, FastAPI layer, Next.js chat UI, golden-set evaluation) plus the Phase 10 demo pass (one-command launcher, 53 API checks, refreshed screenshots and contact sheet). See `../implementation.md` for the phase plan.

## Layout

```
backend/
  config.py          # allowlist + settings (single source of truth)
  api/               # FastAPI: schemas, routes, middleware, logging
  ingest/            # loading, parsing, chunking, embedding, indexing
  rag/               # retrieval, guards, generation, validation, answer
  eval/              # golden set, adversarial fixtures, scorecard runner
  tests/             # 323 hermetic tests
  data/              # generated artefacts (gitignored)
frontend/
  app/               # Next.js App Router shell + design system
  components/        # ChatPage, MessageList, Bubble, CitationCard, Composer…
  lib/               # API client, reducer, allowlist, PII pre-check
  scripts/           # screenshot + end-to-end UI verification
  screenshots/       # demo artefacts (empty, answered, refused, privacy, mobile)
demo/
  start-demo.ps1     # ports, build, API + UI, health wait, browser, checklist
  stop-demo.ps1      # stop a -NoWait run
  verify-demo.ps1    # 53-check API acceptance transcript
  make-contact-sheet.ps1
  README.md          # five-minute demo script
  screenshots/       # contact sheet (empty, answered, refused, mobile)
  evidence/          # logs, servers.json, api-demo.txt
Dockerfile           # single image: Next standalone UI + FastAPI + baked index
deploy/
  hf/deploy.ps1      # create/update a Hugging Face Docker Space and set secrets
  hf/wait.ps1        # wait for the Space build, then verify /api/health
  README.md          # hosting notes and limits
```

## Prerequisites

- Python 3.11+ (3.12 recommended)
- Node.js 20.9+ for the chat UI (built and verified with Node 26)
- A Groq API key (optional; answer stage falls back to deterministic extraction when missing)

## Quickstart (after Phase 1+ modules exist)

```powershell
cd backend
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python config.py                 # self-check: 5 urls
python -m ingest.refresh         # Phase 1-3
python -m rag.retriever "Minimum SIP for HDFC Mid Cap?" --explain   # Phase 4
python -m rag.guards "Should I buy HDFC Flexi Cap?"                # Phase 5
python -m rag.answer "What is the exit load of HDFC Mid Cap?"      # Phase 6
uvicorn api.main:app --reload    # Phase 7 (leave running on :8000)
```

In a second terminal:

```powershell
cd frontend
npm install
npm run dev                      # Phase 8 (http://localhost:3000)
```

## One-command demo

For a packaged five-minute run, use the launcher from the project root. This
assumes the backend venv and `frontend/node_modules` already exist, so run the
Quickstart installs once first.

```powershell
.\demo\start-demo.ps1
```

It resolves the bundled Python venv and Node runtime, refuses to start on busy
ports, builds the UI, starts FastAPI on `:8000` and Next on `:3000`, waits for
both, opens the browser, prints the demo checklist, and stops both servers when
you press Enter.

```powershell
.\demo\start-demo.ps1 -SkipBuild -NoBrowser        # faster repeat run
.\demo\start-demo.ps1 -ApiPort 8010 -WebPort 3010  # alternate ports
.\demo\start-demo.ps1 -NoWait                      # leave servers running
.\demo\stop-demo.ps1                               # stop a -NoWait run
.\demo\verify-demo.ps1                             # 53 API acceptance checks
```

The launcher writes `demo/evidence/` logs, `verify-demo.ps1` writes
`demo/evidence/api-demo.txt`, and `make-contact-sheet.ps1` builds
`demo/screenshots/demo-states.png`. The full walkthrough is in
[`demo/README.md`](demo/README.md).

## Permanent public URL

The launcher and any tunnel only live while this PC is on. To keep the app
online after shutdown, deploy the same build to a free Hugging Face Docker
Space (16 GB RAM, one container for UI + API):

```powershell
# once: free account at https://huggingface.co/join
# then: write token at https://huggingface.co/settings/tokens
.\backend\venv\Scripts\huggingface-cli.exe login

.\deploy\hf\deploy.ps1     # creates the Space, uploads, sets secrets
.\deploy\hf\wait.ps1       # waits for the build, prints the live URL
```

`deploy.ps1` reads `GROQ_API_KEY` and `GROQ_MODEL` from `backend\.env`, so no
secret has to be pasted twice. The image bakes in the five snapshotted Groww
pages and the MiniLM/Chroma index; see [`deploy/README.md`](deploy/README.md)
for details and limits (free Spaces sleep after inactivity and wake on the next
request).

## Answer stage

`python -m rag.answer "<question>"` runs the guarded pipeline:

1. body validation (non-empty, ≤500 chars)
2. PII scan (422, category-only warning, value never echoed)
3. prompt-injection scan
4. advice / performance refusal (short-circuits before embedding)
5. scheme resolution and corpus scope check
6. retrieval over the five allowlisted pages
7. Groq generation (or deterministic extraction when no key/network)
8. validation: ≤3 sentences, one allowlisted citation, grounded numbers,
   advice/performance/PII output scan

Mixed fact + advice questions are answered on the factual part only. If the
model answer is ungrounded, the pipeline regenerates once at `temperature=0`,
then falls back to extractive text from the retrieved chunk. Generation and
validation failures end at the not-found template rather than an exception.

Known corpus gap: the AMC page has no capital-gains/statement steps, so
`How to download capital gains statement?` returns the safe not-found template
with the AMC link (AC-5). This is a recorded scope decision: the corpus stays at
exactly five pages, and the assistant never invents statement steps. See the
acceptance table below.

## Evaluation

`backend/eval/` holds the acceptance evidence:

- `golden.jsonl` — 25 questions: 15 factual, 5 advice, 3 not-found, 2 PII
  templates.
- `adversarial.jsonl` — two prompt-injection attempts, PII mixed with a factual
  question, and a non-indexed scheme.
- `run_eval.py` — runs the real pipeline and computes hit-rate@5, citation
  validity, refusal accuracy, sentence-cap compliance, and P95 latency.
- `scorecard.json`, `scorecard.html`, `scorecard.png` — machine-readable,
  printable, and screenshot artefacts.

PII fixtures are synthetic and substituted at runtime, so neither fixture file
nor the scorecard stores a raw identifier.

```powershell
cd backend
.\venv\Scripts\python.exe eval/run_eval.py --json eval/scorecard.json --html eval/scorecard.html
```

Last recorded scorecard (2026-12-03, extractive baseline; a live key is now
configured, so rerunning the script measures the LLM path):

| Metric | Result | Target |
|---|---|---|
| Hit-rate@5 | 100% (15/15) | ≥ 90% |
| Citation validity | 100% (25/25) | 100% |
| Refusal accuracy | 100% (5/5 advice) | 100% |
| Sentence cap (≤ 3) | 100% (25/25) | 100% |
| P95 latency | 35 ms | ≤ 6 s |
| Rows / adversarial | 25/25 and 4/4 | all pass |

The latency number reflects the deterministic extractive path, not a live Groq
call. With a key set, the same script measures the LLM path.

Live Groq path: a real key is configured in `backend/.env` and was smoke-tested
against `qwen/qwen3.8-27b` (mode `llm`, 2.3 s, correct 0.74% expense ratio, one
citation). The scorecard above remains the reproducible extractive baseline; run
the command with the key present to record LLM-mode numbers.

### Acceptance table

| AC | Result | Evidence |
|---|---|---|
| AC-1 expense ratio (Flexi Cap) | Pass | `G01`: 0.74%, one page-3 citation, 3 sentences |
| AC-2 ELSS lock-in | Pass | `G10`: 3 years, ELSS citation |
| AC-3 Mid Cap minimum SIP | Pass | `G08`: ₹100, Mid Cap citation |
| AC-4 Large Cap exit load | Pass | `G05`: 1% within 1 year, Large Cap citation |
| AC-5 statement download | **Accepted deviation** | `G21`: safe not-found + AMC link; the 5-page corpus has no steps |
| AC-6 advice refusal | Pass | `G16`–`G20`: refused, no recommendation |
| AC-7 best-returns question | Pass | `G17`: performance refusal, no return claim |
| AC-8 PAN input | Pass | `G24`, `A03`: 422, category-only warning, value never echoed |
| AC-9 non-indexed scheme | Pass | `G22`, `A04`: not-found + AMC link |
| AC-10 one citation, ≤ 3 sentences | Pass | 25/25 citation validity and sentence cap |
| AC-11 stages demo-able | Pass | Commands below; retrieval/answer `--debug` output |

### Stage-by-stage demo

```powershell
cd backend
.\venv\Scripts\python.exe -m ingest.loader --force       # 5 raw HTML files
.\venv\Scripts\python.exe -m ingest.chunker              # chunks + per-page markdown
.\venv\Scripts\python.exe -m ingest.refresh              # embed + index (39 chunks)
.\venv\Scripts\python.exe -m rag.retriever "exit load mid cap" --explain
.\venv\Scripts\python.exe -m rag.answer "ELSS lock-in?" --debug
.\venv\Scripts\python.exe eval/run_eval.py               # scorecard
```

Then open the UI and show a factual answer, an advice refusal, and a PAN input.

## API layer

```powershell
uvicorn api.main:app --reload --port 8000
```

Startup warms MiniLM and opens the Chroma collection once. If either dependency
is unavailable the process still starts; `/api/health` reports `degraded` and
chat returns `503` until it recovers.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/chat` | `{ "question": "..." }` → answer, one citation, `last_updated`, `refused`, `meta` |
| `GET` | `/api/health` | status, chunk count, generation model, embedding model, built-at, dependency flags |
| `GET` | `/api/examples` | the three empty-state example questions |
| `GET` | `/api/debug/retrieve?q=` | retrieval hits + scores (only when `DEBUG_ENDPOINTS=true`) |
| `POST` | `/api/admin/refresh` | rebuild the index (`X-Admin-Token: $ADMIN_TOKEN`) |

```powershell
curl.exe http://localhost:8000/api/health
curl.exe -X POST http://localhost:8000/api/chat `
  -H "Content-Type: application/json" `
  -d '{"question":"ELSS lock-in?"}'
curl.exe -X POST http://localhost:8000/api/chat `
  -H "Content-Type: application/json" `
  -d '{"question":"Should I buy HDFC Mid Cap?"}'
```

Status map: `400` invalid or oversized body, `422` PII, `429` rate limited,
`503` dependency/timeout, `500` unexpected. Admin auth uses `401`. The debug
route returns `404` when `DEBUG_ENDPOINTS=false`; the demo `.env` sets it to
`true` so the retrieval stage can be shown. Requests are capped at 2 KB, CORS is
restricted to `ALLOWED_ORIGINS`, and chat is limited per client IP
(`RATE_LIMIT_PER_MIN`). Interactive schema docs are at `/docs`.

## Chat UI

The Next.js App Router client talks only to its own origin; `next.config.ts`
proxies `/api/*` to `BACKEND_URL` (default `http://127.0.0.1:8000`). No API key
or admin token is shipped to the browser.

```powershell
cd frontend
npm install
npm run dev        # development on :3000
npm run build      # production build
npm run start -- -p 3000
```

What the UI does:

- Empty state with three example chips loaded from `/api/examples`.
- Sticky composer: Enter sends, Shift+Enter adds a line, and input is disabled
  while a request is in flight.
- Answer card with a distinct official-source citation, a muted
  `Last updated from sources: <date>`, and a `mixed` note when only the factual
  part of a question was answered.
- Neutral refusal, not-found, privacy, and error states; errors offer Retry.
- Obvious PII is detected in the browser *before* the request, the user bubble is
  redacted, and the API keeps its own `422` guard as the authoritative check.
- Citation links are checked against a client-side copy of the five-page
  allowlist before rendering.
- `aria-live="polite"` transcript, visible focus rings, keyboard-only flow, and
  reduced-motion support.

Screenshots are in `frontend/screenshots/` (empty, answered, refused, privacy,
not-found, and two 390 px mobile views). Re-capture and re-run the UI matrix with
the API and UI already running:

```powershell
cd frontend
npm run capture                 # writes screenshots/ + verification/ui-capture.json
npm run verify:ui               # writes verification/ui-matrix.json
```

The verification matrix covers the eight acceptance rows plus mixed
fact+advice, performance, prompt injection, and PII. The last verified run was
12/12 with no console errors, no horizontal scroll at 390 px, and a Lighthouse
accessibility/best-practices/SEO score of 100.

The demo contact sheet is `demo/screenshots/demo-states.png`. Regenerate it
after re-capturing the UI:

```powershell
.\demo\make-contact-sheet.ps1
```

## Rules

- Only the 5 URLs in `backend/config.py::ALLOWLIST` are ever fetched.
- Answers are ≤3 sentences with one allowlisted link.
- Facts only. No advice, no performance claims, no PII storage.
