"""Benchmarks the Rust kernels against the pure-Python reference implementations.

Usage::

    uv run python -m benchmarks.run            # Markdown table on stdout
    uv run python -m benchmarks.run --json out.json

The workload is the example corpus repeated until it reaches ``--target-kb`` kilobytes, which
approximates an ingestion batch. Every measurement is the median of ``--repeat`` runs after one
warm-up run. For the native-only micro-benchmarks, run ``cargo bench -p precedent-core``.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from benchmarks import reference as ref
from precedent import _core

if TYPE_CHECKING:
    from collections.abc import Callable

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "examples" / "corpus"
DIM = 1536


@dataclass(frozen=True)
class Result:
    kernel: str
    workload: str
    python_ms: float
    rust_ms: float

    @property
    def speedup(self) -> float:
        return self.python_ms / self.rust_ms if self.rust_ms else float("inf")


def _median_ms(fn: Callable[[], object], repeat: int) -> float:
    fn()
    timings = []
    for _ in range(repeat):
        started = time.perf_counter()
        fn()
        timings.append((time.perf_counter() - started) * 1000)
    return statistics.median(timings)


def _corpus(target_kb: int) -> list[str]:
    base = [p.read_text(encoding="utf-8") for p in sorted(CORPUS.rglob("*")) if p.is_file()]
    docs: list[str] = []
    while sum(len(d) for d in docs) < target_kb * 1024:
        docs.extend(base)
    return docs


def run(target_kb: int, repeat: int) -> list[Result]:
    docs = _corpus(target_kb)
    size = f"{len(docs)} docs, {sum(len(d) for d in docs) // 1024} KB"
    logs = "\n".join(
        line for doc in docs for line in doc.splitlines() if _core.extract_signatures(line)
    )
    log_size = f"{len(logs.splitlines())} lines"
    candidates = [chunk.text for doc in docs[:40] for chunk in _core.chunk_markdown(doc)][:200]
    query = "payments gateway database connection pool exhausted pgbouncer waiting clients"

    cases: list[tuple[str, str, Callable[[], object], Callable[[], object]]] = [
        (
            "tokenize",
            size,
            lambda: [ref.tokenize(d) for d in docs],
            lambda: [_core.tokenize(d) for d in docs],
        ),
        (
            "chunk_markdown",
            size,
            lambda: [ref.chunk_markdown(d) for d in docs],
            lambda: [_core.chunk_markdown(d) for d in docs],
        ),
        (
            "extract_signatures",
            log_size,
            lambda: ref.extract_signatures(logs, 10_000),
            lambda: _core.extract_signatures(logs, 10_000),
        ),
        (
            "hash_embed (1536-d)",
            size,
            lambda: [ref.hash_embed(d, DIM) for d in docs],
            lambda: _core.hash_embed(docs, DIM),
        ),
        (
            "bm25_scores (rerank)",
            f"{len(candidates)} candidates",
            lambda: ref.bm25_scores(query, candidates),
            lambda: _core.bm25_scores(query, candidates),
        ),
    ]
    return [
        Result(name, workload, _median_ms(py, repeat), _median_ms(rs, repeat))
        for name, workload, py, rs in cases
    ]


def to_markdown(results: list[Result]) -> str:
    lines = [
        "| Kernel | Workload | Python (ms) | Rust (ms) | Speed-up |",
        "|---|---|---:|---:|---:|",
    ]
    lines += [
        f"| `{r.kernel}` | {r.workload} | {r.python_ms:,.1f} | {r.rust_ms:,.2f} | "
        f"**{r.speedup:,.0f}x** |"
        for r in results
    ]
    lines.append(
        f"\n<sub>{platform.machine()} · {platform.system()} · Python {platform.python_version()}"
        f" · median of runs after warm-up · `python -m benchmarks.run`</sub>"
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target-kb", type=int, default=1024, help="corpus size in KB")
    parser.add_argument("--repeat", type=int, default=5, help="timed runs per kernel")
    parser.add_argument("--json", type=Path, help="also write results as JSON")
    args = parser.parse_args()

    results = run(args.target_kb, args.repeat)
    print(to_markdown(results))
    if args.json:
        args.json.write_text(
            json.dumps([asdict(r) | {"speedup": r.speedup} for r in results], indent=2),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
