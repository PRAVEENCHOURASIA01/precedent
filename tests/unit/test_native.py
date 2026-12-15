"""Behaviour of the Rust kernels through their Python bindings."""

from __future__ import annotations

import itertools
import math

import pytest

from precedent import _core


class TestTokenize:
    def test_splits_lowercases_and_drops_stopwords(self) -> None:
        assert _core.tokenize("The Connection to db-primary:5432 was REFUSED") == [
            "connection",
            "db",
            "primary",
            "5432",
            "refused",
        ]

    def test_unicode_letters_are_kept(self) -> None:
        assert _core.tokenize("Überlast im Zürich-Cluster") == [
            "überlast",
            "im",
            "zürich",
            "cluster",
        ]

    def test_estimate_tokens_rounds_up(self) -> None:
        assert _core.estimate_tokens("") == 0
        assert _core.estimate_tokens("abcde") == 2


class TestChunker:
    DOC = "\n".join(
        [
            "# Runbook",
            "",
            "Intro paragraph.",
            "",
            "## Diagnosis",
            "",
            "Check the dashboard.",
            "",
            "```bash",
            "kubectl get pods",
            "",
            "kubectl describe pod x",
            "```",
            "",
            "### Deep dive",
            "",
            "Look at the logs.",
        ]
    )

    def test_heading_paths_and_line_numbers(self) -> None:
        chunks = _core.chunk_markdown(self.DOC, max_tokens=20, overlap_tokens=0)
        paths = [tuple(c.heading_path) for c in chunks]
        assert ("Runbook",) in paths
        assert ("Runbook", "Diagnosis") in paths
        assert ("Runbook", "Diagnosis", "Deep dive") in paths
        first = chunks[0]
        assert first.start_line == 1
        assert all(c.start_line <= c.end_line for c in chunks)

    def test_code_fences_are_never_split(self) -> None:
        chunks = _core.chunk_markdown(self.DOC, max_tokens=12, overlap_tokens=0)
        fenced = [c for c in chunks if "kubectl get pods" in c.text]
        assert len(fenced) == 1
        assert "kubectl describe pod x" in fenced[0].text

    def test_chunks_respect_the_token_budget(self) -> None:
        text = "\n\n".join(f"Paragraph {i} " + "word " * 30 for i in range(40))
        chunks = _core.chunk_markdown(text, max_tokens=100, overlap_tokens=20)
        assert len(chunks) > 1
        assert all(c.token_estimate <= 100 for c in chunks)

    def test_overlap_repeats_trailing_context(self) -> None:
        paragraphs = [f"Paragraph number {i} has some text." for i in range(30)]
        chunks = _core.chunk_markdown("\n\n".join(paragraphs), max_tokens=60, overlap_tokens=15)
        for previous, current in itertools.pairwise(chunks):
            last_paragraph = previous.text.split("\n\n")[-1]
            assert current.text.startswith(last_paragraph)

    def test_very_long_lines_are_split(self) -> None:
        chunks = _core.chunk_markdown("x" * 5_000, max_tokens=100, overlap_tokens=0)
        assert len(chunks) == 13
        assert "".join(c.text for c in chunks) == "x" * 5_000

    def test_empty_input(self) -> None:
        assert _core.chunk_markdown("", 100, 10) == []

    def test_chunk_repr(self) -> None:
        chunk = _core.chunk_markdown("# T\n\nbody", 50, 0)[0]
        assert "Chunk" in repr(chunk)


class TestSignatures:
    def test_variable_parts_are_masked(self) -> None:
        template = _core.signature_template(
            "2024-03-12T14:02:11Z ERROR pool: connection refused to 10.0.3.17:6432 after 3012ms"
        )
        assert template == "error pool: connection refused to <ip> after <num>"

    @pytest.mark.parametrize(
        ("line", "fragment"),
        [
            ("request 7f3c9a10-11aa-4b2c-9d3e-5566778899aa failed", "<uuid>"),
            ("GET https://api.example.com/v1/x failed", "<url>"),
            ("open /var/lib/app/data.db failed", "<path>"),
            ("segfault at 0x7ffd1234", "<hex>"),
            ('error: key "user:42" not found', '"<str>"'),
        ],
    )
    def test_masks(self, line: str, fragment: str) -> None:
        assert fragment in _core.signature_template(line)

    def test_same_failure_from_different_hosts_shares_a_fingerprint(self) -> None:
        a = _core.extract_signatures("ERROR connection refused to 10.0.0.1:5432 after 30ms")
        b = _core.extract_signatures("ERROR connection refused to 10.9.8.7:6432 after 917ms")
        assert a[0].fingerprint == b[0].fingerprint
        assert len(a[0].fingerprint) == 16

    def test_duplicates_are_counted_and_non_errors_ignored(self) -> None:
        text = "\n".join(
            [
                "INFO all good",
                "ERROR timeout calling payments after 100ms",
                "ERROR timeout calling payments after 250ms",
                "WARN slow",
            ]
        )
        signatures = _core.extract_signatures(text)
        assert len(signatures) == 1
        assert signatures[0].count == 2
        assert signatures[0].first_line == 2

    def test_generic_and_short_lines_are_skipped(self) -> None:
        assert _core.extract_signatures("Traceback (most recent call last):\nerror") == []

    def test_max_signatures(self) -> None:
        text = "\n".join(f"ERROR failure in component{chr(97 + i)}" for i in range(10))
        assert len(_core.extract_signatures(text, max_signatures=3)) == 3


class TestEmbeddingsAndBm25:
    def test_hash_embed_is_normalised_and_deterministic(self) -> None:
        first, second = _core.hash_embed(["pool exhausted", "pool exhausted"], 64)
        assert first == second
        assert len(first) == 64
        assert math.isclose(math.sqrt(sum(v * v for v in first)), 1.0, rel_tol=1e-9)

    def test_hash_embed_similarity(self) -> None:
        q, near, far = _core.hash_embed(
            [
                "database connection pool exhausted",
                "the connection pool of the database was exhausted",
                "rotate the TLS certificate",
            ],
            1536,
        )
        cos = lambda a, b: sum(x * y for x, y in zip(a, b, strict=True))  # noqa: E731
        assert cos(q, near) > cos(q, far)

    def test_hash_embed_rejects_zero_dimensions(self) -> None:
        with pytest.raises(ValueError, match="dim"):
            _core.hash_embed(["x"], 0)

    def test_bm25_prefers_matching_documents(self) -> None:
        scores = _core.bm25_scores(
            "pgbouncer pool", ["rotate certificates", "pgbouncer pool saturated", "pool party"]
        )
        assert scores[1] > scores[2] > scores[0] == 0.0

    def test_bm25_edge_cases(self) -> None:
        assert _core.bm25_scores("anything", []) == []
        assert _core.bm25_scores("the of", ["text"]) == [0.0]
