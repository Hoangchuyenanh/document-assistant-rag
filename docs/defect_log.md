# Defect log

Defects found during development, each taken from reproduction to a regression test. The
regression tests live in `tests/test_regression.py`, and the captured outputs in
`docs/evidence/`.

## DA-001: Empty retrieval answered from unrelated notes

| | |
|---|---|
| **Found** | 2026-12-17, while writing the regression suite against the first draft of `TfidfRetriever.search` |
| **Severity** | High for an assistant that promises grounded answers: it can produce an answer citing a source that shares no words with the question |
| **Reproduction** | Set `MIN_RELEVANCE_SCORE=0.0` and ask `"the of and"` (or `"?!? ... ---"`, or `"what is it?"`) |
| **Observed** | Every token is a stop word, so the TF-IDF query vector is all zeros and every cosine score is `0.0`. The filter `score >= min_score` kept all of them, so three unrelated passages (`py-venv`, `py-exceptions`, `py-logging`) were returned as context and sent to the LLM. With the offline mock LLM, the API refused but still listed the three passages as sources ([`DA-001_before_fix_response.json`](evidence/DA-001_before_fix_response.json)). With a less cautious LLM (simulated with a mock), the pipeline returned an answer citing `py-venv` |
| **Expected** | No shared terms means no evidence: refuse with `no_supporting_source`, list no sources, and never call the LLM |
| **Root cause** | The relevance check depended entirely on a configurable threshold. A score of exactly 0 passed whenever the threshold was 0 |
| **Fix** | `app/retriever.py`: passages with `score <= 0` are never returned, whatever `min_score` is (same rule in the embedding backend) |
| **Regression tests** | `test_da001_query_without_terms_returns_no_passages_even_at_zero_threshold` (3 cases), `test_da001_query_without_terms_is_refused_end_to_end` (3 cases), `test_da001_llm_is_never_called_with_empty_context` |
| **Evidence** | Before the fix, 7 failed ([`DA-001_before_fix_pytest.txt`](evidence/DA-001_before_fix_pytest.txt)). After the fix, 7 passed ([`DA-001_after_fix_pytest.txt`](evidence/DA-001_after_fix_pytest.txt)) |

## DA-002: Streamed oversized body returned 400 instead of 413

| | |
|---|---|
| **Found** | 2026-12-17, on the first full test run |
| **Severity** | Medium. The size limit still held (the request was rejected), but the client got the wrong status, and monitoring for 413s would never see these attacks |
| **Reproduction** | `POST /ask` with an 8 KiB body sent as chunks, with no `Content-Length` header |
| **Observed** | HTTP 400 `"There was an error parsing the body"` ([`DA-002_before_fix_trace.txt`](evidence/DA-002_before_fix_trace.txt)) |
| **Investigation** | A spy on `Request.body()` showed that the body-size middleware's `HTTPException(413)` reached FastAPI as `ExceptionGroup[HTTPException]`. The request-context middleware was written with `@app.middleware("http")` (Starlette's `BaseHTTPMiddleware`), which runs the downstream app inside an anyio task group. The group wrapped the exception, and FastAPI's body reader only re-raises a bare `HTTPException`, so it fell through to its generic 400 handler |
| **Fix** | `RequestContextMiddleware` in `app/main.py` rewritten as a plain ASGI middleware. It adds the request ID and security headers by wrapping `send` |
| **Regression test** | `test_da002_streamed_oversized_body_is_rejected_with_413` |
