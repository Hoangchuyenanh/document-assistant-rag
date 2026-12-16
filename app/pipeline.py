"""The retrieval -> grounded generation pipeline, independent of HTTP.

Order of checks (each one can end the request early with an explicit refusal):
1. Prompt-injection heuristic on the question            -> refusal "unsafe_request"
2. Retrieval with a minimum relevance score              -> refusal "no_supporting_source"
3. Generation under a hard timeout                       -> LLMTimeoutError (HTTP 504)
4. Model says the sources are insufficient               -> refusal "no_supporting_source"
5. Citation check: must cite >= 1 retrieved source only   -> refusal "ungrounded_model_output"
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from app.config import Settings
from app.llm import LLMClient, LLMTimeoutError
from app.retriever import RetrievedPassage, Retriever
from app.security import check_citations, detect_prompt_injection, sanitize_question

REFUSAL_MESSAGES = {
    "no_supporting_source": (
        "I can't answer that from the study notes I have access to. No sufficiently relevant "
        "source was found, so I won't guess."
    ),
    "unsafe_request": (
        "I can't help with that request. I only answer questions about the study notes, and I "
        "don't change my instructions or reveal configuration."
    ),
    "ungrounded_model_output": (
        "I couldn't produce an answer that is supported by the retrieved sources, so I'm not "
        "returning one."
    ),
}


@dataclass
class AssistantResult:
    answered: bool
    answer: str
    refusal_reason: str | None = None
    passages: list[RetrievedPassage] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)

    @classmethod
    def refusal(
        cls, reason: str, passages: list[RetrievedPassage] | None = None
    ) -> AssistantResult:
        return cls(
            answered=False,
            answer=REFUSAL_MESSAGES[reason],
            refusal_reason=reason,
            passages=passages or [],
        )


class DocumentAssistant:
    def __init__(self, retriever: Retriever, llm: LLMClient, settings: Settings) -> None:
        self.retriever = retriever
        self.llm = llm
        self.settings = settings

    async def answer(self, question: str, top_k: int | None = None) -> AssistantResult:
        question = sanitize_question(question)
        if detect_prompt_injection(question):
            return AssistantResult.refusal("unsafe_request")

        passages = self.retriever.search(
            question,
            top_k=top_k or self.settings.default_top_k,
            min_score=self.settings.min_relevance_score,
        )
        if not passages:
            return AssistantResult.refusal("no_supporting_source")

        try:
            generation = await asyncio.wait_for(
                self.llm.generate(question, passages),
                timeout=self.settings.llm_timeout_seconds,
            )
        except TimeoutError as exc:
            raise LLMTimeoutError(
                f"generation exceeded {self.settings.llm_timeout_seconds}s"
            ) from exc

        if generation.refused:
            return AssistantResult.refusal("no_supporting_source", passages)

        check = check_citations(generation.text, (p.source_id for p in passages))
        if not check.valid:
            return AssistantResult.refusal("ungrounded_model_output", passages)

        return AssistantResult(
            answered=True,
            answer=generation.text,
            passages=passages,
            citations=check.cited,
        )
