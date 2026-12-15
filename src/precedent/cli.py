"""The ``precedent`` command-line interface.

Server-side commands (``serve``, ``worker``, ``db``, ``keys``, ``reindex``, ``eval``) talk to the
database directly. Client commands (``ingest``, ``ask``, ``search``, ``similar``) call the REST
API at ``PRECEDENT_URL`` with ``PRECEDENT_API_KEY``, exactly like any other API consumer.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from precedent import __version__
from precedent.config import Settings, get_settings
from precedent.domain.models import Scope

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine

    from precedent.client import PrecedentClient
    from precedent.evaluation.harness import EvalReport

app = typer.Typer(
    name="precedent",
    help="Precedent: incident memory for on-call engineers and AI agents.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
)
db_app = typer.Typer(help="Database schema management.", no_args_is_help=True)
keys_app = typer.Typer(help="API key management.", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(keys_app, name="keys")

console = Console()
err = Console(stderr=True)

JsonOption = Annotated[bool, typer.Option("--json", help="Print the raw JSON response.")]


def _settings() -> Settings:
    try:
        return get_settings()
    except Exception as exc:
        err.print(f"[red]Invalid configuration:[/red] {exc}")
        raise typer.Exit(2) from exc


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def _with_client[T](fn: Callable[[PrecedentClient], Awaitable[T]]) -> T:
    from precedent.client import PrecedentAPIError, PrecedentClient  # noqa: PLC0415

    settings = _settings()
    key = settings.api_key.get_secret_value() if settings.api_key else None
    if not key:
        err.print("[red]PRECEDENT_API_KEY is not set.[/red]")
        raise typer.Exit(2)

    async def main() -> T:
        async with PrecedentClient(settings.url, key) as client:
            return await fn(client)

    try:
        return _run(main())
    except PrecedentAPIError as exc:
        err.print(f"[red]{exc.status} {exc.title}:[/red] {exc.detail}")
        raise typer.Exit(1) from exc


# --------------------------------------------------------------------------- server processes


@app.command()
def version() -> None:
    """Print the version."""
    from precedent import _core  # noqa: PLC0415

    console.print(f"precedent {__version__} (core {_core.__version__})")


@app.command()
def serve(
    host: Annotated[str | None, typer.Option(help="Bind address.")] = None,
    port: Annotated[int | None, typer.Option(help="Port.")] = None,
    workers: Annotated[int, typer.Option(min=1, help="Worker processes.")] = 1,
    reload: Annotated[bool, typer.Option(help="Reload on code changes (development).")] = False,
) -> None:
    """Run the HTTP API."""
    import uvicorn  # noqa: PLC0415

    settings = _settings()
    uvicorn.run(
        "precedent.api.app:create_app",
        factory=True,
        host=host or settings.api_host,
        port=port or settings.api_port,
        workers=workers,
        reload=reload,
        log_config=None,
        access_log=False,
        proxy_headers=True,
        server_header=False,
        timeout_graceful_shutdown=20,
    )


@app.command()
def worker() -> None:
    """Run the background ingestion worker."""
    from precedent.worker import main  # noqa: PLC0415

    _settings()
    main()


# --------------------------------------------------------------------------- database and keys


@db_app.command("upgrade")
def db_upgrade(
    revision: Annotated[str, typer.Argument(help="Target revision.")] = "head",
    bootstrap: Annotated[
        bool, typer.Option(help="Create the bootstrap workspace and API key if configured.")
    ] = True,
) -> None:
    """Apply migrations, then create the bootstrap workspace and admin key."""
    from alembic import command  # noqa: PLC0415

    from precedent.infrastructure.db.schema import alembic_config  # noqa: PLC0415
    from precedent.observability.logging import configure_logging  # noqa: PLC0415

    settings = _settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    command.upgrade(alembic_config(settings.database_url), revision)
    console.print(f"[green]Database upgraded to {revision}.[/green]")
    if bootstrap and settings.bootstrap_api_key:
        created = _run(_bootstrap(settings))
        state = "created" if created else "already present"
        console.print(f"Bootstrap key for workspace '{settings.bootstrap_workspace}': {state}.")


async def _bootstrap(settings: Settings) -> bool:
    from precedent.container import build_container  # noqa: PLC0415

    assert settings.bootstrap_api_key is not None  # noqa: S101 - checked by caller
    container = await build_container(settings)
    try:
        return await container.api_keys.bootstrap(
            settings.bootstrap_workspace, settings.bootstrap_api_key.get_secret_value()
        )
    finally:
        await container.aclose()


@db_app.command("downgrade")
def db_downgrade(revision: Annotated[str, typer.Argument(help="Target revision.")]) -> None:
    """Revert migrations down to a revision."""
    from alembic import command  # noqa: PLC0415

    from precedent.infrastructure.db.schema import alembic_config  # noqa: PLC0415

    command.downgrade(alembic_config(_settings().database_url), revision)
    console.print(f"[yellow]Database downgraded to {revision}.[/yellow]")


@keys_app.command("create")
def keys_create(
    name: Annotated[str, typer.Option(help="A label for the key, e.g. 'mcp-laptop'.")],
    workspace: Annotated[
        str | None, typer.Option(help="Workspace slug (created if missing).")
    ] = None,
    scope: Annotated[list[Scope] | None, typer.Option(help="Repeat for several scopes.")] = None,
) -> None:
    """Create an API key. The key is printed once."""
    from precedent.container import build_container  # noqa: PLC0415

    settings = _settings()
    scopes = frozenset(scope or [Scope.READ])

    async def main() -> None:
        container = await build_container(settings)
        try:
            created = await container.api_keys.create(
                workspace or settings.bootstrap_workspace, name, scopes
            )
        finally:
            await container.aclose()
        console.print(f"Workspace: {created.workspace_slug}")
        console.print(f"Scopes:    {', '.join(sorted(s.value for s in created.scopes))}")
        console.print(f"Key:       [bold]{created.secret}[/bold]")
        console.print("[dim]Store it now; it cannot be shown again.[/dim]")

    _run(main())


@app.command()
def reindex(
    workspace: Annotated[str | None, typer.Option(help="Only this workspace.")] = None,
    pending: Annotated[bool, typer.Option(help="Only documents not yet indexed.")] = False,
) -> None:
    """Re-enqueue documents for indexing (after changing models or losing the queue)."""
    from precedent.container import build_container  # noqa: PLC0415

    settings = _settings()

    async def main() -> int:
        container = await build_container(settings)
        try:
            workspace_id = None
            if workspace:
                found = await container.workspaces.get_by_slug(workspace)
                if found is None:
                    err.print(f"[red]Unknown workspace {workspace!r}.[/red]")
                    raise typer.Exit(1)
                workspace_id = found.id
            jobs = await container.ingestion.reindex(workspace_id, pending_only=pending)
            return len(jobs)
        finally:
            await container.aclose()

    console.print(f"Enqueued {_run(main())} document(s).")


# --------------------------------------------------------------------------- API client commands


@app.command()
def ingest(
    paths: Annotated[list[Path], typer.Argument(exists=True, help="Files or directories.")],
    wait: Annotated[bool, typer.Option(help="Wait for indexing to finish.")] = True,
) -> None:
    """Submit documents from files and directories through the API."""
    from precedent.domain.errors import ValidationError  # noqa: PLC0415
    from precedent.loaders import load_directory  # noqa: PLC0415

    try:
        loaded = [item for path in paths for item in load_directory(path)]
    except ValidationError as exc:
        err.print(f"[red]Cannot load documents:[/red] {exc.message}")
        raise typer.Exit(1) from exc
    if not loaded:
        err.print("[yellow]No supported files found.[/yellow]")
        raise typer.Exit(1)

    async def main(client: PrecedentClient) -> int:
        failures = 0
        table = Table("document", "kind", "status")
        for item in loaded:
            doc = item.document
            payload: dict[str, Any] = {
                "source_uri": doc.source_uri,
                "kind": doc.kind.value,
                "title": doc.title,
                "content": doc.content,
                "services": list(doc.services),
                "tags": list(doc.tags),
                "severity": doc.severity,
                "occurred_at": doc.occurred_at.isoformat() if doc.occurred_at else None,
                "attributes": dict(doc.attributes),
            }
            response = await client.submit_document(
                {k: v for k, v in payload.items() if v is not None}
            )
            status = "unchanged" if response["unchanged"] else "queued"
            if wait and response.get("job") and not response["unchanged"]:
                job = await client.wait_for_job(response["job"]["id"])
                status = job["status"]
                failures += status == "failed"
            table.add_row(doc.source_uri, doc.kind.value, status)
        console.print(table)
        return failures

    failures = _with_client(main)
    if failures:
        raise typer.Exit(1)


@app.command()
def ask(
    question: Annotated[str, typer.Argument(help="Your question.")],
    kind: Annotated[list[str] | None, typer.Option(help="Restrict to document kinds.")] = None,
    service: Annotated[list[str] | None, typer.Option(help="Restrict to services.")] = None,
    raw: JsonOption = False,
) -> None:
    """Ask a question and print a cited answer."""
    result = _with_client(lambda c: c.answer(question=question, kinds=kind, services=service))
    if raw:
        console.print_json(json.dumps(result))
        return
    console.print(Markdown(result["answer"]))
    for citation in result["citations"]:
        section = citation["heading_path"][-1] if citation["heading_path"] else ""
        console.print(
            f"  [{citation['index']}] {citation['title']}"
            f"{f' — {section}' if section else ''} [dim]{citation['source_uri']}[/dim]",
            highlight=False,
        )
    for warning in result["warnings"]:
        err.print(f"[yellow]warning:[/yellow] {warning}")
    if not result["grounded"]:
        err.print("[yellow]The answer is not grounded in any source.[/yellow]")


def _read_error_text(path: Path | None) -> str | None:
    if path is None:
        return None
    return sys.stdin.read() if str(path) == "-" else path.read_text(encoding="utf-8")


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="Search query.")] = "",
    error_file: Annotated[
        Path | None, typer.Option(help="File with error lines ('-' for stdin).")
    ] = None,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 8,
    raw: JsonOption = False,
) -> None:
    """Hybrid search; prints ranked passages."""
    error_text = _read_error_text(error_file)
    result = _with_client(lambda c: c.search(query=query, error_text=error_text, limit=limit))
    if raw:
        console.print_json(json.dumps(result))
        return
    table = Table("score", "document", "section", "channels")
    for hit in result["hits"]:
        chunk = hit["chunk"]
        table.add_row(
            f"{hit['score']:.3f}",
            chunk["title"],
            " > ".join(chunk["heading_path"]),
            ", ".join(f"{k}#{v}" for k, v in hit["ranks"].items()),
        )
    console.print(table)


@app.command()
def similar(
    error_file: Annotated[Path, typer.Argument(help="File with error lines ('-' for stdin).")],
    limit: Annotated[int, typer.Option(min=1, max=20)] = 5,
    raw: JsonOption = False,
) -> None:
    """Find past incidents similar to an error."""
    error_text = _read_error_text(error_file) or ""
    result = _with_client(lambda c: c.similar_incidents(error_text=error_text, limit=limit))
    if raw:
        console.print_json(json.dumps(result))
        return
    table = Table("score", "incident", "severity", "shared signatures")
    for incident in result["incidents"]:
        table.add_row(
            f"{incident['score']:.3f}",
            incident["title"],
            incident["severity"] or "",
            "\n".join(incident["matched_signatures"]) or "-",
        )
    console.print(table)


# --------------------------------------------------------------------------- evaluation


@app.command("eval")
def evaluate(
    golden: Annotated[Path, typer.Option(exists=True, help="Golden dataset (JSONL).")] = Path(
        "eval/golden.jsonl"
    ),
    corpus: Annotated[Path, typer.Option(exists=True, help="Corpus directory.")] = Path(
        "examples/corpus"
    ),
    k: Annotated[int, typer.Option(min=1, max=20, help="Cut-off rank.")] = 5,
    report: Annotated[Path | None, typer.Option(help="Write the JSON report here.")] = None,
    summary: Annotated[Path | None, typer.Option(help="Write a Markdown summary here.")] = None,
    gates_file: Annotated[
        Path | None,
        typer.Option(
            "--gates", exists=True, help="TOML file whose \\[gates] table lists minimums."
        ),
    ] = None,
    gate: Annotated[
        list[str] | None, typer.Option(help="Quality gate, e.g. 'recall@5=0.8'. Repeatable.")
    ] = None,
) -> None:
    """Run the evaluation harness against a golden dataset."""
    from precedent.container import build_container  # noqa: PLC0415
    from precedent.evaluation.harness import (  # noqa: PLC0415
        check_gates,
        load_gates,
        load_golden,
        run_evaluation,
    )
    from precedent.observability.logging import configure_logging  # noqa: PLC0415

    settings = _settings()
    configure_logging("WARNING", json_output=settings.log_json)
    gates: dict[str, float] = load_gates(gates_file) if gates_file else {}
    for item in gate or []:
        name, _, value = item.partition("=")
        try:
            gates[name.strip()] = float(value)
        except ValueError as exc:
            raise typer.BadParameter(f"invalid gate {item!r}; expected name=value") from exc

    cases = load_golden(golden)

    async def main() -> EvalReport:
        container = await build_container(settings)
        try:
            return await run_evaluation(container, corpus, cases, k=k)
        finally:
            await container.aclose()

    result = _run(main())
    console.print(Markdown(result.to_markdown()))
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(result.to_json(), encoding="utf-8")
    if summary:
        summary.parent.mkdir(parents=True, exist_ok=True)
        summary.write_text(result.to_markdown(), encoding="utf-8")
    failures = check_gates(result, gates)
    for failure in failures:
        err.print(f"[red]Gate failed:[/red] {failure}")
    if failures:
        raise typer.Exit(1)


def main() -> None:
    app()
