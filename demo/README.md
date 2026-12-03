# Phase 10 — Demo pass

A five-minute, one-command demo of the Groww / HDFC Mutual Fund facts-only FAQ
assistant.

## One command

From the project root (after the one-time backend venv and `npm install` steps
in the main README):

```powershell
.\demo\start-demo.ps1
```

It will:

1. resolve the bundled Python venv and Node runtime;
2. fail fast if ports `8000` or `3000` are already in use;
3. build the Next.js UI (skip with `-SkipBuild`);
4. start FastAPI on `:8000` and Next on `:3000`;
5. wait for `/api/health` and the UI to answer;
6. open the browser and print the demo checklist;
7. stop both servers when you press Enter.

Useful options:

```powershell
.\demo\start-demo.ps1 -ApiPort 8010 -WebPort 3010   # different ports
.\demo\start-demo.ps1 -SkipBuild -NoBrowser          # faster repeat run
.\demo\start-demo.ps1 -NodePath "C:\Program Files\nodejs\node.exe"
.\demo\start-demo.ps1 -NoWait                        # leave servers running
.\demo\stop-demo.ps1                                 # stop a -NoWait run
```

`-NoWait` writes `demo/evidence/servers.json`; `stop-demo.ps1` uses it to stop
the process trees. Logs land in `demo/evidence/`.

## The five-minute script

### 1. Show the empty state

Open <http://localhost:3000>. Point out:

- Groww-style header and the fixed **Facts-only. No investment advice.** line.
- Three example chips served by `GET /api/examples`.
- The privacy reminder: no PAN, Aadhaar, account numbers, OTPs, emails, or
  phone numbers.

### 2. Ask a factual question

Click **Expense ratio of HDFC Flexi Cap?** or type it.

Expected: one answer card, **0.74%**, one official Groww citation card, a muted
`Last updated from sources: 01 Dec 2026`, and a **Verified source** badge.

Then ask **ELSS lock-in?** → **3 years**, ELSS citation.

### 3. Ask for advice

Start a new chat and ask **Should I buy HDFC Mid Cap?**

Expected: neutral refusal, **“I can only share factual scheme information, not
investment advice.”**, one educational Groww link. No recommendation, ranking,
or suitability judgement.

Ask **Which fund gives the best returns?** → performance refusal, no return
claim.

### 4. Mixed question

Ask **Should I buy HDFC Mid Cap? What is its exit load?**

Expected: the factual part is answered (exit load), with a note that only the
factual part was answered. The advice part is ignored.

### 5. Privacy guard

Paste a synthetic PAN into the composer:

```text
My PAN is ABCDE1234F
```

Expected: the request is blocked **in the browser** before it is sent; the user
bubble is redacted; the card says the message contained personal information.
The raw value is absent from the DOM. Repeating the request without the browser
guard still returns `422` from the API, with a category-only message and no
echo.

### 6. Not-found and corpus scope

Ask **How to download capital gains statement?**

Expected: safe not-found message plus the official AMC page. This is the
recorded AC-5 deviation: the five-page corpus has no statement steps, so the
assistant does not invent them.

Ask **What is the expense ratio of SBI Bluechip Fund?** → not indexed; AMC link
only.

### 7. Show the scorecard

In a second terminal:

```powershell
cd backend
.\venv\Scripts\python.exe eval/run_eval.py
```

Expected: `25/25 golden`, `4/4 adversarial`, `OVERALL: PASS`. The screenshot
artefact is `backend/eval/scorecard.png`.

## API-only smoke check

With the API running:

```powershell
.\demo\verify-demo.ps1
```

It runs 53 checks: health, examples, the four factual acceptance rows, advice,
performance, mixed fact+advice, PII (PAN and PAN-in-a-fact), AC-5 not-found,
non-indexed scheme, injection, empty/oversized body validation, and the debug
route matching `DEBUG_ENDPOINTS`. It writes `demo/evidence/api-demo.txt` and
exits non-zero on a failure.

If you run the UI matrix immediately afterwards, restart the API first (or wait
a minute): both paths share the per-IP `RATE_LIMIT_PER_MIN=20` budget.

## Stage-by-stage demo

```powershell
cd backend
.\venv\Scripts\python.exe -m ingest.loader              # cached: 5 pages
.\venv\Scripts\python.exe -m ingest.chunker             # chunks + per-page markdown
.\venv\Scripts\python.exe -m ingest.refresh             # embed + Chroma index
.\venv\Scripts\python.exe -m rag.retriever "exit load mid cap" --explain
.\venv\Scripts\python.exe -m rag.answer "ELSS lock-in?" --debug
.\venv\Scripts\python.exe eval/run_eval.py
```

Add `--force` to `ingest.loader` only when you want to refetch the five official
pages.

## Artefacts

| File | What it shows |
|---|---|
| `demo/screenshots/demo-states.png` | Contact sheet: empty, answered, refused, mobile |
| `demo/evidence/api-demo.txt` | Pass/fail transcript of the API demo |
| `frontend/screenshots/*.png` | Full-resolution UI states |
| `backend/eval/scorecard.png` | Acceptance scorecard |

Regenerate the contact sheet:

```powershell
.\demo\make-contact-sheet.ps1
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Node.js not found` | Install Node 20+ or pass `-NodePath` |
| `Port 8000/3000 already in use` | Stop the old run with `.\demo\stop-demo.ps1`, or use other ports |
| API waits >90 s | First MiniLM load can be slow; check `demo/evidence/api.err.log` |
| UI starts but API calls fail | Confirm `BACKEND_URL` points at the API port; restart with the launcher |
| Browser shows an old build | Rerun without `-SkipBuild` |
| `429 Too Many Requests` | The per-IP limit is 20/min; restart the API or wait a minute |
| Script parse error in PowerShell | Use the ASCII-only demo scripts as written; PS 5.1 misreads UTF-8 without a BOM |
| `running scripts is disabled` | Run `powershell -ExecutionPolicy Bypass -File .\demo\start-demo.ps1` |
