from __future__ import annotations

import json
from pathlib import Path

import pytest

from precedent.domain.models import Answer, Citation, DocumentKind, TokenUsage
from precedent.evaluation.harness import (
    EvalReport,
    check_gates,
    faithfulness,
    load_gates,
    load_golden,
    run_evaluation,
)
from tests.fakes import fake_container


def answer(text: str, *indices: int) -> Answer:
    import uuid  # noqa: PLC0415

    citations = tuple(
        Citation(
            index=i,
            chunk_id=uuid.uuid4(),
            document_id=uuid.uuid4(),
            title="t",
            source_uri=f"s{i}",
            kind=DocumentKind.DOC,
            heading_path=(),
            start_line=1,
            end_line=1,
        )
        for i in indices
    )
    return Answer("q", text, citations, bool(citations), (), "m", TokenUsage())


def test_faithfulness() -> None:
    sources = {1: "Raise default_pool_size in pgbouncer from 40 to 60.", 2: "Unrelated text."}
    supported = answer("- Raise default_pool_size in pgbouncer to 60 [1].", 1)
    assert faithfulness(supported, sources) == 1.0
    unsupported = answer("- Reboot the entire datacenter immediately please [2].", 2)
    assert faithfulness(unsupported, sources) == 0.0
    assert faithfulness(answer("No citations here."), sources) is None


def test_load_golden(tmp_path: Path) -> None:
    path = tmp_path / "golden.jsonl"
    path.write_text(
        "// comment\n\n"
        + json.dumps({"id": "a", "question": "q?", "expected_sources": ["s"]})
        + "\n"
        + json.dumps({"id": "b", "mode": "similar", "error_text": "E", "expected_sources": ["x"]})
    )
    cases = load_golden(path)
    assert [c.id for c in cases] == ["a", "b"]
    assert cases[1].mode == "similar"
    path.write_text(json.dumps({"id": "c"}))
    with pytest.raises(ValueError, match=r"golden\.jsonl:1: missing field"):
        load_golden(path)


def test_load_gates(tmp_path: Path) -> None:
    path = tmp_path / "gates.toml"
    path.write_text('[gates]\n"recall@5" = 0.9\nmrr = 1\n')
    assert load_gates(path) == {"recall@5": 0.9, "mrr": 1.0}
    assert load_gates(Path("eval/gates.toml"))["recall@5"] > 0


def test_gates() -> None:
    report = EvalReport("p", 5, 1, 1, 1, {"recall@5": 0.9, "mrr": 0.5}, {})
    assert check_gates(report, {"recall@5": 0.8}) == []
    failures = check_gates(report, {"mrr": 0.7, "nope": 1.0})
    assert len(failures) == 2
    assert "below the gate" in failures[0]


async def test_run_on_the_example_corpus() -> None:
    container, store = fake_container()
    cases = load_golden(Path("eval/golden.jsonl"))
    report = await run_evaluation(container, Path("examples/corpus"), cases, k=5)
    assert report.cases == len(cases)
    assert report.documents == 16
    assert report.metrics["recall@5"] >= 0.8
    assert report.metrics["grounded_rate"] >= 0.9
    assert store.workspaces == {}  # the temporary workspace is removed
    markdown = report.to_markdown()
    assert "| recall@5 |" in markdown
    assert json.loads(report.to_json())["k"] == 5
