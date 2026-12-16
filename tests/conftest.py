"""Shared fixtures. No test touches the network or needs a real API key."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Sequence
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_CORPUS_PATH, Settings
from app.llm import Generation
from app.main import create_app
from app.retriever import Document, RetrievedPassage, TfidfRetriever, load_corpus
from app.security import SECRETS

TEST_API_KEY = "test-key-0123456789"
FAKE_GEMINI_KEY = "AIza" + "X" * 35  # matches the real key format, but is not a real key


@pytest.fixture(scope="session")
def documents() -> list[Document]:
    return load_corpus(DEFAULT_CORPUS_PATH)


@pytest.fixture(scope="session")
def retriever(documents: list[Document]) -> TfidfRetriever:
    return TfidfRetriever(documents)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        llm_mode="mock",
        api_keys=(TEST_API_KEY,),
        rate_limit_per_minute=1000,
        enable_docs=False,
        llm_timeout_seconds=2.0,
    )


@pytest.fixture
def make_client(settings: Settings, retriever: TfidfRetriever) -> Callable[..., TestClient]:
    """Build a TestClient with optional setting overrides and an injected LLM."""

    def _make(llm: object | None = None, **overrides: object) -> TestClient:
        app = create_app(dataclasses.replace(settings, **overrides), retriever=retriever, llm=llm)
        return TestClient(app)

    return _make


@pytest.fixture
def client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client()


@pytest.fixture
def auth() -> dict[str, str]:
    return {"X-API-Key": TEST_API_KEY}


@pytest.fixture(autouse=True)
def _reset_secret_registry():
    yield
    SECRETS.clear()


# ---------------------------------------------------------------- fake LLMs


class SlowLLM:
    """Never answers within the configured timeout."""

    mode = "fake-slow"
    configured = True

    async def generate(self, question: str, passages: Sequence[RetrievedPassage]) -> Generation:
        await asyncio.sleep(5)
        return Generation("too late [git-basics]")


def mock_llm(text: str = "", refused: bool = False) -> Mock:
    """A unittest.mock stand-in whose generate() is an AsyncMock we can assert on."""
    llm = Mock()
    llm.mode = "fake-mock"
    llm.configured = True
    llm.generate = AsyncMock(return_value=Generation(text, refused=refused, model="fake"))
    return llm
