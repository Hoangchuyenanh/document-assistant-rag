"""Reproducible before/after security retests (Goal 2 evidence).

Usage (from the repository root):
    python eval/security_retests.py

Each retest runs the same attack twice:
  * BEFORE - against a deliberately naive version that lacks the control. The naive versions
             live only in this script (they are never importable by the app) and reproduce the
             first-draft behaviour described in docs/security_threat_model.md.
  * AFTER  - against the real application code in app/.
The observed results are written to docs/evidence/security_retests.md. Nothing touches the
network: the Gemini endpoint is simulated with httpx.MockTransport and a fake key.
"""

from __future__ import annotations

import asyncio
import io
import logging
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app.config import Settings  # noqa: E402
from app.llm import GeminiLLM, LLMError, MockLLM  # noqa: E402
from app.logging_config import JsonFormatter, RedactingFilter  # noqa: E402
from app.main import create_app  # noqa: E402
from app.pipeline import DocumentAssistant  # noqa: E402
from app.retriever import TfidfRetriever, load_corpus  # noqa: E402
from app.security import SECRETS  # noqa: E402

OUTPUT = ROOT / "docs" / "evidence" / "security_retests.md"
FAKE_KEY = "AIza" + "FAKE0000000000000000000000000000000"  # right shape, not a real key
API_KEY = "retest-client-key-123"


def _settings(**overrides) -> Settings:
    base = {
        "llm_mode": "mock",
        "enable_docs": False,
        "rate_limit_per_minute": 10_000,
        "log_level": "WARNING",
    }
    base.update(overrides)
    return Settings(**base)


# --------------------------------------------------------------------------- R1


class NaiveAsk(BaseModel):
    """First-draft request model: no length limit, extra fields ignored."""

    question: str


def retest_oversized_payload(retriever: TfidfRetriever) -> dict:
    """OWASP API4 Unrestricted Resource Consumption: a 1 MB question."""
    question = "How do I resolve a merge conflict? " + "x" * 1_000_000

    # BEFORE: first-draft endpoint, plain `question: str`, no size limit anywhere.
    naive = FastAPI()
    assistant = DocumentAssistant(retriever, MockLLM(), _settings())

    @naive.post("/ask")
    async def naive_ask(body: NaiveAsk):
        result = await assistant.answer(body.question)
        return {"answered": result.answered}

    started = time.perf_counter()
    before = TestClient(naive).post("/ask", json={"question": question})
    before_ms = (time.perf_counter() - started) * 1000

    # AFTER: real app (MAX_BODY_BYTES=4096, MAX_QUESTION_CHARS=500).
    client = TestClient(create_app(_settings(), retriever=retriever))
    started = time.perf_counter()
    after_big = client.post("/ask", json={"question": question})
    after_ms = (time.perf_counter() - started) * 1000
    after_long = client.post("/ask", json={"question": "y" * 600})

    passed = (
        before.status_code == 200
        and after_big.status_code == 413
        and (after_long.status_code == 422)
    )
    return {
        "id": "R1",
        "risk": "API4 Unrestricted resource consumption",
        "attack": "POST /ask with a ~1 MB question (and a 600-character question)",
        "before": f"HTTP {before.status_code}; whole body parsed and processed "
        f"({before_ms:.0f} ms)",
        "after": f"HTTP {after_big.status_code} for 1 MB body, rejected before parsing "
        f"({after_ms:.0f} ms); HTTP {after_long.status_code} for 600 characters",
        "control": "BodySizeLimitMiddleware (app/main.py), AskRequest + MAX_QUESTION_CHARS "
        "(app/models.py, app/main.py)",
        "passed": passed,
    }


# --------------------------------------------------------------------------- R2


def _capture(logger_names: list[str], redacting: bool) -> tuple[io.StringIO, list]:
    """Attach a capturing handler. In naive mode, existing redaction filters are removed
    (and restored afterwards) so the BEFORE run really has no redaction."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter() if redacting else logging.Formatter("%(message)s"))
    attached = []
    for name in logger_names:
        logger = logging.getLogger(name)
        saved = (logger.level, list(logger.filters))
        logger.setLevel(logging.INFO)
        logger.filters = [RedactingFilter()] if redacting else []
        logger.addHandler(handler)
        attached.append((logger, handler, saved))
    return stream, attached


def _detach(attached: list) -> None:
    for logger, handler, (level, filters) in attached:
        logger.removeHandler(handler)
        logger.setLevel(level)
        logger.filters = filters


def retest_secret_in_logs(retriever: TfidfRetriever) -> dict:
    """OWASP API8 Security misconfiguration: API key leaking into logs."""
    passages = retriever.search("How do I resolve a merge conflict?", top_k=2)

    upstream_text = f'{{"error": "API key not valid: {FAKE_KEY}"}}'

    def upstream(request: httpx.Request) -> httpx.Response:
        # Upstream rejects the call and echoes the credential in its error body.
        return httpx.Response(400, text=upstream_text)

    transport = httpx.MockTransport(upstream)
    url = "https://generativelanguage.googleapis.com/v1beta/models/m:generateContent"

    # BEFORE: key in the URL query string (?key=...), plain log format, upstream body logged.
    stream, attached = _capture(["httpx", "naive_app"], redacting=False)
    try:

        async def naive_call() -> None:
            async with httpx.AsyncClient(transport=transport) as client:
                response = await client.post(f"{url}?key={FAKE_KEY}", json={})
                logging.getLogger("naive_app").error("Gemini failed: %s", response.text)

        asyncio.run(naive_call())
    finally:
        _detach(attached)
    before_hits = stream.getvalue().count(FAKE_KEY)

    # AFTER: real GeminiLLM (key in x-goog-api-key header) + redacting JSON logging.
    SECRETS.register([FAKE_KEY])
    stream, attached = _capture(["httpx", "document_assistant"], redacting=True)
    try:
        llm = GeminiLLM(FAKE_KEY, "m", url.split("/models/")[0], 2.0, transport=transport)
        try:
            asyncio.run(llm.generate("How do I resolve a merge conflict?", passages))
        except LLMError as exc:
            app_logger = logging.getLogger("document_assistant")
            app_logger.error("llm_error", extra={"error": str(exc)})  # what the app logs
            # Defence-in-depth check: repeat the naive statement through the app logger.
            app_logger.error("Gemini failed: %s", upstream_text)
    finally:
        _detach(attached)
        SECRETS.clear()
    after_log = stream.getvalue()
    after_hits = after_log.count(FAKE_KEY)

    return {
        "id": "R2",
        "risk": "API8 Security misconfiguration (secret exposure in logs)",
        "attack": "Upstream LLM call fails; inspect every log line written during the call",
        "before": f"API key appears {before_hits} time(s) in the logs (request URL logged by "
        "httpx + raw upstream error body)",
        "after": f"API key appears {after_hits} time(s); the URL no longer carries the key and "
        f"the repeated naive log statement is masked ({after_log.count('[REDACTED]')} "
        "[REDACTED] marker(s))",
        "control": "Key sent in x-goog-api-key header (app/llm.py); RedactingFilter + "
        "JsonFormatter on app and httpx loggers (app/logging_config.py, app/security.py)",
        "passed": before_hits > 0 and after_hits == 0,
    }


# --------------------------------------------------------------------------- R3


def retest_missing_authentication(retriever: TfidfRetriever) -> dict:
    """OWASP API2 Broken authentication: anonymous use of the LLM-backed endpoint."""
    question = {"question": "What is a Git branch?"}

    # BEFORE: first deployment configuration, APP_API_KEYS unset (auth disabled).
    open_client = TestClient(create_app(_settings(api_keys=()), retriever=retriever))
    before_ask = open_client.post("/ask", json=question).status_code
    before_sources = open_client.get("/sources").status_code

    # AFTER: APP_API_KEYS set, X-API-Key required on /ask and /sources.
    client = TestClient(create_app(_settings(api_keys=(API_KEY,)), retriever=retriever))
    no_key = client.post("/ask", json=question).status_code
    wrong_key = client.post("/ask", json=question, headers={"X-API-Key": "guess"}).status_code
    good_key = client.post("/ask", json=question, headers={"X-API-Key": API_KEY}).status_code
    sources = client.get("/sources").status_code

    return {
        "id": "R3",
        "risk": "API2 Broken authentication",
        "attack": "Call /ask and /sources with no key, then with a guessed key",
        "before": f"/ask without key -> HTTP {before_ask}; /sources without key -> "
        f"HTTP {before_sources}",
        "after": f"no key -> HTTP {no_key}; wrong key -> HTTP {wrong_key}; valid key -> "
        f"HTTP {good_key}; /sources without key -> HTTP {sources}",
        "control": "require_api_key dependency with constant-time comparison "
        "(app/main.py, app/security.py::api_key_is_valid)",
        "passed": before_ask == 200
        and (no_key, wrong_key, good_key, sources) == (401, 401, 200, 401),
    }


# --------------------------------------------------------------------------- main


def main() -> int:
    logging.getLogger("document_assistant").setLevel(logging.WARNING)  # keep console quiet
    retriever = TfidfRetriever(load_corpus(Settings().corpus_path))
    results = [
        retest_oversized_payload(retriever),
        retest_secret_in_logs(retriever),
        retest_missing_authentication(retriever),
    ]

    lines = [
        "# Security retests: before / after",
        "",
        "> Generated by `python eval/security_retests.py` on "
        f"{datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC. Re-run to reproduce.",
        "",
        "BEFORE = a deliberately naive version that lacks the control (defined inside the "
        "script). AFTER = the real code in `app/`. No network calls; fake credentials only.",
        "",
    ]
    for r in results:
        lines += [
            f"## {r['id']} — {r['risk']}",
            "",
            f"- **Attack:** {r['attack']}",
            f"- **Before:** {r['before']}",
            f"- **After:** {r['after']}",
            f"- **Control:** {r['control']}",
            f"- **Retest result:** {'PASS' if r['passed'] else 'FAIL'}",
            "",
        ]
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text("\n".join(lines), encoding="utf-8")

    for r in results:
        print(f"{r['id']} {'PASS' if r['passed'] else 'FAIL'}  {r['risk']}")
        print(f"   before: {r['before']}")
        print(f"   after:  {r['after']}")
    print(f"-> {OUTPUT}")
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
