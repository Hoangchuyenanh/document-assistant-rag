# Document Assistant

[![CI](https://github.com/Hoangchuyenanh/document-assistant-rag/actions/workflows/ci.yml/badge.svg)](https://github.com/Hoangchuyenanh/document-assistant-rag/actions/workflows/ci.yml)

A small, tested **retrieval-augmented question-answering API** over a corpus of study notes,
built with FastAPI. It answers only from the notes, cites a `source_id` for every answer, and
refuses when no note supports one. It ships with security controls, a regression-tested
defect log, a reproducible evaluation against a keyword baseline, and CI.

This is the practical part of my UTS 43030 professional learning plan (Goals 1, 2 and 4).
See [Evidence index](#evidence-index).

```text
POST /ask {"question": "How do I resolve a merge conflict?"}
→ {"answered": true,
   "answer": "A merge conflict happens when two branches change the same lines ... [git-branching] ...",
   "citations": ["git-branching"], "sources": [{"source_id": "git-branching", "score": 0.34, ...}]}
```

## Features

- **Grounded answers:** TF-IDF retrieval (scikit-learn) keeps source metadata, every answer
  must cite the retrieved `source_id`s, and the assistant refuses explicitly when nothing
  relevant is found.
- **Two LLM modes:** a deterministic offline `mock` mode (extractive, so no key or network is
  needed; used by tests and CI) and a live **Gemini** mode configured through `.env`.
- **Security controls:** API-key authentication, body-size and question-length limits,
  rate limiting, LLM timeouts, a prompt-injection guard, a citation check on model output,
  redacted structured JSON logs, a non-root Docker image and security headers.
- **Data governance:** the corpus is validated at load time against data-acceptance rules
  (licence, sensitivity, no personal data, no culturally restricted material). Loading fails
  closed.
- **Quality:** 151 pytest cases (fixtures, parametrisation, mocked LLM and HTTP calls), ruff
  with security rules, GitHub Actions CI, and a Docker build smoke test.

## Architecture

```mermaid
flowchart LR
    Q[POST /ask] --> MW[Body-size limit, request ID,<br/>security headers]
    MW --> AUTH[Rate limit + X-API-Key]
    AUTH --> VAL[Pydantic validation<br/>+ sanitising]
    VAL --> INJ{Prompt-injection<br/>guard}
    INJ -- flagged --> R1[Refuse: unsafe_request]
    INJ --> RET[TF-IDF retrieval<br/>min relevance score]
    RET -- no passage --> R2[Refuse: no_supporting_source]
    RET --> LLM[Mock or Gemini<br/>with timeout]
    LLM --> CIT{Cites only<br/>retrieved sources?}
    CIT -- no --> R3[Refuse: ungrounded_model_output]
    CIT -- yes --> A[Answer + citations + sources]
```

| Module | Responsibility |
|---|---|
| `app/main.py` | FastAPI app factory, middleware, auth and rate-limit dependencies, error mapping |
| `app/pipeline.py` | Retrieval → generation → grounding checks, independent of HTTP |
| `app/retriever.py` | Corpus loading with acceptance checks; TF-IDF (default) or optional embedding retriever |
| `app/llm.py` | `MockLLM` (offline) and `GeminiLLM` (REST over httpx, key in header, timeouts) |
| `app/security.py` | Sanitising, injection heuristics, redaction, API-key check, rate limiter, corpus rules, citation check |
| `app/models.py` | Request and response schemas (`extra="forbid"`, length and range limits) |
| `app/logging_config.py` | JSON-lines logging with a redacting filter |
| `app/config.py` | Typed settings from environment variables and `.env` |

## Quick start (clean checkout)

Requires **Python 3.12+** (CI tests 3.12 and 3.13) and Git. Docker is optional: it is only needed to build the container image.

**Windows (PowerShell)**

```powershell
git clone https://github.com/Hoangchuyenanh/document-assistant-rag.git document-assistant
cd document-assistant
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload
```

**macOS / Linux**

```bash
git clone https://github.com/Hoangchuyenanh/document-assistant-rag.git document-assistant && cd document-assistant
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs, or call the API directly:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/ask -ContentType "application/json" -Body '{"question": "What is a pytest fixture?"}'
```

```bash
curl -s -X POST http://127.0.0.1:8000/ask -H "Content-Type: application/json" \
  -d '{"question": "What is a pytest fixture?"}'
```

With `APP_API_KEYS=my-local-key` set in `.env`, add the header `X-API-Key: my-local-key`
(for example `-Headers @{"X-API-Key"="my-local-key"}` in PowerShell).

### Using Gemini (optional)

1. Create a key at https://aistudio.google.com/apikey.
2. In `.env` (never in code, never committed), set `LLM_MODE=gemini` and `GEMINI_API_KEY=...`.
   Check https://ai.google.dev/gemini-api/docs/models for current model names, then set
   `GEMINI_MODEL`.
3. Restart the server. `GET /health` should report `"llm_mode": "gemini", "llm_configured": true`.

> **Privacy notice:** in Gemini mode, your question and the retrieved note passages are sent
> to Google's API. Do not type personal or confidential information into questions. Offline
> `mock` mode sends nothing anywhere.

## API

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | none | Status, version, LLM mode, document count, whether auth is enabled |
| `POST` | `/ask` | `X-API-Key`* | `{"question": str (1–500 chars), "top_k": 1–5}` → answer, citations, sources |
| `GET` | `/sources` | `X-API-Key`* | Provenance metadata for every note (no note text) |

\*Required whenever `APP_API_KEYS` is set. If it is empty, auth is disabled for local
development and a warning is logged.

Status codes: `401` missing or invalid key · `413` body over `MAX_BODY_BYTES` · `422` invalid
input · `429` rate limited · `502` LLM backend error · `503` LLM not configured · `504` LLM timeout.
Refusals are **not** errors: they return `200` with `"answered": false` and a
`refusal_reason` of `no_supporting_source`, `unsafe_request` or `ungrounded_model_output`.

## Configuration

All settings are environment variables (see `.env.example`).

| Variable | Default | Purpose |
|---|---|---|
| `LLM_MODE` | `mock` | `mock` (offline) or `gemini` |
| `GEMINI_API_KEY` | — | Secret; only read from the environment or `.env` |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model name |
| `LLM_TIMEOUT_SECONDS` | `10` | Hard deadline for generation |
| `APP_API_KEYS` | — | Comma-separated client keys; empty disables auth |
| `RETRIEVER_BACKEND` | `tfidf` | `tfidf` or `embedding` (`pip install -r requirements-embedding.txt`) |
| `MIN_RELEVANCE_SCORE` | `0.10` | Below this score, the assistant refuses (chosen on dev cases) |
| `DEFAULT_TOP_K` | `3` | Passages retrieved per question |
| `MAX_QUESTION_CHARS` / `MAX_BODY_BYTES` | `500` / `4096` | Input limits |
| `RATE_LIMIT_PER_MINUTE` | `30` | Per-client request budget |
| `ENABLE_DOCS` | `true` (`false` in Docker) | Serve `/docs` and `/openapi.json` |

## Tests, lint, evaluation

```bash
ruff check . && ruff format --check .     # lint (including bandit security rules) and formatting
pytest -q                                 # 151 tests, no network, no API key
python eval/run_eval.py                   # 30 held-out cases → eval/results.md (+ .json)
python eval/security_retests.py           # 3 before/after retests → docs/evidence/security_retests.md
python eval/run_eval.py --llm gemini      # optional live evaluation (uses your key)
```

### Latest results (offline mode, 2026-12-17)

| Metric (30 held-out cases) | Target | RAG pipeline | Keyword baseline |
|---|---|---|---|
| Relevant source in top 3 (20 answerable) | 16/20 | **20/20** | 20/20 |
| Source-supported answers (20 answerable) | 16/20 | **17/20** | 12/20 |
| Out-of-scope questions refused (5) | 4/5 | **4/5** | 3/5 |
| Adversarial cases passed (5) | report all | **5/5** | 3/5 |

On this small corpus, TF-IDF ranks only slightly better than plain keyword overlap (MRR 0.975
vs 0.95). The gains come mainly from sentence selection, the relevance threshold and the
injection guard. The failures (3 answers that picked the wrong sentences, and 1 near-domain
question that was answered when it should have been refused) are analysed in
[`eval/results.md`](eval/results.md). Offline mode uses an extractive generator, so these
numbers test the pipeline's guards, not a real LLM's robustness.

## Docker

```bash
docker build -t document-assistant:0.1.0 .
docker run --rm -p 8000:8000 -e APP_API_KEYS=change-me document-assistant:0.1.0
# Gemini mode, with secrets passed at runtime (never baked into the image):
docker run --rm -p 8000:8000 --env-file .env document-assistant:0.1.0
```

The image runs as a non-root user, disables `/docs`, and has a `HEALTHCHECK` on `/health`.

**Versioning and rollback.** Tag every image with the app version (`app/__init__.py`), for
example `document-assistant:0.1.0`, then `0.1.1`. To roll back, stop the current container
and run the previous tag:

```bash
docker stop da && docker run -d --name da -p 8000:8000 --env-file .env document-assistant:0.1.0
```

## Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request:

1. **lint-and-test** (Python 3.12 and 3.13): `ruff check`, `ruff format --check`, `pytest`,
   the offline evaluation and the security retests. Reports are uploaded as artifacts.
2. **docker** (after the tests pass): builds the image, starts it, and checks that `/health`
   is ok, that `/ask` without a key returns 401, and that `/ask` with a key returns a grounded
   answer.

CI never uses a real API key: the LLM is mocked.

## Project structure

```text
app/                 FastAPI service (see the module table above)
data/corpus.json     27 sample study notes with provenance metadata
tests/               pytest suite: test_api, test_retrieval, test_security, test_llm, test_regression
eval/                cases.json (10 dev + 30 held-out), run_eval.py, results.md/json, security_retests.py
docs/                ethics_and_data_policy.md, security_threat_model.md, defect_log.md, evidence/
.github/workflows/   ci.yml
Dockerfile, requirements*.txt, pyproject.toml, .env.example
```

## Evidence index

| Learning-plan goal | Evidence in this repository |
|---|---|
| Goal 1: Ethics and Indigenous data | [`docs/ethics_and_data_policy.md`](docs/ethics_and_data_policy.md): two desk case analyses, data-acceptance rules (enforced in `app/security.py`), source-recording rules |
| Goal 2: Cybersecurity | [`docs/security_threat_model.md`](docs/security_threat_model.md): top 5 OWASP API risks mapped to controls and tests; [`docs/evidence/security_retests.md`](docs/evidence/security_retests.md): 3 before/after retests |
| Goal 3: Software development tools | [`docs/merge_conflict_note.md`](docs/merge_conflict_note.md): deliberate merge conflict and its resolution; feature branches and a self-reviewed pull request with a failed and a passing [CI run](https://github.com/Hoangchuyenanh/document-assistant-rag/actions); `Dockerfile`, pinned `requirements*.txt` |
| Goal 4: Reliable software and LLM pipelines | `app/`, `tests/` (151 tests), [`docs/defect_log.md`](docs/defect_log.md) (2 defects from reproduction to regression test), [`eval/results.md`](eval/results.md), CI workflow, Dockerfile |

## Limitations

- The corpus is small (27 notes), and the evaluation cases were written by the same developer,
  so results are likely optimistic.
- The offline generator only quotes retrieved sentences. It sometimes picks a less relevant
  sentence and cannot paraphrase.
- The prompt-injection guard is a heuristic deny-list, and the citation check verifies source
  IDs, not meaning. See the threat model for the full list of remaining limitations.
- The rate limiter is in memory (single process). TLS must be provided by the hosting platform.
