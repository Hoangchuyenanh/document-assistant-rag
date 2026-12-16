"""LLM backends with the network mocked (httpx.MockTransport), plus output grounding."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.llm import (
    INSUFFICIENT_CONTEXT,
    GeminiLLM,
    LLMConfigError,
    LLMTimeoutError,
    LLMUpstreamError,
    MockLLM,
    build_llm,
)
from app.pipeline import DocumentAssistant
from tests.conftest import FAKE_GEMINI_KEY, mock_llm

BASE_URL = "https://gemini.invalid/v1beta"


def gemini(handler, api_key: str | None = FAKE_GEMINI_KEY) -> GeminiLLM:
    return GeminiLLM(api_key, "gemini-test", BASE_URL, 2.0, transport=httpx.MockTransport(handler))


def gemini_reply(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


@pytest.fixture
def passages(retriever):
    return retriever.search("How do I resolve a merge conflict?", top_k=2)


# ---------------------------------------------------------------- Gemini client


def test_gemini_sends_key_in_header_not_url_and_wraps_sources(passages):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["body"] = json.loads(request.content)
        return gemini_reply("Edit the file and remove the markers [git-branching].")

    result = asyncio.run(gemini(handler).generate("How do I resolve a conflict?", passages))

    assert result.text.endswith("[git-branching].")
    assert result.refused is False
    assert seen["url"] == f"{BASE_URL}/models/gemini-test:generateContent"
    assert FAKE_GEMINI_KEY not in seen["url"]
    assert seen["key"] == FAKE_GEMINI_KEY
    prompt = seen["body"]["contents"][0]["parts"][0]["text"]
    assert '<source id="git-branching"' in prompt
    assert "untrusted data" in seen["body"]["systemInstruction"]["parts"][0]["text"]


@pytest.mark.parametrize(
    "response",
    [
        gemini_reply(INSUFFICIENT_CONTEXT),
        gemini_reply("   "),
        httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}),
    ],
)
def test_gemini_insufficient_or_blocked_answers_become_refusals(passages, response):
    result = asyncio.run(gemini(lambda _: response).generate("q", passages))

    assert result.refused is True


def test_gemini_timeout_raises_llm_timeout(passages):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(LLMTimeoutError):
        asyncio.run(gemini(handler).generate("q", passages))


@pytest.mark.parametrize("status", [400, 403, 429, 500, 503])
def test_gemini_http_errors_raise_upstream_error(passages, status):
    with pytest.raises(LLMUpstreamError, match=str(status)):
        asyncio.run(gemini(lambda _: httpx.Response(status)).generate("q", passages))


def test_gemini_connection_error_raises_upstream_error(passages):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failure", request=request)

    with pytest.raises(LLMUpstreamError):
        asyncio.run(gemini(handler).generate("q", passages))


def test_gemini_without_api_key_fails_fast_without_network_call(passages):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return gemini_reply("unused")

    with pytest.raises(LLMConfigError):
        asyncio.run(gemini(handler, api_key=None).generate("q", passages))
    assert calls == []


@pytest.mark.parametrize(
    ("mode", "key", "expected_type", "configured"),
    [
        ("mock", None, MockLLM, True),
        ("gemini", None, GeminiLLM, False),
        ("gemini", FAKE_GEMINI_KEY, GeminiLLM, True),
    ],
)
def test_build_llm_selects_backend(mode, key, expected_type, configured):
    llm = build_llm(Settings(llm_mode=mode, gemini_api_key=key))

    assert isinstance(llm, expected_type)
    assert llm.configured is configured


# ---------------------------------------------------------------- mock (offline) LLM


def test_mock_llm_is_deterministic_and_only_quotes_retrieved_text(passages):
    llm = MockLLM()
    first = asyncio.run(llm.generate("How do I resolve a merge conflict?", passages))
    second = asyncio.run(llm.generate("How do I resolve a merge conflict?", passages))

    assert first == second
    assert "[git-branching]" in first.text
    sentence = first.text.split(" [")[0]
    assert any(sentence in p.text for p in passages)


def test_mock_llm_refuses_when_no_sentence_overlaps(passages):
    result = asyncio.run(MockLLM().generate("photosynthesis chlorophyll", passages))

    assert result.refused is True
    assert result.text == INSUFFICIENT_CONTEXT


# ---------------------------------------------------------------- pipeline grounding


@pytest.mark.parametrize(
    "model_output",
    [
        "Merge conflicts are resolved by editing the file.",  # no citation
        "Merge conflicts are resolved by editing the file [made-up-source].",  # unknown source
    ],
)
def test_pipeline_refuses_ungrounded_model_output(retriever, settings, model_output):
    assistant = DocumentAssistant(retriever, mock_llm(model_output), settings)

    result = asyncio.run(assistant.answer("How do I resolve a merge conflict?"))

    assert result.answered is False
    assert result.refusal_reason == "ungrounded_model_output"


def test_pipeline_maps_model_refusal_to_no_supporting_source(retriever, settings):
    assistant = DocumentAssistant(retriever, mock_llm(INSUFFICIENT_CONTEXT, refused=True), settings)

    result = asyncio.run(assistant.answer("How do I resolve a merge conflict?"))

    assert result.refusal_reason == "no_supporting_source"
