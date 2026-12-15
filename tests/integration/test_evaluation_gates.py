"""The CI quality gates hold for the example corpus on real Postgres."""

from __future__ import annotations

from pathlib import Path

from precedent.evaluation.harness import check_gates, load_gates, load_golden, run_evaluation


async def test_example_corpus_meets_the_quality_gates(pg) -> None:
    report = await run_evaluation(
        pg, Path("examples/corpus"), load_golden(Path("eval/golden.jsonl")), k=5
    )
    assert check_gates(report, load_gates(Path("eval/gates.toml"))) == []
    assert report.latency_ms["search_p95"] < 1_000
    assert await pg.workspaces.get_by_slug("eval") is None
