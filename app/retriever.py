"""Corpus loading (with data-acceptance checks) and passage retrieval.

Default backend: TF-IDF + cosine similarity (scikit-learn), which is fast, deterministic and
needs no model download, so it runs the same in CI, Docker and on a laptop.
Optional backend: sentence-transformers embeddings (RETRIEVER_BACKEND=embedding), installed
separately from requirements-embedding.txt.

Every passage keeps its source metadata so answers can always be traced to a `source_id`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer
from sklearn.metrics.pairwise import linear_kernel

from app.config import Settings
from app.security import validate_corpus_record


class CorpusValidationError(ValueError):
    """The corpus failed the data-acceptance policy. Loading fails closed."""


@dataclass(frozen=True)
class Document:
    source_id: str
    title: str
    topic: str
    origin: str
    owner: str
    licence: str
    sensitivity: str
    added_on: str
    text: str

    def metadata(self) -> dict[str, str]:
        return {
            "source_id": self.source_id,
            "title": self.title,
            "topic": self.topic,
            "origin": self.origin,
            "owner": self.owner,
            "licence": self.licence,
            "sensitivity": self.sensitivity,
            "added_on": self.added_on,
        }


@dataclass(frozen=True)
class RetrievedPassage:
    document: Document
    score: float

    @property
    def source_id(self) -> str:
        return self.document.source_id

    @property
    def title(self) -> str:
        return self.document.title

    @property
    def text(self) -> str:
        return self.document.text


def load_corpus(path: str | Path) -> list[Document]:
    """Load and validate the corpus. Any policy violation rejects the whole load."""
    raw: Any = json.loads(Path(path).read_text(encoding="utf-8"))
    records = raw["documents"] if isinstance(raw, dict) else raw
    if not isinstance(records, list):
        raise CorpusValidationError("corpus must be a list of records or {'documents': [...]}")

    problems: list[str] = []
    seen: set[str] = set()
    documents: list[Document] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            problems.append(f"record {index}: not an object")
            continue
        label = record.get("source_id", f"#{index}")
        errors = validate_corpus_record(record)
        if record.get("source_id") in seen:
            errors.append("duplicate source_id")
        if errors:
            problems.extend(f"record {label}: {e}" for e in errors)
            continue
        seen.add(record["source_id"])
        documents.append(
            Document(
                source_id=record["source_id"],
                title=record["title"].strip(),
                topic=record["topic"].strip(),
                origin=record["origin"].strip(),
                owner=record["owner"].strip(),
                licence=record["licence"].strip(),
                sensitivity=record["sensitivity"],
                added_on=str(record["added_on"]),
                text=record["text"].strip(),
            )
        )
    if problems:
        raise CorpusValidationError("; ".join(problems))
    if not documents:
        raise CorpusValidationError("corpus contains no documents")
    return documents


# --------------------------------------------------------------------------------------
# Text normalisation shared by the retriever, the mock LLM and the evaluation baseline
# --------------------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[a-z0-9]+")
STOP_WORDS = frozenset(ENGLISH_STOP_WORDS) | {"does", "using", "use", "used", "notes", "note"}


def _normalise_token(token: str) -> str:
    # British -> American spelling so "authorisation" matches "authorization".
    for british, american in (("isation", "ization"), ("ised", "ized"), ("ising", "izing")):
        if token.endswith(british):
            token = token[: -len(british)] + american
            break
    # Light plural stemming (consistent on both query and document side).
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith(("sses", "ches", "shes", "xes")):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    """Lower-case alphanumeric tokens with stop words removed and light stemming."""
    return [
        _normalise_token(t)
        for t in _TOKEN_RE.findall(text.lower())
        if t not in STOP_WORDS and len(t) > 1
    ]


# --------------------------------------------------------------------------------------
# Retrievers
# --------------------------------------------------------------------------------------


class Retriever(Protocol):
    name: str
    documents: list[Document]

    def search(
        self, query: str, top_k: int = 3, min_score: float = 0.0
    ) -> list[RetrievedPassage]: ...


def _index_text(doc: Document) -> str:
    return f"{doc.title}. {doc.topic}. {doc.text}"


class TfidfRetriever:
    name = "tfidf"

    def __init__(self, documents: list[Document]) -> None:
        if not documents:
            raise ValueError("cannot build an index over an empty corpus")
        self.documents = list(documents)
        self._vectorizer = TfidfVectorizer(
            tokenizer=tokenize,
            lowercase=False,
            token_pattern=None,
            ngram_range=(1, 2),
            sublinear_tf=True,
        )
        self._matrix = self._vectorizer.fit_transform([_index_text(d) for d in self.documents])

    def search(self, query: str, top_k: int = 3, min_score: float = 0.0) -> list[RetrievedPassage]:
        if top_k < 1:
            return []
        query_vec = self._vectorizer.transform([query])
        # Rows are L2-normalised by TfidfVectorizer, so the dot product is cosine similarity.
        scores = linear_kernel(query_vec, self._matrix).ravel()
        order = np.argsort(-scores, kind="stable")[:top_k]
        # DA-001: a score of 0 means the query shares no terms with the passage, i.e. there is
        # no evidence at all. Such passages are never returned, whatever min_score is set to.
        return [
            RetrievedPassage(self.documents[i], round(float(scores[i]), 4))
            for i in order
            if scores[i] > 0.0 and scores[i] >= min_score
        ]


class EmbeddingRetriever:
    """Dense retrieval with sentence-transformers (optional dependency)."""

    name = "embedding"

    def __init__(self, documents: list[Document], model_name: str) -> None:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # pragma: no cover - depends on optional install
            raise RuntimeError(
                "RETRIEVER_BACKEND=embedding needs: pip install -r requirements-embedding.txt"
            ) from exc
        if not documents:
            raise ValueError("cannot build an index over an empty corpus")
        self.documents = list(documents)
        self._model = SentenceTransformer(model_name)
        self._matrix = self._model.encode(
            [_index_text(d) for d in self.documents], normalize_embeddings=True
        )

    def search(self, query: str, top_k: int = 3, min_score: float = 0.0) -> list[RetrievedPassage]:
        if top_k < 1 or not tokenize(query):
            return []
        query_vec = self._model.encode([query], normalize_embeddings=True)[0]
        scores = self._matrix @ query_vec
        order = np.argsort(-scores, kind="stable")[:top_k]
        return [
            RetrievedPassage(self.documents[i], round(float(scores[i]), 4))
            for i in order
            if scores[i] > 0.0 and scores[i] >= min_score
        ]


def build_retriever(settings: Settings, documents: list[Document] | None = None) -> Retriever:
    docs = documents if documents is not None else load_corpus(settings.corpus_path)
    if settings.retriever_backend == "embedding":
        return EmbeddingRetriever(docs, settings.embedding_model)
    return TfidfRetriever(docs)
