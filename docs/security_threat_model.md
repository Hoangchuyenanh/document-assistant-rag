# Security threat model

Goal 2 evidence: the five OWASP API Security Top 10 (2023) risks most relevant to this
assistant, ranked, mapped to the code that controls them, and checked with reproducible
before/after retests.

## 1. System and assets

```mermaid
flowchart LR
    C[API client] -- "HTTPS (TLS at the host/proxy)" --> M
    subgraph Container["Docker container (non-root)"]
      M[BodySizeLimit + RequestContext middleware] --> A[Rate limit + X-API-Key auth]
      A --> V[Pydantic validation]
      V --> P[Pipeline: injection guard → TF-IDF retrieval → generation → citation check]
      P --> K[(corpus.json<br/>validated at load)]
      P --> L[[JSON logs to stdout<br/>redacted]]
    end
    P -- "x-goog-api-key header, timeout" --> G[(Gemini API<br/>external, untrusted output)]
```

| Asset | Why it matters |
|---|---|
| `GEMINI_API_KEY` | Pays for model calls; a leak means cost and abuse in my name |
| Client API keys (`APP_API_KEYS`) | Control who may use the service |
| Availability and budget | Each `/ask` may trigger a paid, slow LLM call |
| Answer integrity | Users rely on answers being grounded in the notes |
| Corpus and logs | Must stay free of personal or restricted data (see the ethics policy) |

**Trust boundaries:** client → API (untrusted input); API → Gemini (untrusted output and an
external dependency); developer → repository (secrets must never cross into Git).

**Assumptions and scope:** single-tenant prototype with no user accounts. TLS terminates at
the hosting platform, not inside the container. Questions are not stored. The corpus is
read-only at runtime.

## 2. Ranking method

I screened all ten OWASP API Security Top 10 (2023) categories and scored the applicable ones
as **likelihood × impact** (each 1–3) *for this assistant*, not in general.

| OWASP 2023 | Applies? | L | I | Score | Rank |
|---|---|---|---|---|---|
| **API4 Unrestricted Resource Consumption** | Yes. Every request can trigger a paid LLM call; inputs and rate were unbounded | 3 | 3 | **9** | **1** |
| **API2 Broken Authentication** | Yes. With no keys configured, anyone can spend the Gemini budget | 3 | 2 | **6** | **2** |
| **API10 Unsafe Consumption of APIs** | Yes. LLM output, prompt injection and upstream errors were trusted | 2 | 3 | **6** | **3** |
| **API8 Security Misconfiguration** | Yes. Secrets in URLs or logs, verbose errors, exposed docs, root container | 2 | 3 | **6** | **4** |
| **API3 Broken Object Property Level Authorization** | Partly. Mass assignment through extra fields; over-exposed response fields | 2 | 2 | **4** | **5** |
| API9 Improper Inventory Management | Minor. `/docs` and version exposure; mitigated by `ENABLE_DOCS` and `/health` version | 1 | 2 | 2 | — |
| API1 BOLA / API5 BFLA | Low today: no per-user objects or admin functions. Becomes relevant with multi-user corpora | 1 | 2 | 2 | — |
| API6 Sensitive Business Flows | Covered by API4: the only "flow" is LLM quota | 1 | 2 | 2 | — |
| API7 SSRF | No user-supplied URLs; the Gemini base URL comes from configuration only | 1 | 1 | 1 | — |

Ties (score 6) are ordered by how directly the risk leads to cost or data exposure. Prompt
injection is also listed in the OWASP Top 10 for LLM Applications as **LLM01**, and I treat
it under API10.

## 3. Top 5 risks mapped to controls

### 1. API4: Unrestricted Resource Consumption

| Threat | Control | Code | Tests |
|---|---|---|---|
| Huge request bodies (including chunked ones with no `Content-Length`) | 4 KiB body limit, enforced before parsing → **413** | `app/main.py::BodySizeLimitMiddleware` | `test_oversized_body_is_rejected_with_413_before_parsing`, `test_da002_streamed_oversized_body_is_rejected_with_413` |
| Very long questions | ≤ 500 characters (configurable) and a hard 2,000 limit in the schema → **422** | `app/models.py::AskRequest`, `app/main.py::ask` | `test_question_over_length_limit_is_rejected_without_echoing_input` |
| Requesting many passages | `top_k` limited to 1–5 | `AskRequest.top_k` | `test_malformed_payloads_are_rejected` |
| Slow or hung LLM | `asyncio.wait_for` plus an httpx timeout (10 s) → **504**; `maxOutputTokens` 1024 | `app/pipeline.py`, `app/llm.py` | `test_llm_timeout_returns_504_without_internal_details`, `test_gemini_timeout_raises_llm_timeout` |
| Request floods | 30 requests/min per client → **429** with `Retry-After` | `app/security.py::RateLimiter` | `test_rate_limit_returns_429_with_retry_after`, `test_rate_limiter_blocks_then_recovers_after_window` |

### 2. API2: Broken Authentication

| Threat | Control | Code | Tests |
|---|---|---|---|
| Anonymous use of `/ask` and `/sources` | `X-API-Key` required when `APP_API_KEYS` is set → **401** with `WWW-Authenticate: ApiKey` | `app/main.py::require_api_key` | `test_ask_requires_valid_api_key` (5 cases) |
| Timing attacks on key comparison | `hmac.compare_digest` against *every* key, with no early exit | `app/security.py::api_key_is_valid` | `test_api_key_is_valid` (6 cases) |
| Silent open mode | Auth is off only when no keys are configured; this is logged as `auth_disabled` and shown in `/health` as `auth_enabled: false` | `app/main.py` | `test_auth_is_open_only_when_no_keys_are_configured` |
| Key brute force | Rate limiting applies before authentication | `enforce_rate_limit` dependency | as above |

### 3. API10: Unsafe Consumption of APIs (LLM output and prompt injection)

| Threat | Control | Code | Tests / evidence |
|---|---|---|---|
| Direct prompt injection ("ignore previous instructions…", "reveal the API key") | Deny-list heuristic, run on the *sanitised* question (NFKC; zero-width and control characters removed) → `unsafe_request` refusal before retrieval | `app/security.py::detect_prompt_injection`, `sanitize_question` | `test_prompt_injection_patterns_are_detected`, `test_zero_width_obfuscated_injection_is_detected_after_sanitising`, eval cases A01–A03 |
| Indirect injection or ungrounded output | The system prompt marks sources and question as untrusted data in tagged blocks; the answer must cite only retrieved `source_id`s or it is withheld | `app/llm.py::SYSTEM_PROMPT`, `app/pipeline.py`, `check_citations` | `test_pipeline_refuses_ungrounded_model_output`, `test_check_citations_requires_only_retrieved_sources` |
| Hallucinated answers to out-of-scope questions | Relevance threshold, plus the `INSUFFICIENT_CONTEXT` sentinel mapped to a refusal | `app/pipeline.py` | eval: 4/5 out-of-scope refused; DA-001 regression tests |
| Malformed or blocked upstream responses | Defensive parsing; a safety block is treated as a refusal; HTTP errors → **502** without the upstream body | `app/llm.py::GeminiLLM._parse` | `test_gemini_insufficient_or_blocked_answers_become_refusals`, `test_gemini_http_errors_raise_upstream_error` |

### 4. API8: Security Misconfiguration

| Threat | Control | Code | Tests |
|---|---|---|---|
| Key committed to Git | `.env` is git-ignored; only `.env.example` with empty placeholders is committed | `.gitignore`, `.env.example` | `test_env_file_is_gitignored_and_example_has_no_real_secrets` |
| Key in URLs or access logs | Gemini key sent in the `x-goog-api-key` header, never as `?key=` | `app/llm.py` | `test_gemini_sends_key_in_header_not_url_and_wraps_sources` |
| Secrets or PII in logs | `RedactingFilter` on the app and `httpx` loggers, plus redaction of each JSON line; exception messages dropped; registered secret values masked exactly | `app/logging_config.py`, `app/security.py::redact` | `test_redact_masks_secrets_and_personal_data` (8 cases), `test_logger_filter_redacts_before_handlers_see_the_record`, `test_upstream_error_does_not_leak_api_key_to_client_or_logs` |
| Verbose errors | Validation errors do not echo input; a generic 500 handler; LLM errors return only a fixed public message | `app/main.py` exception handlers | `test_question_over_length_limit_is_rejected_without_echoing_input`, `test_upstream_llm_error_returns_502` |
| Exposed docs, missing headers, root container | `ENABLE_DOCS=false` in Docker; `nosniff`, `no-store`, `DENY` and `no-referrer` headers; non-root UID 10001 | `Dockerfile`, `app/main.py` | `test_docs_can_be_disabled`, `test_responses_carry_security_headers_and_request_id` |
| Insecure code patterns | `ruff` with bandit (`S`) rules in CI | `pyproject.toml`, `.github/workflows/ci.yml` | CI lint job |

### 5. API3: Broken Object Property Level Authorization

| Threat | Control | Code | Tests |
|---|---|---|---|
| Mass assignment (for example `"role": "admin"`) | `extra="forbid"` on the request model → **422** | `app/models.py::AskRequest` | `test_malformed_payloads_are_rejected` |
| Excessive data exposure | Response models whitelist fields; `/sources` returns provenance metadata but not note text | `app/models.py`, `app/main.py` | `test_sources_endpoint_lists_provenance_metadata_but_not_text`, `test_health_reports_configuration_without_secrets` |

## 4. Before/after retests

Reproduce with `python eval/security_retests.py`. The script writes the observed results to
[`docs/evidence/security_retests.md`](evidence/security_retests.md) and exits non-zero if any
retest fails. CI runs it on every push. **Before** is a deliberately naive version kept
inside the script (the first-draft behaviour). **After** is the real code in `app/`. Nothing
touches the network, and only fake keys are used.

| # | Risk | Attack | Before (observed) | After (observed) |
|---|---|---|---|---|
| R1 | API4 | `POST /ask` with a ~1 MB question | HTTP 200: the whole body was parsed and sent through retrieval | HTTP **413** before parsing; a 600-character question → HTTP **422** |
| R2 | API8 | Upstream LLM call fails; inspect the logs | Fake key appears **2×** in the logs (request URL logged by `httpx`, plus the raw upstream error body) | Key appears **0×**: no key in the URL, and the same naive log statement comes out as `[REDACTED]` |
| R3 | API2 | Call `/ask` and `/sources` with no key or a guessed key | HTTP 200 for both (no keys configured) | No key → **401**, wrong key → **401**, valid key → 200, `/sources` without a key → **401** |

Timings vary between machines and are recorded in the evidence file only.

## 5. Remaining limitations and next steps

| Limitation | Impact | Possible next step |
|---|---|---|
| The rate limiter is in memory and per process | Limits reset on restart and are not shared between replicas | Redis-backed limiter, or rate limits at the API gateway |
| Clients are identified by IP | Clients behind one NAT share a budget; behind a proxy, the proxy IP is used | Key the budget on the authenticated API key; configure trusted proxy headers |
| Static shared API keys with no expiry, scopes or per-key quota | A leaked key stays valid until rotated by hand | Per-client keys with expiry, rotation and scopes; or OAuth2 client credentials |
| The prompt-injection filter is a deny-list | Paraphrased, translated or encoded attacks can bypass it | Keep the layered controls; add an LLM-based classifier; red-team regularly with new cases |
| The citation check validates IDs, not meaning | A model can cite a real source for a claim it does not support | Sentence-level entailment or overlap checks; live evaluation with `--llm gemini` |
| Live Gemini behaviour is not evaluated in CI | Offline adversarial results test the guards, not the model | Run the live evaluation separately and record it as `eval/results_gemini_heldout.md` |
| No dependency or container image scanning | Vulnerable dependencies could go unnoticed | Add `pip-audit` and an image scanner (for example Trivy) to CI; enable Dependabot |
| TLS is not handled in the container | Keys would travel in clear text without a TLS-terminating proxy | Always deploy behind HTTPS; document this in the deployment notes |
| Secrets come from environment variables | Anyone who can run `docker inspect` can read them | A platform secret manager for any shared deployment |
| Questions are sent to Gemini in live mode | User-typed personal data would leave the machine | Warn users (done in the README); consider PII scrubbing of questions |

Goal 2 also covers the Canvas module and six PortSwigger Web Security Academy labs. The
Canvas module was completed outside this repository (self-reported, with no completion
screenshot stored here). The six solved PortSwigger lab screenshots are archived in this
repository as the permanent backup for the Portfolium Goal 2 entry ([`docs/evidence/portswigger_labs/`](evidence/portswigger_labs/))
