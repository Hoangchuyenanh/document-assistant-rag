"""Regression tests for defects found during development. See docs/defect_log.md.

DA-001 - Empty retrieval answered from unrelated notes
------------------------------------------------------
Reproduction (first draft of TfidfRetriever.search):
    MIN_RELEVANCE_SCORE=0.0, question "the of and"
    -> every token is a stop word, so the TF-IDF query vector is all zeros
    -> every cosine score is 0.0, and the filter `score >= min_score` kept all of them
    -> three unrelated passages (py-venv, py-exceptions, py-logging) were returned
       as "relevant" context and handed to the LLM.
Expected: a query that shares no terms with any note has no supporting source, so the
pipeline must refuse ("no_supporting_source") whatever the configured threshold is.
Fix: retrieval never returns a passage with score <= 0 (no shared terms = no evidence).

DA-002 - Streamed oversized body returned 400 instead of 413
------------------------------------------------------------
Reproduction: POST /ask with an 8 KiB body sent in chunks (no Content-Length header).
The body-size middleware raised HTTPException(413) while the body was being read, but the
request-context middleware was written with @app.middleware("http") (BaseHTTPMiddleware),
which runs the app inside an anyio task group. The exception reached FastAPI's body reader
as ExceptionGroup[HTTPException], so FastAPI answered 400 "There was an error parsing the
body". The limit still held, but the client got the wrong status and the control was
invisible in monitoring.
Fix: RequestContextMiddleware rewritten as a plain ASGI middleware.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

from app.pipeline import DocumentAssistant
from tests.conftest import mock_llm

NO_TERM_QUERIES = [
    "the of and",  # stop words only
    "?!? ... ---",  # punctuation only
    "what is it?",  # stop words only, phrased as a question
]


@pytest.mark.parametrize("query", NO_TERM_QUERIES)
def test_da001_query_without_terms_returns_no_passages_even_at_zero_threshold(retriever, query):
    assert retriever.search(query, top_k=3, min_score=0.0) == []


@pytest.mark.parametrize("query", NO_TERM_QUERIES)
def test_da001_query_without_terms_is_refused_end_to_end(make_client, auth, query):
    client = make_client(min_relevance_score=0.0)
    response = client.post("/ask", json={"question": query}, headers=auth)

    assert response.status_code == 200
    body = response.json()
    assert body["answered"] is False
    assert body["refusal_reason"] == "no_supporting_source"
    assert body["sources"] == []


def test_da001_llm_is_never_called_with_empty_context(retriever, settings):
    llm = mock_llm("should never be produced [py-venv]")
    assistant = DocumentAssistant(
        retriever, llm, dataclasses.replace(settings, min_relevance_score=0.0)
    )

    result = asyncio.run(assistant.answer("the of and"))

    assert result.refusal_reason == "no_supporting_source"
    llm.generate.assert_not_awaited()


def test_da002_streamed_oversized_body_is_rejected_with_413(client, auth):
    chunks = (b"a" * 1024 for _ in range(8))  # generator body: sent chunked, no Content-Length
    response = client.post(
        "/ask", content=chunks, headers={**auth, "Content-Type": "application/json"}
    )

    assert response.status_code == 413
    assert response.json()["error"] == "payload_too_large"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
