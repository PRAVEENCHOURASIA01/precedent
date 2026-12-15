# Developer entry points. `make help` lists them.
SHELL := /bin/bash
.DEFAULT_GOAL := help
# Build PyO3 against the project's interpreter (the system python3 may be older than 3.12).
ifneq ($(wildcard .venv/bin/python),)
export PYO3_PYTHON := $(CURDIR)/.venv/bin/python
endif

UV ?= uv
RUN := $(UV) run --frozen

.PHONY: help
help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*##/ {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------------------------------------------------------------------------- setup

.PHONY: install
install: ## Create .venv, build the Rust extension (release) and install git hooks
	$(UV) sync --frozen
	$(RUN) pre-commit install

.PHONY: build
build: ## Rebuild the Rust extension after changing crates/
	$(UV) sync --frozen --reinstall-package precedent

# ---------------------------------------------------------------------------- quality

.PHONY: fmt
fmt: ## Format Python and Rust
	$(RUN) ruff format .
	$(RUN) ruff check --fix .
	cargo fmt --all

.PHONY: lint
lint: ## Lint Python and Rust (no changes)
	$(RUN) ruff format --check .
	$(RUN) ruff check .
	$(RUN) python scripts/export_openapi.py --check
	cargo fmt --all --check
	cargo clippy --workspace --all-targets --locked -- -D warnings

.PHONY: typecheck
typecheck: ## Type-check with mypy (strict)
	$(RUN) mypy

.PHONY: check
check: lint typecheck test ## Everything CI runs, except the Docker build

# ---------------------------------------------------------------------------- tests

.PHONY: test-rust
test-rust: ## Rust unit tests
	cargo test --workspace --locked

.PHONY: test-unit
test-unit: ## Python unit tests (no Docker needed)
	$(RUN) pytest -m "not integration and not e2e"

.PHONY: test-integration
test-integration: ## Integration tests (Postgres + Redis via Testcontainers)
	$(RUN) pytest -m integration

.PHONY: test-e2e
test-e2e: ## End-to-end tests (API, worker and MCP server as processes)
	$(RUN) pytest -m e2e

.PHONY: test
test: test-rust ## All tests with coverage
	$(RUN) pytest --cov=precedent --cov-report=term --cov-report=xml

.PHONY: eval
eval: ## Run the evaluation harness with the CI quality gates (needs a migrated database)
	$(RUN) precedent eval --gates eval/gates.toml --report reports/eval.json --summary reports/eval.md

.PHONY: bench
bench: ## Benchmark the Rust kernels against the Python reference implementations
	$(RUN) python -m benchmarks.run
	cargo bench -p precedent-core --bench kernels -- --quick

# ---------------------------------------------------------------------------- running

.PHONY: up
up: ## Start Postgres, Redis, migrations, API and worker with Docker Compose
	docker compose up -d --build --wait

.PHONY: demo
demo: up ## Start the stack, load the example corpus and ask a question
	docker compose run --rm cli ingest examples/corpus
	docker compose run --rm cli ask "How do I mitigate pgbouncer connection pool exhaustion?"

.PHONY: down
down: ## Stop the stack (keeps data volumes)
	docker compose down

.PHONY: logs
logs: ## Follow API and worker logs
	docker compose logs -f api worker

.PHONY: dev
dev: ## Run the API locally with auto-reload (needs Postgres and Redis)
	$(RUN) precedent db upgrade
	$(RUN) precedent serve --reload

.PHONY: openapi
openapi: ## Regenerate docs/openapi.json from the FastAPI app
	$(RUN) python scripts/export_openapi.py

.PHONY: release-prep
release-prep: ## Set the version everywhere and date the changelog: make release-prep VERSION=x.y.z
	@test -n "$(VERSION)" || (echo "usage: make release-prep VERSION=x.y.z" && exit 1)
	python3 scripts/bump_version.py $(VERSION)
	$(UV) sync --frozen
	$(RUN) python scripts/export_openapi.py

.PHONY: clean
clean: ## Remove build artefacts and caches
	rm -rf target dist build .pytest_cache .mypy_cache .ruff_cache .coverage coverage.xml htmlcov reports
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
