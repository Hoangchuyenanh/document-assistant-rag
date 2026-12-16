"""Runtime configuration loaded from environment variables (and an optional .env file).

Secrets (GEMINI_API_KEY, APP_API_KEYS) are only ever read from the environment. They are
never hard-coded, never returned by the API and are redacted from logs (see app/security.py).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CORPUS_PATH = PROJECT_ROOT / "data" / "corpus.json"

VALID_LLM_MODES = ("mock", "gemini")
VALID_RETRIEVERS = ("tfidf", "embedding")


class ConfigError(ValueError):
    """Raised when an environment variable has an invalid value."""


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value


def _env_float(name: str, default: float, minimum: float = 0.0) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return value


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable application settings. Tests construct this directly instead of using env vars."""

    llm_mode: str = "mock"
    gemini_api_key: str | None = field(default=None, repr=False)
    gemini_model: str = "gemini-2.5-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    llm_timeout_seconds: float = 10.0

    retriever_backend: str = "tfidf"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    corpus_path: Path = DEFAULT_CORPUS_PATH
    min_relevance_score: float = 0.10
    default_top_k: int = 3

    max_question_chars: int = 500
    max_body_bytes: int = 4096
    rate_limit_per_minute: int = 30

    api_keys: tuple[str, ...] = field(default=(), repr=False)
    enable_docs: bool = True
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if self.llm_mode not in VALID_LLM_MODES:
            raise ConfigError(f"LLM_MODE must be one of {VALID_LLM_MODES}")
        if self.retriever_backend not in VALID_RETRIEVERS:
            raise ConfigError(f"RETRIEVER_BACKEND must be one of {VALID_RETRIEVERS}")

    @property
    def auth_enabled(self) -> bool:
        return len(self.api_keys) > 0

    def secret_values(self) -> list[str]:
        """Every configured secret, so the log redactor can mask exact matches."""
        secrets = [k for k in self.api_keys if k]
        if self.gemini_api_key:
            secrets.append(self.gemini_api_key)
        return secrets

    @classmethod
    def from_env(cls, env_file: str | os.PathLike[str] | None = None) -> Settings:
        # override=False: real environment variables win over the .env file.
        load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
        api_keys = tuple(k.strip() for k in os.getenv("APP_API_KEYS", "").split(",") if k.strip())
        corpus = os.getenv("CORPUS_PATH")
        return cls(
            llm_mode=os.getenv("LLM_MODE", "mock").strip().lower(),
            gemini_api_key=(os.getenv("GEMINI_API_KEY") or "").strip() or None,
            gemini_model=os.getenv("GEMINI_MODEL", cls.gemini_model).strip(),
            llm_timeout_seconds=_env_float("LLM_TIMEOUT_SECONDS", cls.llm_timeout_seconds, 0.1),
            retriever_backend=os.getenv("RETRIEVER_BACKEND", "tfidf").strip().lower(),
            embedding_model=os.getenv("EMBEDDING_MODEL", cls.embedding_model).strip(),
            corpus_path=Path(corpus) if corpus else DEFAULT_CORPUS_PATH,
            min_relevance_score=_env_float("MIN_RELEVANCE_SCORE", cls.min_relevance_score, 0.0),
            default_top_k=_env_int("DEFAULT_TOP_K", cls.default_top_k),
            max_question_chars=_env_int("MAX_QUESTION_CHARS", cls.max_question_chars),
            max_body_bytes=_env_int("MAX_BODY_BYTES", cls.max_body_bytes),
            rate_limit_per_minute=_env_int("RATE_LIMIT_PER_MINUTE", cls.rate_limit_per_minute),
            api_keys=api_keys,
            enable_docs=_env_bool("ENABLE_DOCS", True),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        )
