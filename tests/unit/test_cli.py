from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
from typer.testing import CliRunner

import precedent.client as client_module
import precedent.container as container_module
from precedent.api.app import create_app
from precedent.cli import app
from precedent.domain.models import Scope
from tests.fakes import fake_container, test_settings

if TYPE_CHECKING:
    from precedent.container import Container

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Container:
    """Points the CLI at an in-memory API and an in-memory container."""
    container, _ = fake_container()
    api = create_app(test_settings(), container=container)
    api.state.container = container
    original = client_module.PrecedentClient

    class InMemoryClient(original):
        def __init__(self, base_url: str, api_key: str | None, **kwargs: object) -> None:
            super().__init__(base_url, api_key, transport=httpx.ASGITransport(app=api))

    async def build(_settings):
        return container

    monkeypatch.setattr(client_module, "PrecedentClient", InMemoryClient)
    monkeypatch.setattr(container_module, "build_container", build)
    monkeypatch.setenv("PRECEDENT_URL", "http://test")
    monkeypatch.setenv("PRECEDENT_REDIS_URL", "")
    return container


@pytest.fixture
def api_key(server: Container, monkeypatch: pytest.MonkeyPatch) -> str:
    import asyncio  # noqa: PLC0415

    created = asyncio.run(server.api_keys.create("default", "cli", frozenset({Scope.ADMIN})))
    monkeypatch.setenv("PRECEDENT_API_KEY", created.secret)
    return created.secret


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.startswith("precedent ")


def test_invalid_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRECEDENT_CHUNK_OVERLAP_TOKENS", "5000")
    result = runner.invoke(app, ["reindex"])
    assert result.exit_code == 2
    assert "Invalid configuration" in result.stderr


def test_client_commands_require_a_key(server: Container) -> None:
    result = runner.invoke(app, ["ask", "anything"])
    assert result.exit_code == 2
    assert "PRECEDENT_API_KEY" in result.stderr


def test_ingest_ask_search_similar(api_key: str) -> None:
    corpus = ROOT / "examples" / "corpus"
    ingested = runner.invoke(app, ["ingest", str(corpus / "runbooks"), str(corpus / "incidents")])
    assert ingested.exit_code == 0, ingested.output
    assert ingested.stdout.count("succeeded") == 10

    asked = runner.invoke(app, ["ask", "How do I renew the edge-proxy TLS certificate manually?"])
    assert asked.exit_code == 0, asked.output
    assert "[1]" in asked.stdout

    raw = runner.invoke(app, ["ask", "--json", "What is the max pgbouncer pool size?"])
    assert json.loads(raw.stdout)["grounded"] is True

    searched = runner.invoke(app, ["search", "pgbouncer pool", "--limit", "3"])
    assert searched.exit_code == 0
    assert "pool" in searched.stdout.lower()

    similar = runner.invoke(
        app,
        ["similar", "-"],
        input="ERROR commit failed: CommitFailedError: the group has already rebalanced\n",
    )
    assert similar.exit_code == 0, similar.output
    assert "INC-2107" in similar.stdout

    raw_similar = runner.invoke(
        app,
        ["similar", "--json", "-"],
        input="ERROR pool: connection refused to 10.1.1.1:6432 after 5ms",
    )
    assert json.loads(raw_similar.stdout)["incidents"][0]["title"].startswith("INC-2041")


def test_ingest_errors(api_key: str, tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("[1]")
    result = runner.invoke(app, ["ingest", str(tmp_path)])
    assert result.exit_code == 1
    assert "expected a JSON object" in result.stderr
    empty = tmp_path / "empty"
    empty.mkdir()
    assert runner.invoke(app, ["ingest", str(empty)]).exit_code == 1


def test_api_errors_are_reported(api_key: str) -> None:
    result = runner.invoke(app, ["search", ""])
    assert result.exit_code == 1
    assert "422" in result.stderr


def test_keys_create_and_reindex(server: Container) -> None:
    created = runner.invoke(
        app, ["keys", "create", "--name", "laptop", "--workspace", "team", "--scope", "write"]
    )
    assert created.exit_code == 0, created.output
    assert "pk_" in created.stdout
    assert "write" in created.stdout

    assert runner.invoke(app, ["reindex"]).stdout.startswith("Enqueued 0")
    unknown = runner.invoke(app, ["reindex", "--workspace", "missing"])
    assert unknown.exit_code == 1
    assert runner.invoke(app, ["reindex", "--workspace", "team", "--pending"]).exit_code == 0


def test_eval_with_gates_and_reports(server: Container, tmp_path: Path) -> None:
    args = [
        "eval",
        "--golden", str(ROOT / "eval" / "golden.jsonl"),
        "--corpus", str(ROOT / "examples" / "corpus"),
        "--report", str(tmp_path / "out" / "eval.json"),
        "--summary", str(tmp_path / "out" / "eval.md"),
        "--gates", str(ROOT / "eval" / "gates.toml"),
        "--gate", "recall@5=0.5",
    ]  # fmt: skip
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads((tmp_path / "out" / "eval.json").read_text())["cases"] == 24
    assert (tmp_path / "out" / "eval.md").read_text().startswith("### Evaluation")

    failing = runner.invoke(app, [*args[:5], "--gate", "mrr=1.1"])
    assert failing.exit_code == 1
    assert "Gate failed" in failing.stderr
    assert runner.invoke(app, [*args[:5], "--gate", "mrr"]).exit_code == 2
