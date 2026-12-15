# Contributing to Precedent

Thank you for helping. This guide covers the development setup, the conventions the code
follows and how changes get merged. By participating you agree to the
[code of conduct](CODE_OF_CONDUCT.md).

## Ways to help

- **Report a bug** with the issue template: what you ran, what you expected, what happened,
  and the `request_id` from the error response or logs if there is one.
- **Improve retrieval quality.** Add golden cases to `eval/golden.jsonl` that fail today, or
  change retrieval and show the evaluation report before and after.
- **Add a connector, provider or reranker.** Open an issue first to agree on the shape; these
  plug in behind the ports in `src/precedent/domain/ports.py`.
- **Documentation**: anything that confused you is worth fixing.

Security issues go through [SECURITY.md](SECURITY.md), not public issues.

## Development setup

You need Python 3.12+, [uv](https://docs.astral.sh/uv/), a stable Rust toolchain
(`rustup` picks it up from `rust-toolchain.toml`) and Docker.

```bash
git clone https://github.com/PRAVEENCHOURASIA01/precedent.git && cd precedent
make install          # uv sync (builds the Rust extension) + pre-commit hooks
make test-unit        # under a minute, no Docker
make check            # what CI runs: lint, types, Rust and Python tests with coverage
```

After changing Rust code, run `make build` to rebuild the extension into the virtualenv.
To run the service against real dependencies, start them with
`docker compose up -d postgres redis`, then `make dev` and `uv run precedent worker`.

## Where things go

The code follows a ports-and-adapters layout, described in
[docs/architecture.md](docs/architecture.md). In short:

- Business rules go in `services/` and depend only on `domain/` (models, errors, ports).
- Anything that talks to the outside world goes in `infrastructure/` and implements a port.
- `container.py` is the only place that chooses implementations.
- HTTP concerns (status codes, schemas, auth) stay in `api/`.
- CPU-bound text processing goes in `crates/precedent-core`, with a pure-Python twin in
  `benchmarks/reference.py` and a parity test.

## Conventions

- **Python**: formatted and linted by ruff, type-checked by `mypy --strict`. No `Any` in public
  signatures without a reason in a comment. Pydantic models at the edges (API, settings),
  dataclasses inside.
- **Rust**: `cargo fmt`, `cargo clippy -- -D warnings`, no `unsafe` in the core crate (it is
  `#![forbid(unsafe_code)]`), and no panics on user input: bindings raise Python exceptions.
- **Errors**: raise domain errors from services; the API maps them to problem documents in
  one place. Don't return HTTP status codes from services.
- **Logging**: structured events (`log.info("document.indexed", chunks=12)`), never secrets or
  document content.
- **Tests** accompany every change. Unit tests use the in-memory adapters in `tests/fakes.py`
  through the production wiring; use integration tests (`tests/integration`) for SQL, Redis and
  migrations. Mock OpenAI at the HTTP transport, never by patching services.
- **Migrations**: `uv run alembic revision --autogenerate -m "..."`, then review the file. The
  drift test fails if models and migrations disagree.
- **Configuration**: new settings go in `config.py` with validation, in `.env.example` if
  users commonly need them, and in `docs/deployment.md`.
- **API changes**: run `make openapi` and commit `docs/openapi.json`; CI checks it.
- **Architecture decisions** that are hard to reverse get an ADR in `docs/adr/`.

## Commits and pull requests

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/):
`feat(api): …`, `fix(worker): …`, `perf(core): …`, `docs: …`, `test: …`, `chore: …`.
Breaking changes say so with `!` (`feat(api)!: …`) and a `BREAKING CHANGE:` footer.

A pull request should:

1. Do one thing, with a description of what and why.
2. Pass CI: lint, types, tests, evaluation gates and the Docker smoke test.
3. Update the docs and `CHANGELOG.md` (under *Unreleased*) for user-visible changes.
4. Include the evaluation report when it touches chunking, retrieval, prompts or providers.

Maintainers squash-merge, so the PR title becomes the commit message.

## Releases

Maintainers cut releases: `make release-prep VERSION=x.y.z` sets the version in every
manifest and dates the changelog; after that change is merged, pushing the tag `vx.y.z` builds
wheels for Linux, macOS and Windows, publishes the multi-arch image to GHCR and creates the
GitHub release from the changelog.
