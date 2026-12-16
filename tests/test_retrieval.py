"""Retrieval quality, metadata preservation and corpus data-acceptance rules."""

from __future__ import annotations

import copy
import json

import pytest

from app.config import Settings
from app.retriever import (
    CorpusValidationError,
    TfidfRetriever,
    build_retriever,
    load_corpus,
    tokenize,
)


@pytest.fixture
def valid_record(documents) -> dict:
    record = dict(documents[0].metadata())
    record.update(
        text="A small valid note about Git.", contains_personal_info=False, cultural_protocol="none"
    )
    return record


def write_corpus(tmp_path, records) -> str:
    path = tmp_path / "corpus.json"
    path.write_text(json.dumps({"documents": records}), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------- corpus loading


def test_sample_corpus_loads_with_unique_ids_and_complete_provenance(documents):
    ids = [d.source_id for d in documents]

    assert len(documents) == 27
    assert len(ids) == len(set(ids))
    for doc in documents:
        meta = doc.metadata()
        assert all(meta.values()), f"{doc.source_id} has empty metadata"
        assert doc.sensitivity in {"public", "own-notes-nonsensitive"}


@pytest.mark.parametrize(
    ("mutation", "expected_error"),
    [
        (lambda r: r.pop("source_id"), "missing field 'source_id'"),
        (lambda r: r.pop("licence"), "missing field 'licence'"),
        (lambda r: r.update(source_id="Bad ID!"), "source_id must match"),
        (lambda r: r.update(sensitivity="personal"), "sensitivity 'personal' is not accepted"),
        (lambda r: r.update(contains_personal_info=True), "personal information"),
        (lambda r: r.update(cultural_protocol="restricted"), "community authority"),
        (lambda r: r.update(added_on="yesterday"), "ISO date"),
        (lambda r: r.update(text="   "), "text must be a non-empty string"),
        (lambda r: r.update(owner=""), "'owner' must be a non-empty string"),
    ],
)
def test_corpus_policy_violations_are_rejected(tmp_path, valid_record, mutation, expected_error):
    bad = copy.deepcopy(valid_record)
    mutation(bad)

    with pytest.raises(CorpusValidationError, match=expected_error):
        load_corpus(write_corpus(tmp_path, [bad]))


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Ask jane.doe@student.uts.edu.au for the group notes.", "e-mail"),
        ("Call me on 0412 345 678 before the lab.", "phone"),
        ("My student number is 12345678.", "8-digit"),
    ],
)
def test_personal_data_in_text_is_rejected_even_if_flag_says_false(
    tmp_path, valid_record, text, label
):
    record = dict(valid_record, text=text, contains_personal_info=False)

    with pytest.raises(CorpusValidationError, match=label):
        load_corpus(write_corpus(tmp_path, [record]))


def test_one_bad_record_rejects_the_whole_corpus(tmp_path, valid_record):
    """Fail closed: a partially valid corpus is not silently loaded."""
    bad = dict(valid_record, source_id="other-note", sensitivity="confidential")

    with pytest.raises(CorpusValidationError, match="other-note"):
        load_corpus(write_corpus(tmp_path, [valid_record, bad]))


def test_duplicate_source_ids_are_rejected(tmp_path, valid_record):
    with pytest.raises(CorpusValidationError, match="duplicate source_id"):
        load_corpus(write_corpus(tmp_path, [valid_record, dict(valid_record)]))


def test_empty_corpus_is_rejected(tmp_path):
    with pytest.raises(CorpusValidationError, match="no documents"):
        load_corpus(write_corpus(tmp_path, []))


# ---------------------------------------------------------------- tokenisation


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Authorisation", ["authorization"]),
        ("Containers and IMAGES", ["container", "image"]),
        ("queries", ["query"]),
        ("the of and is", []),
        ("class status", ["class", "status"]),  # 'ss' and 'us' endings are not stripped
    ],
)
def test_tokenize_normalises_case_spelling_and_plurals(text, expected):
    assert tokenize(text) == expected


# ---------------------------------------------------------------- ranking


@pytest.mark.parametrize(
    ("question", "expected_source"),
    [
        ("How do I create a Python virtual environment?", "py-venv"),
        ("What does a Dockerfile contain?", "docker-basics"),
        ("Explain precision and recall", "ml-metrics"),
        ("What is retrieval-augmented generation?", "llm-rag"),
        (
            "What does the CARE acronym stand for in Indigenous data governance?",
            "ethics-indigenous-data",
        ),
        (
            "Which status code means the caller is authenticated but not permitted?",
            "sec-authn-authz",
        ),
    ],
)
def test_relevant_source_is_ranked_first(retriever, question, expected_source):
    results = retriever.search(question, top_k=3)

    assert results, "expected at least one passage"
    assert results[0].source_id == expected_source


def test_results_keep_source_metadata_and_full_text(retriever, documents):
    by_id = {d.source_id: d for d in documents}

    for passage in retriever.search("How do merge conflicts happen?", top_k=3):
        assert passage.document is by_id[passage.source_id]
        assert passage.title == by_id[passage.source_id].title
        assert passage.text == by_id[passage.source_id].text


@pytest.mark.parametrize("top_k", [1, 2, 5])
def test_top_k_bounds_result_count(retriever, top_k):
    assert len(retriever.search("testing with pytest fixtures and mocks", top_k=top_k)) == top_k


def test_scores_are_sorted_and_within_cosine_range(retriever):
    scores = [p.score for p in retriever.search("API security risks and secrets", top_k=5)]

    assert scores == sorted(scores, reverse=True)
    assert all(0.0 < s <= 1.0 for s in scores)


def test_min_score_filters_weak_matches(retriever):
    weak = retriever.search("model", top_k=5, min_score=0.0)
    strict = retriever.search("model", top_k=5, min_score=0.5)

    assert weak, "a common word should match something at threshold 0"
    assert strict == []


def test_retrieval_is_deterministic(retriever):
    first = retriever.search("How should API keys be stored?", top_k=3)
    second = retriever.search("How should API keys be stored?", top_k=3)

    assert first == second


def test_build_retriever_uses_tfidf_by_default(documents):
    retriever = build_retriever(Settings(), documents)

    assert isinstance(retriever, TfidfRetriever)
    assert retriever.name == "tfidf"
