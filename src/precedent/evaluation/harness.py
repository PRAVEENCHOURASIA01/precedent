"""Evaluation harness: measures retrieval and answer quality against a golden dataset.

The harness indexes a corpus into a throw-away workspace, runs every golden case through the
real services (search, answer, similar incidents), computes metrics and removes the workspace.
CI runs it with the offline provider and fails the build if a metric drops below its gate.

Metrics
-------
* ``recall@k``: share of expected source documents found in the top ``k`` results.
* ``hit@k``: share of cases with at least one expected document in the top ``k``.
* ``mrr``: mean reciprocal rank of the first expected document.
* ``grounded_rate``: share of answers carrying at least one valid citation.
* ``citation_precision``: share of citations that point at an expected document.
* ``faithfulness``: share of answer sentences whose content words mostly appear in the sources
  they cite (a lexical proxy; see ``docs/evaluation.md`` for its limits).
* ``keyword_recall``: share of expected key facts (keywords) present in the answer.
"""

from __future__ import annotations

import json
import re
import statistics
import time
import tomllib
import uuid
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from precedent import _core
from precedent.domain.models import SearchFilters
from precedent.loaders import load_directory

if TYPE_CHECKING:
    from pathlib import Path

    from precedent.container import Container
    from precedent.domain.models import Answer

_CITATION = re.compile(r"\[(\d+)\]")
FAITHFUL_OVERLAP = 0.6


@dataclass(frozen=True, slots=True)
class GoldenCase:
    id: str
    question: str
    expected_sources: tuple[str, ...]
    expected_keywords: tuple[str, ...] = ()
    error_text: str | None = None
    mode: str = "ask"  # "ask" or "similar"


def load_golden(path: Path) -> list[GoldenCase]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        raw = json.loads(line)
        try:
            cases.append(
                GoldenCase(
                    id=str(raw["id"]),
                    question=str(raw.get("question", "")),
                    expected_sources=tuple(raw["expected_sources"]),
                    expected_keywords=tuple(raw.get("expected_keywords", ())),
                    error_text=raw.get("error_text"),
                    mode=str(raw.get("mode", "ask")),
                )
            )
        except KeyError as exc:
            raise ValueError(f"{path}:{number}: missing field {exc}") from exc
    return cases


@dataclass(slots=True)
class CaseResult:
    id: str
    mode: str
    retrieved: list[str]
    recall: float
    hit: bool
    reciprocal_rank: float
    grounded: bool | None = None
    citation_precision: float | None = None
    faithfulness: float | None = None
    keyword_recall: float | None = None
    search_ms: float = 0.0
    answer_ms: float | None = None
    answer: str | None = None


@dataclass(slots=True)
class EvalReport:
    provider: str
    k: int
    cases: int
    documents: int
    chunks: int
    metrics: dict[str, float]
    latency_ms: dict[str, float]
    results: list[CaseResult] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def to_markdown(self) -> str:
        rows = "\n".join(f"| {name} | {value:.3f} |" for name, value in self.metrics.items())
        latency = "\n".join(f"| {name} | {value:.1f} |" for name, value in self.latency_ms.items())
        return (
            f"### Evaluation ({self.provider}, k={self.k})\n\n"
            f"{self.cases} cases over {self.documents} documents ({self.chunks} chunks).\n\n"
            f"| Metric | Value |\n|---|---|\n{rows}\n\n"
            f"| Latency | ms |\n|---|---|\n{latency}\n"
        )


def _sentences_with_citations(text: str) -> list[tuple[str, list[int]]]:
    out = []
    for raw in re.split(r"(?<=[.!?])\s+|\n+", text):
        cited = [int(n) for n in _CITATION.findall(raw)]
        sentence = _CITATION.sub("", raw).strip(" -*")
        if cited and len(_core.tokenize(sentence)) >= 3:
            out.append((sentence, cited))
    return out


def faithfulness(answer: Answer, source_texts: dict[int, str]) -> float | None:
    """Share of cited sentences whose content words mostly occur in the cited sources."""
    sentences = _sentences_with_citations(answer.text)
    if not sentences:
        return None
    supported = 0
    for sentence, cited in sentences:
        terms = set(_core.tokenize(sentence))
        evidence = set(_core.tokenize(" ".join(source_texts.get(i, "") for i in cited)))
        if terms and len(terms & evidence) / len(terms) >= FAITHFUL_OVERLAP:
            supported += 1
    return supported / len(sentences)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(pct / 100 * (len(ordered) - 1))))
    return ordered[index]


async def run_evaluation(
    container: Container,
    corpus: Path,
    cases: list[GoldenCase],
    *,
    k: int = 5,
    keep_workspace: bool = False,
) -> EvalReport:
    workspace = await container.workspaces.ensure(f"eval-{uuid.uuid4().hex[:10]}")
    try:
        loaded = load_directory(corpus)
        chunk_total = 0
        for item in loaded:
            result = await container.ingestion.ingest_now(workspace.id, item.document)
            chunk_total += result.document.chunk_count

        results = [await _run_case(container, workspace.id, case, k) for case in cases]
    finally:
        if not keep_workspace:
            await container.workspaces.delete(workspace.id)

    def mean(values: list[float]) -> float:
        return statistics.fmean(values) if values else 0.0

    answered = [r for r in results if r.grounded is not None]
    metrics = {
        f"recall@{k}": mean([r.recall for r in results]),
        f"hit@{k}": mean([float(r.hit) for r in results]),
        "mrr": mean([r.reciprocal_rank for r in results]),
        "grounded_rate": mean([float(bool(r.grounded)) for r in answered]),
        "citation_precision": mean(
            [r.citation_precision for r in answered if r.citation_precision is not None]
        ),
        "faithfulness": mean([r.faithfulness for r in answered if r.faithfulness is not None]),
        "keyword_recall": mean(
            [r.keyword_recall for r in answered if r.keyword_recall is not None]
        ),
    }
    search_ms = [r.search_ms for r in results]
    answer_ms = [r.answer_ms for r in results if r.answer_ms is not None]
    latency = {
        "search_p50": _percentile(search_ms, 50),
        "search_p95": _percentile(search_ms, 95),
        "answer_p50": _percentile(answer_ms, 50),
        "answer_p95": _percentile(answer_ms, 95),
    }
    return EvalReport(
        provider=f"{container.embedder.model} + {container.generator.model}",
        k=k,
        cases=len(results),
        documents=len(loaded),
        chunks=chunk_total,
        metrics={name: round(value, 4) for name, value in metrics.items()},
        latency_ms={name: round(value, 2) for name, value in latency.items()},
        results=results,
    )


async def _run_case(
    container: Container, workspace_id: uuid.UUID, case: GoldenCase, k: int
) -> CaseResult:
    expected = set(case.expected_sources)
    started = time.perf_counter()
    if case.mode == "similar":
        similar = await container.incidents.similar(
            workspace_id, case.error_text or case.question, limit=k
        )
        retrieved = [i.source_uri for i in similar.incidents]
    else:
        search = await container.retrieval.search(
            workspace_id,
            case.question,
            limit=k * 3,
            error_text=case.error_text,
            filters=SearchFilters(),
        )
        retrieved = list(dict.fromkeys(h.chunk.source_uri for h in search.hits))
    search_ms = (time.perf_counter() - started) * 1000
    top = retrieved[:k]
    first = next((rank for rank, uri in enumerate(top, start=1) if uri in expected), None)
    result = CaseResult(
        id=case.id,
        mode=case.mode,
        retrieved=top,
        recall=len(expected & set(top)) / len(expected) if expected else 1.0,
        hit=first is not None,
        reciprocal_rank=1 / first if first else 0.0,
        search_ms=round(search_ms, 2),
    )
    if case.mode != "ask":
        return result

    started = time.perf_counter()
    answer = await container.answers.ask(workspace_id, case.question, limit=k, use_cache=False)
    result.answer_ms = round((time.perf_counter() - started) * 1000, 2)
    result.answer = answer.text
    result.grounded = answer.grounded
    if answer.citations:
        result.citation_precision = sum(c.source_uri in expected for c in answer.citations) / len(
            answer.citations
        )
        records = await _fetch_cited(container, workspace_id, answer)
        result.faithfulness = faithfulness(answer, records)
    if case.expected_keywords:
        lowered = answer.text.lower()
        result.keyword_recall = sum(kw.lower() in lowered for kw in case.expected_keywords) / len(
            case.expected_keywords
        )
    return result


async def _fetch_cited(
    container: Container, workspace_id: uuid.UUID, answer: Answer
) -> dict[int, str]:
    records = await container.index.fetch(workspace_id, [c.chunk_id for c in answer.citations])
    by_id = {r.chunk_id: r.text for r in records}
    return {c.index: by_id.get(c.chunk_id, "") for c in answer.citations}


def load_gates(path: Path) -> dict[str, float]:
    """Reads ``[gates]`` from a TOML file: metric name -> minimum value."""
    with path.open("rb") as handle:
        table = tomllib.load(handle).get("gates", {})
    return {str(name): float(value) for name, value in table.items()}


def check_gates(report: EvalReport, gates: dict[str, float]) -> list[str]:
    """Returns a failure message for every metric below its gate."""
    failures = []
    for name, minimum in gates.items():
        value = report.metrics.get(name)
        if value is None:
            failures.append(f"unknown metric {name!r}")
        elif value < minimum:
            failures.append(f"{name} = {value:.3f} is below the gate of {minimum:.3f}")
    return failures
