"""FastAPI application: HTTP layer, security middleware and error mapping.

Run locally:  uvicorn app.main:app --reload
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import __version__
from app.config import Settings
from app.llm import LLMClient, LLMError, build_llm
from app.logging_config import configure_logging
from app.models import (
    AskRequest,
    AskResponse,
    ErrorResponse,
    HealthResponse,
    SourceMetadata,
    SourceRef,
)
from app.pipeline import DocumentAssistant
from app.retriever import Retriever, build_retriever
from app.security import SECRETS, RateLimiter, api_key_is_valid, question_fingerprint, redact

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
HTTP_ERROR_NAMES = {
    401: "unauthorized",
    404: "not_found",
    413: "payload_too_large",
    429: "rate_limited",
}


class BodySizeLimitMiddleware:
    """Reject request bodies larger than `max_bytes` with HTTP 413 (OWASP API4).

    Checks Content-Length first (cheap rejection before reading anything) and also counts
    streamed bytes, so chunked requests without a Content-Length cannot bypass the limit.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = dict(scope.get("headers", [])).get(b"content-length")
        if declared is not None:
            try:
                too_large = int(declared) > self.max_bytes
            except ValueError:
                await self._reject(scope, receive, send, 400, "Invalid Content-Length header.")
                return
            if too_large:
                await self._reject(scope, receive, send, 413, self._message())
                return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # Starlette's HTTPException is re-raised by FastAPI's body reader and
                    # turned into a 413 by the exception middleware.
                    raise StarletteHTTPException(status_code=413, detail=self._message())
            return message

        await self.app(scope, limited_receive, send)

    def _message(self) -> str:
        return f"Request body exceeds {self.max_bytes} bytes."

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, status: int, detail: str) -> None:
        error = "payload_too_large" if status == 413 else "bad_request"
        response = JSONResponse({"error": error, "detail": detail}, status_code=status)
        response.headers.update(SECURITY_HEADERS)
        await response(scope, receive, send)


class RequestContextMiddleware:
    """Assign a request ID, add security headers and write one access-log line per request.

    Implemented as plain ASGI on purpose (defect DA-002): Starlette's BaseHTTPMiddleware
    (`@app.middleware("http")`) runs the app in an anyio task group, which wrapped the
    body-size HTTPException in an ExceptionGroup and turned a 413 into a generic 400.
    """

    def __init__(self, app: ASGIApp, logger: logging.Logger) -> None:
        self.app = app
        self.logger = logger

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = uuid.uuid4().hex[:16]
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        status = 500

        async def send_with_headers(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
                headers["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            self.logger.info(
                "http_request",
                extra={
                    "request_id": request_id,
                    "method": scope.get("method"),
                    "path": scope.get("path"),
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )


def create_app(
    settings: Settings | None = None,
    *,
    retriever: Retriever | None = None,
    llm: LLMClient | None = None,
) -> FastAPI:
    """Application factory. Tests inject settings, a retriever and fake LLMs here."""
    settings = settings or Settings.from_env()
    logger = configure_logging(settings.log_level)
    SECRETS.register(settings.secret_values())

    retriever = retriever or build_retriever(settings)
    llm = llm or build_llm(settings)
    assistant = DocumentAssistant(retriever, llm, settings)
    limiter = RateLimiter(settings.rate_limit_per_minute, window_seconds=60.0)

    app = FastAPI(
        title="Document Assistant",
        version=__version__,
        description="Grounded question answering over a small corpus of study notes.",
        docs_url="/docs" if settings.enable_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.enable_docs else None,
    )
    app.state.settings = settings
    app.state.assistant = assistant
    app.state.rate_limiter = limiter

    if not settings.auth_enabled:
        logger.warning("auth_disabled", extra={"hint": "set APP_API_KEYS to require X-API-Key"})
    if settings.llm_mode == "gemini" and not llm.configured:
        logger.warning("llm_not_configured", extra={"llm_mode": settings.llm_mode})

    # ---------------------------------------------------------------- middleware
    # The last one added runs first (outermost): oversized bodies never reach the app.
    app.add_middleware(RequestContextMiddleware, logger=logger)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)

    # ---------------------------------------------------------------- dependencies
    def enforce_rate_limit(request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client):
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded. Try again later.",
                headers={"Retry-After": str(limiter.retry_after(client))},
            )

    def require_api_key(
        x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    ) -> None:
        if settings.auth_enabled and not api_key_is_valid(x_api_key, settings.api_keys):
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid API key.",
                headers={"WWW-Authenticate": "ApiKey"},
            )

    protected = [Depends(enforce_rate_limit), Depends(require_api_key)]

    # ---------------------------------------------------------------- error handlers
    def _request_id(request: Request) -> str | None:
        return getattr(request.state, "request_id", None)

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not echo the submitted input back (it may be huge or contain secrets).
        problems = [
            {"loc": list(err.get("loc", [])), "msg": err.get("msg", "invalid")}
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": "validation_error",
                "detail": problems,
                "request_id": _request_id(request),
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def on_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        body = ErrorResponse(
            error=HTTP_ERROR_NAMES.get(exc.status_code, "http_error"),
            detail=str(exc.detail),
            request_id=_request_id(request),
        )
        return JSONResponse(
            status_code=exc.status_code, content=body.model_dump(), headers=exc.headers
        )

    @app.exception_handler(LLMError)
    async def on_llm_error(request: Request, exc: LLMError) -> JSONResponse:
        logger.error(
            "llm_error",
            extra={
                "request_id": _request_id(request),
                "error_type": type(exc).__name__,
                "error": redact(str(exc)),
            },
        )
        body = ErrorResponse(
            error=type(exc).__name__, detail=exc.public_message, request_id=_request_id(request)
        )
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(Exception)
    async def on_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_error",
            extra={"request_id": _request_id(request), "error_type": type(exc).__name__},
        )
        body = ErrorResponse(
            error="internal_error",
            detail="An unexpected error occurred.",
            request_id=_request_id(request),
        )
        return JSONResponse(status_code=500, content=body.model_dump())

    # ---------------------------------------------------------------- routes
    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            version=__version__,
            llm_mode=settings.llm_mode,
            llm_configured=llm.configured,
            retriever=retriever.name,
            documents=len(retriever.documents),
            auth_enabled=settings.auth_enabled,
        )

    @app.get("/sources", response_model=list[SourceMetadata], dependencies=protected)
    async def list_sources() -> list[SourceMetadata]:
        return [SourceMetadata(**doc.metadata()) for doc in retriever.documents]

    @app.post(
        "/ask",
        response_model=AskResponse,
        dependencies=protected,
        responses={
            401: {"model": ErrorResponse},
            413: {"model": ErrorResponse},
            422: {"description": "Invalid request"},
            429: {"model": ErrorResponse},
            502: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
            504: {"model": ErrorResponse},
        },
    )
    async def ask(body: AskRequest, request: Request) -> AskResponse:
        if len(body.question) > settings.max_question_chars:
            raise RequestValidationError(
                [
                    {
                        "loc": ("body", "question"),
                        "msg": f"question must be at most {settings.max_question_chars} characters",
                        "type": "string_too_long",
                    }
                ]
            )
        started = time.perf_counter()
        result = await assistant.answer(body.question, body.top_k)
        cited = set(result.citations)
        logger.info(
            "ask_completed",
            extra={
                "request_id": request.state.request_id,
                # Privacy: log a fingerprint and length, never the question text itself.
                "question_sha256_12": question_fingerprint(body.question),
                "question_chars": len(body.question),
                "answered": result.answered,
                "refusal_reason": result.refusal_reason,
                "sources": [p.source_id for p in result.passages],
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return AskResponse(
            answered=result.answered,
            answer=result.answer,
            refusal_reason=result.refusal_reason,
            citations=result.citations,
            sources=[
                SourceRef(
                    source_id=p.source_id,
                    title=p.title,
                    origin=p.document.origin,
                    score=p.score,
                    cited=p.source_id in cited,
                )
                for p in result.passages
            ],
            llm_mode=llm.mode,
            request_id=request.state.request_id,
        )

    return app


app = create_app()
