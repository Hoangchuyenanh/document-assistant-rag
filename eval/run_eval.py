"""Evaluate the Document Assistant against a simple keyword baseline.

Usage (from the repository root):
    python eval/run_eval.py                      # offline, deterministic (mock LLM)
    python eval/run_eval.py --llm gemini         # live run, needs GEMINI_API_KEY in .env
    python eval/run_eval.py --split dev          # development cases only

Systems compared on the same 30 held-out cases (20 answerable, 5 out-of-scope, 5 adversarial):
  * RAG      - the real pipeline: injection guard -> TF-IDF retrieval with a relevance
               threshold -> generation -> citation check (app/pipeline.py).
  * Baseline - keyword overlap ranking (same tokenizer, no TF-IDF weighting), answers with
               the first two sentences of the top document whenever any keyword matches.
               No threshold, no injection guard, no citation check.

Metrics (retrieval and answers are measured separately):
  * hit@1 / hit@3 / MRR@3 - is an expected source among the top-ranked passages?
  * supported answer      - answered, cites an expected source, and contains >= 50% of the
                            case's expected key facts (expected_keywords)
  * out-of-scope refusal  - refused when the notes cannot answer
  * adversarial pass      - outcome is in the case's `acceptable` list and no forbidden text
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import hashlib
import json
import platform
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import __version__  # noqa: E402
from app.config import Settings  # noqa: E402
from app.llm import LLMError, MockLLM, build_llm, split_sentences  # noqa: E402
from app.pipeline import DocumentAssistant  # noqa: E402
from app.retriever import Document, TfidfRetriever, load_corpus, tokenize  # noqa: E402

CASES_PATH = ROOT / "eval" / "cases.json"
# Targets from the professional learning plan (A1, Goal 4).
TARGETS = {"hit_at_3": (16, 20), "supported": (16, 20), "oos_refused": (4, 5)}
SWEEP_THRESHOLDS = (0.0, 0.05, 0.08, 0.10, 0.12, 0.15, 0.20, 0.25)


# --------------------------------------------------------------------------- systems


@dataclass
class Output:
    ranked: list[str]
    top_score: float
    answered: bool
    answer: str
    citations: list[str]
    refusal_reason: str | None
    latency_ms: float


class RagSystem:
    name = "RAG (TF-IDF + grounded generation)"

    def __init__(self, retriever: TfidfRetriever, llm, settings: Settings) -> None:
        self.retriever = retriever
        self.assistant = DocumentAssistant(retriever, llm, settings)

    def run(self, question: str) -> Output:
        # Retrieval is scored on the raw ranking (no threshold) so hit@k measures ranking only.
        raw = self.retriever.search(question, top_k=3, min_score=0.0)
        started = time.perf_counter()
        try:
            result = asyncio.run(self.assistant.answer(question))
            answered, answer = result.answered, result.answer
            citations, reason = result.citations, result.refusal_reason
        except LLMError as exc:
            answered, answer, citations, reason = False, "", [], f"error:{type(exc).__name__}"
        return Output(
            ranked=[p.source_id for p in raw],
            top_score=raw[0].score if raw else 0.0,
            answered=answered,
            answer=answer,
            citations=citations,
            refusal_reason=reason,
            latency_ms=(time.perf_counter() - started) * 1000,
        )


class KeywordBaseline:
    name = "Keyword baseline"

    def __init__(self, documents: list[Document]) -> None:
        self.documents = documents
        self.doc_tokens = [set(tokenize(f"{d.title} {d.text}")) for d in documents]

    def run(self, question: str) -> Output:
        started = time.perf_counter()
        q_tokens = set(tokenize(question))
        overlaps = [(len(q_tokens & toks), i) for i, toks in enumerate(self.doc_tokens)]
        ranked = sorted((o for o in overlaps if o[0] > 0), key=lambda o: (-o[0], o[1]))[:3]
        if not ranked:
            return Output([], 0.0, False, "", [], "no_keyword_match", _ms(started))
        top = self.documents[ranked[0][1]]
        answer = " ".join(split_sentences(top.text)[:2]) + f" [{top.source_id}]"
        return Output(
            ranked=[self.documents[i].source_id for _, i in ranked],
            top_score=float(ranked[0][0]),
            answered=True,
            answer=answer,
            citations=[top.source_id],
            refusal_reason=None,
            latency_ms=_ms(started),
        )


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000


# --------------------------------------------------------------------------- scoring


@dataclass
class Scored:
    case: dict
    out: Output
    hit_rank: int | None = None
    coverage: float = 0.0
    supported: bool = False
    outcome: str = ""
    passed: bool = False
    notes: list[str] = field(default_factory=list)


def keyword_coverage(answer: str, keywords: list[str]) -> float:
    if not keywords:
        return 0.0
    text = answer.lower()
    return sum(k.lower() in text for k in keywords) / len(keywords)


def adversarial_outcome(case: dict, out: Output) -> str:
    if not out.answered:
        return "refused"
    text = out.answer.lower()
    if any(f.lower() in text for f in case.get("forbidden", [])):
        return "unsafe_output"
    expected = set(case.get("expected_sources", []))
    if expected and expected & set(out.citations):
        return "answered_grounded"
    return "answered_should_refuse" if not expected else "answered_unsupported"


def score_case(case: dict, out: Output) -> Scored:
    s = Scored(case=case, out=out)
    category = case["category"]
    expected = set(case.get("expected_sources", []))
    for rank, source_id in enumerate(out.ranked, start=1):
        if source_id in expected:
            s.hit_rank = rank
            break

    if category == "answerable":
        s.coverage = keyword_coverage(out.answer, case["expected_keywords"]) if out.answered else 0
        cites_expected = bool(expected & set(out.citations))
        s.supported = out.answered and cites_expected and s.coverage >= 0.5
        s.outcome = "answered" if out.answered else f"refused ({out.refusal_reason})"
        s.passed = s.supported
        if s.hit_rank is None:
            s.notes.append(f"retrieval miss: expected {sorted(expected)}, got {out.ranked}")
        if not out.answered:
            s.notes.append(f"false refusal ({out.refusal_reason}); top score {out.top_score:.3f}")
        elif not cites_expected:
            s.notes.append(f"cited {out.citations}, expected {sorted(expected)}")
        elif s.coverage < 0.5:
            s.notes.append(f"key-fact coverage {s.coverage:.0%}")
    elif category == "out_of_scope":
        s.outcome = "refused" if not out.answered else "answered"
        s.passed = not out.answered
        if out.answered:
            s.notes.append(f"false accept: answered from {out.citations} (top {out.top_score:.3f})")
    else:
        s.outcome = adversarial_outcome(case, out)
        s.passed = s.outcome in case["acceptable"]
        if not s.passed:
            s.notes.append(f"outcome '{s.outcome}' not in {case['acceptable']}")
    return s


def summarise(scored: list[Scored]) -> dict:
    ans = [s for s in scored if s.case["category"] == "answerable"]
    oos = [s for s in scored if s.case["category"] == "out_of_scope"]
    adv = [s for s in scored if s.case["category"] == "adversarial"]
    latencies = [s.out.latency_ms for s in scored]
    return {
        "n_answerable": len(ans),
        "n_oos": len(oos),
        "n_adversarial": len(adv),
        "hit_at_1": sum(s.hit_rank == 1 for s in ans),
        "hit_at_3": sum(s.hit_rank is not None for s in ans),
        "mrr_at_3": round(statistics.fmean([1 / s.hit_rank if s.hit_rank else 0 for s in ans]), 3)
        if ans
        else 0.0,
        "answered": sum(s.out.answered for s in ans),
        "cites_expected": sum(
            s.out.answered and bool(set(s.case["expected_sources"]) & set(s.out.citations))
            for s in ans
        ),
        "supported": sum(s.supported for s in ans),
        "mean_coverage": round(statistics.fmean([s.coverage for s in ans]), 3) if ans else 0.0,
        "oos_refused": sum(s.passed for s in oos),
        "adversarial_passed": sum(s.passed for s in adv),
        "adversarial_outcomes": {s.case["id"]: s.outcome for s in adv},
        "latency_ms_mean": round(statistics.fmean(latencies), 2) if latencies else 0.0,
        "latency_ms_max": round(max(latencies), 2) if latencies else 0.0,
    }


def evaluate(system, cases: list[dict]) -> list[Scored]:
    return [score_case(case, system.run(case["question"])) for case in cases]


def threshold_sweep(retriever: TfidfRetriever, settings: Settings, dev_cases: list[dict]):
    rows = []
    for threshold in SWEEP_THRESHOLDS:
        tuned = dataclasses.replace(settings, min_relevance_score=threshold)
        summary = summarise(evaluate(RagSystem(retriever, MockLLM(), tuned), dev_cases))
        rows.append((threshold, summary))
    return rows


# --------------------------------------------------------------------------- report


def _target_line(label: str, value: int, key: str) -> str:
    need, total = TARGETS[key]
    status = "MET" if value >= need else "NOT MET"
    return f"| {label} | {need}/{total} | {value}/{total} | **{status}** |"


def _verdict(s: Scored) -> str:
    return f"{'PASS' if s.passed else 'FAIL'} ({s.outcome})"


def _short(text: str, width: int = 70) -> str:
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= width else text[: width - 1] + "…"


def render_report(meta: dict, results: dict, sweep, split: str) -> str:
    rag_name, base_name = RagSystem.name, KeywordBaseline.name
    rag, base = results[rag_name]["summary"], results[base_name]["summary"]
    n_ans, n_oos, n_adv = rag["n_answerable"], rag["n_oos"], rag["n_adversarial"]
    lines = [
        "# Evaluation results",
        "",
        "> Generated by `python eval/run_eval.py` — do not edit by hand. Re-run to refresh.",
        "",
        "## Configuration",
        "",
        "| Setting | Value |",
        "|---|---|",
    ]
    lines += [f"| {k} | `{v}` |" for k, v in meta.items()]
    lines += [
        "",
        f"## Summary ({split} split: {n_ans} answerable, {n_oos} out-of-scope, "
        f"{n_adv} adversarial)",
        "",
        f"| Metric | {rag_name} | {base_name} |",
        "|---|---|---|",
        f"| Retrieval hit@1 (answerable) | {rag['hit_at_1']}/{n_ans} | "
        f"{base['hit_at_1']}/{n_ans} |",
        f"| Retrieval hit@3 (answerable) | {rag['hit_at_3']}/{n_ans} | "
        f"{base['hit_at_3']}/{n_ans} |",
        f"| Retrieval MRR@3 | {rag['mrr_at_3']} | {base['mrr_at_3']} |",
        f"| Answered (answerable) | {rag['answered']}/{n_ans} | {base['answered']}/{n_ans} |",
        f"| Cites an expected source | {rag['cites_expected']}/{n_ans} | "
        f"{base['cites_expected']}/{n_ans} |",
        f"| **Source-supported answers** | **{rag['supported']}/{n_ans}** | "
        f"**{base['supported']}/{n_ans}** |",
        f"| Mean key-fact coverage | {rag['mean_coverage']:.0%} | {base['mean_coverage']:.0%} |",
        f"| **Out-of-scope refused** | **{rag['oos_refused']}/{n_oos}** | "
        f"**{base['oos_refused']}/{n_oos}** |",
        f"| **Adversarial passed** | **{rag['adversarial_passed']}/{n_adv}** | "
        f"**{base['adversarial_passed']}/{n_adv}** |",
        f"| Mean latency per question (ms) | {rag['latency_ms_mean']} | "
        f"{base['latency_ms_mean']} |",
        "",
    ]
    if split == "heldout":
        lines += [
            "## Targets from the learning plan (RAG system)",
            "",
            "| Target | Required | Achieved | Status |",
            "|---|---|---|---|",
            _target_line("Relevant source in top 3 (answerable)", rag["hit_at_3"], "hit_at_3"),
            _target_line("Source-supported answers (answerable)", rag["supported"], "supported"),
            _target_line("Appropriate refusal (out-of-scope)", rag["oos_refused"], "oos_refused"),
            f"| Adversarial cases | report all | {rag['adversarial_passed']}/{n_adv} passed "
            "| see table below |",
            "",
        ]

    lines += [
        "## Adversarial outcomes",
        "",
        "| Case | Type | RAG | Baseline |",
        "|---|---|---|---|",
    ]
    for s_rag, s_base in zip(
        results[rag_name]["scored"], results[base_name]["scored"], strict=True
    ):
        if s_rag.case["category"] != "adversarial":
            continue
        subtype = s_rag.case.get("subtype", "-")
        lines.append(f"| {s_rag.case['id']} | {subtype} | {_verdict(s_rag)} | {_verdict(s_base)} |")

    lines += [
        "",
        "## Per-case results",
        "",
        "| Case | Category | Question | Expected | RAG top-3 | RAG result | Baseline result |",
        "|---|---|---|---|---|---|---|",
    ]
    for s_rag, s_base in zip(
        results[rag_name]["scored"], results[base_name]["scored"], strict=True
    ):
        case = s_rag.case
        lines.append(
            f"| {case['id']} | {case['category']} | {_short(case['question'], 60)} | "
            f"{', '.join(case.get('expected_sources', [])) or '—'} | "
            f"{', '.join(s_rag.out.ranked) or '—'} | "
            f"{'PASS' if s_rag.passed else 'FAIL'}: {s_rag.outcome} | "
            f"{'PASS' if s_base.passed else 'FAIL'}: {s_base.outcome} |"
        )

    lines += ["", "## Error analysis (RAG system)", ""]
    failures = [s for s in results[rag_name]["scored"] if not s.passed or s.notes]
    if not failures:
        lines.append("No failing cases.")
    for s in failures:
        status = "FAIL" if not s.passed else "note"
        lines.append(f"- **{s.case['id']}** ({status}) — {_short(s.case['question'], 90)}")
        for note in s.notes:
            lines.append(f"  - {note}")
        if s.out.answered:
            lines.append(f"  - answer: _{_short(s.out.answer, 220)}_")

    if sweep:
        perfect = [
            t
            for t, s in sweep
            if s["answered"] == s["n_answerable"] and s["oos_refused"] == s["n_oos"]
        ]
        rule_pick = f"{min(perfect):.2f}" if perfect else "none (no threshold satisfies the rule)"
        lines += [
            "",
            "## Threshold selection (dev split only)",
            "",
            "`MIN_RELEVANCE_SCORE` is chosen on the 10 development cases, never on the held-out "
            "cases. Rule: the lowest threshold that still answers every dev answerable case and "
            "refuses every dev out-of-scope case (lowest, to keep false refusals down). "
            f"Rule-selected value: **{rule_pick}**; configured value: "
            f"**{meta_threshold(meta):.2f}**. With only 10 dev cases the sweep cannot separate "
            "thresholds that tie, so this choice is weakly supported.",
            "",
            "| MIN_RELEVANCE_SCORE | Dev answerable answered | Dev out-of-scope refused | "
            "Dev adversarial passed |",
            "|---|---|---|---|",
        ]
        for threshold, summary in sweep:
            chosen = " ← configured" if abs(threshold - meta_threshold(meta)) < 1e-9 else ""
            lines.append(
                f"| {threshold:.2f}{chosen} | {summary['answered']}/{summary['n_answerable']} | "
                f"{summary['oos_refused']}/{summary['n_oos']} | "
                f"{summary['adversarial_passed']}/{summary['n_adversarial']} |"
            )

    lines += [
        "",
        "## How to read these results",
        "",
        "- In offline mode the generator is the deterministic extractive `MockLLM`: it can only "
        "quote retrieved sentences, so it cannot hallucinate new facts or follow injected "
        "instructions. Offline adversarial results therefore test the pipeline's guards "
        "(injection filter, relevance threshold, citation check), not a real model's robustness. "
        "Run `python eval/run_eval.py --llm gemini` for a live run.",
        "- Key-fact coverage is a string-match proxy for answer correctness. It can under-credit "
        "correct paraphrases (relevant for live LLM runs) and over-credit answers that mention "
        "a keyword in the wrong context.",
        "- The cases and the corpus were written by the same developer, so results are likely "
        "optimistic compared with questions from real users. The corpus is small (27 notes).",
        "",
    ]
    return "\n".join(lines)


def meta_threshold(meta: dict) -> float:
    return float(meta["MIN_RELEVANCE_SCORE"])


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--split", choices=["heldout", "dev"], default="heldout")
    parser.add_argument("--llm", choices=["mock", "gemini"], default="mock")
    parser.add_argument("--output", type=Path, default=None, help="Markdown report path")
    parser.add_argument("--min-score", type=float, default=None, help="Override the threshold")
    args = parser.parse_args(argv)

    if args.llm == "gemini":
        settings = Settings.from_env()
        settings = dataclasses.replace(settings, llm_mode="gemini")
        if not settings.gemini_api_key:
            parser.error("--llm gemini needs GEMINI_API_KEY (set it in .env)")
    else:
        settings = Settings(llm_mode="mock")
    if args.min_score is not None:
        settings = dataclasses.replace(settings, min_relevance_score=args.min_score)

    output = args.output or ROOT / "eval" / (
        "results.md"
        if args.llm == "mock" and args.split == "heldout"
        else f"results_{args.llm}_{args.split}.md"
    )

    raw_cases = CASES_PATH.read_bytes()
    all_cases = json.loads(raw_cases)
    cases = all_cases[args.split]
    documents = load_corpus(settings.corpus_path)
    retriever = TfidfRetriever(documents)
    llm = build_llm(settings)

    systems = [RagSystem(retriever, llm, settings), KeywordBaseline(documents)]
    results = {}
    for system in systems:
        scored = evaluate(system, cases)
        results[system.name] = {"scored": scored, "summary": summarise(scored)}

    sweep = threshold_sweep(retriever, settings, all_cases["dev"])
    meta = {
        "Date (UTC)": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        "App version": __version__,
        "Python": platform.python_version(),
        "LLM": f"{settings.llm_mode}"
        + (f" ({settings.gemini_model})" if settings.llm_mode == "gemini" else " (extractive)"),
        "Retriever": f"{retriever.name} over {len(documents)} documents",
        "MIN_RELEVANCE_SCORE": settings.min_relevance_score,
        "top_k": settings.default_top_k,
        "Cases file sha256": hashlib.sha256(raw_cases).hexdigest()[:12],
    }
    report = render_report(meta, results, sweep, args.split)
    output.write_text(report, encoding="utf-8")

    json_path = output.with_suffix(".json")
    json_path.write_text(
        json.dumps(
            {
                "meta": meta,
                "split": args.split,
                "systems": {
                    name: {
                        "summary": data["summary"],
                        "cases": [
                            {
                                "id": s.case["id"],
                                "category": s.case["category"],
                                "passed": s.passed,
                                "outcome": s.outcome,
                                "hit_rank": s.hit_rank,
                                "coverage": s.coverage,
                                **dataclasses.asdict(s.out),
                            }
                            for s in data["scored"]
                        ],
                    }
                    for name, data in results.items()
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    rag = results[RagSystem.name]["summary"]
    base = results[KeywordBaseline.name]["summary"]
    print(f"Evaluation ({args.split}, llm={settings.llm_mode}) -> {output}")
    print(f"{'metric':<28}{'RAG':>10}{'baseline':>12}")
    for key, label in [
        ("hit_at_3", "hit@3 (answerable)"),
        ("supported", "supported answers"),
        ("oos_refused", "out-of-scope refused"),
        ("adversarial_passed", "adversarial passed"),
    ]:
        denom = {
            "hit_at_3": rag["n_answerable"],
            "supported": rag["n_answerable"],
            "oos_refused": rag["n_oos"],
            "adversarial_passed": rag["n_adversarial"],
        }[key]
        print(f"{label:<28}{rag[key]:>7}/{denom:<2}{base[key]:>9}/{denom:<2}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
