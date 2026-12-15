"""The Rust kernels must match the pure-Python reference (``benchmarks/reference.py``) exactly."""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from benchmarks import reference as ref

from precedent import _core

CORPUS = sorted(p for p in Path("examples/corpus").rglob("*") if p.is_file())

WORDS = [
    "pool",
    "connection",
    "refused",
    "timeout",
    "pgbouncer",
    "replica",
    "lag",
    "ERROR",
    "exception",
    "failed",
    "Überlast",
    "naïve",
    "10.0.0.1:5432",
    "/var/log/app.log",
    "0xdeadbeef",
    "7f3c9a10-11aa-4b2c-9d3e-5566778899aa",
    "2024-03-12T14:02:11Z",
    "3012ms",
    "'quoted'",
    '"double"',
    "deploy",
    "rollback",
    "kubectl",
    "the",
    "a",
    "of",
    "_under_",
]


def random_markdown(rng: random.Random) -> str:
    lines: list[str] = []
    for _ in range(rng.randint(0, 60)):
        roll = rng.random()
        if roll < 0.1:
            lines.append("#" * rng.randint(1, 7) + " " + " ".join(rng.choices(WORDS, k=3)))
        elif roll < 0.15:
            fence = rng.choice(["```", "~~~"])
            lines += [fence + "text", *(" ".join(rng.choices(WORDS, k=5)) for _ in range(3)), fence]
        elif roll < 0.25:
            lines.append("")
        elif roll < 0.3:
            lines.append(" ".join(rng.choices(WORDS, k=rng.randint(80, 300))))
        else:
            lines.append(
                " ".join(rng.choices(WORDS, k=rng.randint(1, 15))) + rng.choice(["", "\r"])
            )
    return "\n".join(lines)


TEXTS = [p.read_text(encoding="utf-8") for p in CORPUS] + [
    random_markdown(random.Random(seed)) for seed in range(60)
]


@pytest.mark.parametrize("text", TEXTS)
def test_tokenize(text: str) -> None:
    assert _core.tokenize(text) == ref.tokenize(text)
    assert _core.estimate_tokens(text) == ref.estimate_tokens(text)


@pytest.mark.parametrize("text", TEXTS)
@pytest.mark.parametrize(("max_tokens", "overlap"), [(350, 40), (60, 10), (12, 4), (1, 0)])
def test_chunk_markdown(text: str, max_tokens: int, overlap: int) -> None:
    native = [
        (c.text, list(c.heading_path), c.start_line, c.end_line, c.token_estimate)
        for c in _core.chunk_markdown(text, max_tokens, overlap)
    ]
    reference = [
        (c.text, c.heading_path, c.start_line, c.end_line, c.token_estimate)
        for c in ref.chunk_markdown(text, max_tokens, overlap)
    ]
    assert native == reference


@pytest.mark.parametrize("text", TEXTS)
def test_extract_signatures(text: str) -> None:
    native = [
        (s.template, s.fingerprint, s.count, s.first_line)
        for s in _core.extract_signatures(text, 8)
    ]
    reference = [
        (s.template, s.fingerprint, s.count, s.first_line) for s in ref.extract_signatures(text, 8)
    ]
    assert native == reference


@pytest.mark.parametrize("text", TEXTS[::4])
def test_hash_embed(text: str) -> None:
    native = _core.hash_embed([text], 256)[0]
    assert native == pytest.approx(ref.hash_embed(text, 256), abs=1e-12)


def test_bm25_scores() -> None:
    rng = random.Random(7)
    docs = [random_markdown(rng) for _ in range(30)]
    for query in ["pool connection timeout", "replica lag lag", "überlast", "the of a"]:
        assert _core.bm25_scores(query, docs) == pytest.approx(ref.bm25_scores(query, docs))


def test_fnv_matches() -> None:
    assert ref.fnv1a64(b"a") == 0xAF63DC4C8601EC8C
