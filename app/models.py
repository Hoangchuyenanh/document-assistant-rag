"""HTTP request/response contracts.

The models whitelist both directions: unknown request fields are rejected (extra="forbid")
and responses only expose the fields declared here, never internal objects.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security import sanitize_question

# Hard upper bound enforced by the schema itself. The configurable (usually smaller)
# limit from Settings.max_question_chars is checked in the endpoint.
ABSOLUTE_MAX_QUESTION_CHARS = 2000
MAX_TOP_K = 5

RefusalReason = Literal["no_supporting_source", "unsafe_request", "ungrounded_model_output"]


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(
        ...,
        min_length=1,
        max_length=ABSOLUTE_MAX_QUESTION_CHARS,
        description="A question about the study notes.",
        examples=["What is the difference between authentication and authorisation?"],
    )
    top_k: int | None = Field(
        default=None, ge=1, le=MAX_TOP_K, description="How many passages to retrieve (1-5)."
    )

    @field_validator("question")
    @classmethod
    def _clean_question(cls, value: str) -> str:
        cleaned = sanitize_question(value)
        if not cleaned:
            raise ValueError("question must contain visible text")
        return cleaned


class SourceRef(BaseModel):
    source_id: str
    title: str
    origin: str
    score: float = Field(description="Retrieval similarity score (0-1).")
    cited: bool = Field(description="Whether the answer cites this source.")


class AskResponse(BaseModel):
    answered: bool
    answer: str
    refusal_reason: RefusalReason | None = None
    citations: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    llm_mode: str
    request_id: str


class SourceMetadata(BaseModel):
    source_id: str
    title: str
    topic: str
    origin: str
    owner: str
    licence: str
    sensitivity: str
    added_on: str


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    llm_mode: str
    llm_configured: bool
    retriever: str
    documents: int
    auth_enabled: bool


class ErrorResponse(BaseModel):
    error: str
    detail: str
    request_id: str | None = None
