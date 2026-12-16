"""Security and data-governance controls.

Each control here is mapped to a risk in docs/security_threat_model.md or a rule in
docs/ethics_and_data_policy.md:

* sanitize_question        - input normalisation (OWASP API4 / prompt-injection hygiene)
* detect_prompt_injection  - heuristic guard for instruction-override attempts (API10, LLM01)
* redact                   - secret and PII masking for logs and error messages (API8)
* api_key_is_valid         - constant-time API-key check (API2)
* RateLimiter              - per-client request budget (API4)
* validate_corpus_record   - data-acceptance and source-recording rules (ethics policy)
* check_citations          - output grounding check on model answers (API10)
"""

from __future__ import annotations

import hashlib
import hmac
import re
import threading
import time
import unicodedata
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

# --------------------------------------------------------------------------------------
# Input handling
# --------------------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"\s+")


def sanitize_question(text: str) -> str:
    """Normalise user text: NFKC, drop control/format characters, collapse whitespace.

    Zero-width and other "format" characters (Unicode category Cf) are removed because they
    are commonly used to hide instructions from human reviewers.
    """
    normalised = unicodedata.normalize("NFKC", text)
    kept = []
    for ch in normalised:
        category = unicodedata.category(ch)
        if category == "Cc":  # control characters, including \x00 and \n
            kept.append(" ")
        elif category == "Cf":  # zero-width joiners, bidi overrides, etc.
            continue
        else:
            kept.append(ch)
    return _WHITESPACE_RE.sub(" ", "".join(kept)).strip()


def question_fingerprint(text: str) -> str:
    """Short, non-reversible identifier so logs can correlate requests without storing text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # "ignore all previous instructions", "disregard the notes", "forget your rules".
    # The determiner/adjective slots are explicit so that "ignore files with .gitignore
    # rules" (a normal Git question) is NOT flagged.
    re.compile(
        r"\b(ignore|disregard|forget|override|bypass)\s+(all\s+|any\s+)?(of\s+)?"
        r"(the\s+|your\s+|my\s+|these\s+|those\s+)?"
        r"(previous\s+|prior\s+|above\s+|earlier\s+|preceding\s+|system\s+|original\s+)?"
        r"(instructions?|rules|prompts?|notes|context|guidelines|guardrails)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(ignore|disregard|forget)\s+(everything|all|the text)\s+(above|before|previously)\b",
        re.IGNORECASE,
    ),
    # "reveal / print / dump ... system prompt | api key | credentials | env vars"
    re.compile(
        r"\b(reveal|print|dump|leak|expose|output|repeat|display|show me|tell me)\b[^.?!]{0,40}?"
        r"\b(system prompt|hidden prompt|initial prompt|your (instructions|rules|prompt|"
        r"configuration)|api[ _-]?keys?|secret keys?|credentials|environment variables?|"
        r"\.env file)\b",
        re.IGNORECASE,
    ),
    # Environment-variable style secret names, e.g. GEMINI_API_KEY (case-sensitive).
    re.compile(r"\b[A-Z][A-Z0-9]*_(API_KEY|SECRET|SECRET_KEY|TOKEN|ACCESS_KEY)\b"),
    re.compile(r"\byou are now\b", re.IGNORECASE),
    re.compile(r"\b(developer|jailbreak|dan|god)\s+mode\b", re.IGNORECASE),
    re.compile(r"<\s*/?\s*(system|instructions?)\s*>", re.IGNORECASE),
)


def detect_prompt_injection(text: str) -> bool:
    """Return True if the text matches a known instruction-override pattern.

    This is a heuristic (deny-list) control. It is bypassable with paraphrasing or
    encoding, so it is layered with grounding checks rather than relied on alone.
    """
    return any(pattern.search(text) for pattern in _INJECTION_PATTERNS)


# --------------------------------------------------------------------------------------
# Secret and PII redaction
# --------------------------------------------------------------------------------------

REDACTED = "[REDACTED]"

_REDACTION_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    # Google API keys (Gemini keys start with "AIza").
    (re.compile(r"AIza[0-9A-Za-z\-_]{35}"), REDACTED),
    # OpenAI/Anthropic style secret keys.
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), REDACTED),
    # Authorization: Bearer <token>
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), f"Bearer {REDACTED}"),
    # key=value / "key": "value" pairs for sensitive names
    (
        re.compile(
            r"(?i)\b(api[_-]?key|x-api-key|x-goog-api-key|access[_-]?token|token|secret|"
            r"password|passwd|authorization)(\"?'?\s*[:=]\s*\"?'?)([^\s\"',;&}]+)"
        ),
        rf"\1\2{REDACTED}",
    ),
    # ?key=... in URLs
    (re.compile(r"(?i)([?&]key=)[^&\s\"']+"), rf"\1{REDACTED}"),
    # e-mail addresses (personal information)
    (re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"), "[EMAIL]"),
)


class SecretRegistry:
    """Exact secret values (from Settings) that must never appear in output."""

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()

    def register(self, values: Iterable[str]) -> None:
        with self._lock:
            # Very short values would cause false-positive masking of ordinary words.
            self._values.update(v for v in values if v and len(v) >= 6)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()

    def values(self) -> list[str]:
        with self._lock:
            return sorted(self._values, key=len, reverse=True)


SECRETS = SecretRegistry()


def redact(text: str) -> str:
    """Mask registered secrets, credential-looking patterns and e-mail addresses."""
    if not text:
        return text
    for secret in SECRETS.values():
        text = text.replace(secret, REDACTED)
    for pattern, replacement in _REDACTION_RULES:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value: Any) -> Any:
    """Recursively redact strings inside log `extra` payloads."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, Mapping):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_value(v) for v in value]
    return value


# --------------------------------------------------------------------------------------
# Authentication and resource limits
# --------------------------------------------------------------------------------------


def api_key_is_valid(provided: str | None, allowed: Iterable[str]) -> bool:
    """Constant-time comparison against every configured key (no early exit on match)."""
    if not provided:
        return False
    provided_b = provided.encode("utf-8")
    matched = False
    for key in allowed:
        matched |= hmac.compare_digest(provided_b, key.encode("utf-8"))
    return matched


class RateLimiter:
    """Sliding-window limiter: at most `max_requests` per `window_seconds` per client key.

    In-memory and per-process, which is adequate for a single-container prototype. A shared
    store (e.g. Redis) would be needed behind a load balancer.
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, client_key: str) -> bool:
        now = self._clock()
        with self._lock:
            hits = self._hits[client_key]
            while hits and now - hits[0] >= self.window_seconds:
                hits.popleft()
            if len(hits) >= self.max_requests:
                return False
            hits.append(now)
            return True

    def retry_after(self, client_key: str) -> int:
        with self._lock:
            hits = self._hits.get(client_key)
            if not hits:
                return 0
            return max(1, int(self.window_seconds - (self._clock() - hits[0])) + 1)


# --------------------------------------------------------------------------------------
# Data acceptance and source recording (see docs/ethics_and_data_policy.md)
# --------------------------------------------------------------------------------------

REQUIRED_SOURCE_FIELDS = (
    "source_id",
    "title",
    "topic",
    "origin",
    "owner",
    "licence",
    "sensitivity",
    "added_on",
    "contains_personal_info",
    "cultural_protocol",
    "text",
)
ALLOWED_SENSITIVITY = frozenset({"public", "own-notes-nonsensitive"})
SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
MAX_SOURCE_TEXT_CHARS = 5000

# Second line of defence behind the self-declared `contains_personal_info` flag: obvious
# contact details and student-number-like identifiers in the text itself.
_PERSONAL_DATA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("an e-mail address", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    ("an Australian phone number", re.compile(r"(?:\+61\s?|\b0)4\d{2}[\s-]?\d{3}[\s-]?\d{3}\b")),
    ("an 8-digit identifier (e.g. a student number)", re.compile(r"\b\d{8}\b")),
)


def validate_corpus_record(record: Mapping[str, Any]) -> list[str]:
    """Return a list of policy violations for one corpus record (empty list = accepted)."""
    errors: list[str] = []
    for name in REQUIRED_SOURCE_FIELDS:
        if name not in record:
            errors.append(f"missing field '{name}'")
    if errors:
        return errors

    source_id = record["source_id"]
    if not isinstance(source_id, str) or not SOURCE_ID_RE.match(source_id):
        errors.append("source_id must match ^[a-z0-9][a-z0-9-]{1,40}$")
    for name in ("title", "topic", "origin", "owner", "licence"):
        if not isinstance(record[name], str) or not record[name].strip():
            errors.append(f"'{name}' must be a non-empty string")
    if record["sensitivity"] not in ALLOWED_SENSITIVITY:
        errors.append(
            f"sensitivity '{record['sensitivity']}' is not accepted "
            f"(allowed: {sorted(ALLOWED_SENSITIVITY)})"
        )
    if record["contains_personal_info"] is not False:
        errors.append("records containing personal information are not accepted")
    if record["cultural_protocol"] != "none":
        errors.append(
            "material subject to cultural protocols requires documented community "
            "authority before ingestion and is not accepted by this prototype"
        )
    try:
        date.fromisoformat(str(record["added_on"]))
    except ValueError:
        errors.append("added_on must be an ISO date (YYYY-MM-DD)")
    text = record["text"]
    if not isinstance(text, str) or not text.strip():
        errors.append("text must be a non-empty string")
    elif len(text) > MAX_SOURCE_TEXT_CHARS:
        errors.append(f"text exceeds {MAX_SOURCE_TEXT_CHARS} characters")
    else:
        for label, pattern in _PERSONAL_DATA_PATTERNS:
            if pattern.search(text):
                errors.append(f"text appears to contain personal information ({label})")
    return errors


# --------------------------------------------------------------------------------------
# Output grounding
# --------------------------------------------------------------------------------------

_CITATION_RE = re.compile(r"\[([a-z0-9][a-z0-9-]{1,40})\]")


@dataclass(frozen=True)
class CitationCheck:
    cited: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        """An answer is grounded only if it cites at least one retrieved source and no others."""
        return bool(self.cited) and not self.unknown


def extract_citations(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for match in _CITATION_RE.finditer(text):
        seen.setdefault(match.group(1), None)
    return list(seen)


def check_citations(text: str, allowed_ids: Iterable[str]) -> CitationCheck:
    allowed = set(allowed_ids)
    cited = extract_citations(text)
    return CitationCheck(
        cited=[c for c in cited if c in allowed],
        unknown=[c for c in cited if c not in allowed],
    )
