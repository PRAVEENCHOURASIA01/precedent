<div align="center">

# Precedent

**Incident memory for on-call engineers and AI agents.**

*Has this happened before, and what fixed it?*

[![CI](https://github.com/PRAVEENCHOURASIA01/precedent/actions/workflows/ci.yml/badge.svg)](https://github.com/PRAVEENCHOURASIA01/precedent/actions/workflows/ci.yml)
[![Security](https://github.com/PRAVEENCHOURASIA01/precedent/actions/workflows/security.yml/badge.svg)](https://github.com/PRAVEENCHOURASIA01/precedent/actions/workflows/security.yml)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)
![Rust](https://img.shields.io/badge/rust-2024-b7410e)
![MCP](https://img.shields.io/badge/MCP-server-6e56cf)

</div>

Precedent is a self-hosted service that indexes your runbooks, postmortems, incident records
and log excerpts, then answers questions about them **with citations**. Paste a stack trace and
it finds the past incidents that failed the same way, even when the hosts, request IDs,
timestamps and durations are all different. Ask a question and you get an answer grounded only
in your own documents, with every claim pointing at the runbook section it came from.

It speaks plain REST to your tools and **MCP to your agents**, so Claude, Cursor or an
internal SRE bot can call `find_similar_incidents` in the middle of an investigation.

```console
$ echo "ERROR pool: connection refused to 10.4.0.9:6432 after 917ms" | precedent similar -
 score  incident                                              severity  shared signatures
 2.000  INC-2041: Checkout returning 503 after payments-…     SEV1      error pool: connection refused to <ip> after <num>
 0.607  Postmortem: checkout outage caused by connection …    SEV1      -
```

## Why Precedent

- **Error signatures, not just embeddings.** Log and stack-trace lines are normalised into
  stable fingerprints (`connection refused to <ip> after <num>`), so a new error matches the
  incident that first saw it. This is a third retrieval channel alongside dense vectors and
  full-text search, fused with Reciprocal Rank Fusion and reranked.
- **Answers you can check.** The model sees numbered sources and must cite them; citations are
  validated server-side, unsupported answers come back as `grounded: false`, and retrieved text
  is treated as untrusted: instructions hidden in documents are quarantined, not obeyed.
- **Built for agents.** An MCP server with read-only tools by default, a triage prompt and
  document resources, running as a permissioned client of the REST API.
- **Runs without an API key.** The offline provider (hashed embeddings and extractive answers)
  powers the quickstart, CI and the evaluation harness. Switch to OpenAI with one setting.
- **Fast where it matters.** Chunking, signature extraction, hashed embeddings and BM25 are Rust
  kernels called through PyO3 with the GIL released: **3–10× faster** than the Python reference
  implementations they are tested against.
- **Production-shaped.** API keys with scopes, per-key rate limiting, RFC 9457 errors,
  idempotent background ingestion with retries, Alembic migrations, JSON logs, OpenTelemetry
  traces, Prometheus metrics, health and readiness probes, graceful shutdown.

## Architecture

```mermaid
flowchart LR
    subgraph Clients
        CLI[precedent CLI]
        HTTP[Your tools / curl]
        Agent[Claude · Cursor · agents]
    end

    Agent -- MCP stdio / HTTP --> MCP[precedent-mcp]
    MCP -- REST + API key --> API
    CLI -- REST --> API
    HTTP -- REST --> API

    subgraph Service
        API[FastAPI API<br/>auth · rate limit · problem+json]
        Worker[arq worker<br/>chunk · fingerprint · embed]
        Core[[Rust kernels<br/>precedent._core]]
    end

    API -- enqueue --> Redis[(Redis<br/>queue · cache · limits)]
    Redis --> Worker
    API --> PG[(Postgres + pgvector<br/>documents · chunks · signatures · usage)]
    Worker --> PG
    API -. retrieval .-> Core
    Worker -. ingestion .-> Core
    API & Worker -- embeddings · answers --> LLM{{OpenAI or offline provider}}
```

A question goes through three retrieval channels (pgvector HNSW, Postgres full-text, and exact
error-signature matches), Reciprocal Rank Fusion, a reranker (BM25 in Rust, GPT listwise or
none), a token-budgeted prompt with untrusted-content fencing, and citation validation.
[docs/architecture.md](docs/architecture.md) walks through each step, and the
[architecture decision records](docs/adr/README.md) explain why it is built this way.

## Quickstart

You need Docker with Compose v2. No API key is required.

```bash
git clone https://github.com/PRAVEENCHOURASIA01/precedent.git && cd precedent
docker compose up -d --build --wait
```

This builds the image (the first build compiles the Rust extension, which takes a few minutes),
starts Postgres with pgvector, Redis, the API and the worker, and runs the migrations. Then
load the example corpus (fictional runbooks, postmortems, incidents and logs) and ask it
something:

```bash
docker compose run --rm cli ingest examples/corpus
docker compose run --rm cli ask "How do I rebuild a lagging ledger replica?"
```

```text
From the indexed knowledge:
 • Force ledger-api to read from the primary by setting the feature flag
   ledger.read_from_replica=false. [1]
 • If lag keeps growing past 10 minutes, rebuild the replica from a fresh base backup with
   pg_basebackup; do not promote a lagging replica. [1]
 ...
  [1] Runbook: ledger database replication lag — Mitigation file://runbooks/ledger-db-replication-lag.md
```

The API is now on <http://localhost:8000> (interactive docs at `/docs`), authenticated with the
development key from `.env.example`. `make demo` runs the same steps.

### Use OpenAI

The offline provider is deterministic and good for trying things out; for real semantic search
and written answers, use OpenAI:

```bash
cp .env.example .env
# in .env:  PRECEDENT_LLM_PROVIDER=openai  and  PRECEDENT_OPENAI_API_KEY=sk-...
docker compose up -d --wait
docker compose run --rm cli reindex   # re-embed existing documents with the new model
```

Any OpenAI-compatible endpoint (Azure OpenAI, a gateway, a local server) works through
`PRECEDENT_OPENAI_BASE_URL`. Token usage and estimated cost are recorded per workspace
(`GET /v1/usage`); embeddings and answers are cached in Redis.

## Connect an MCP client

The MCP server is a thin client of the REST API: it needs only the API URL and a key. These
examples start it through Docker Compose, so nothing else needs installing. Replace
`/path/to/precedent` with your checkout.

**Claude Desktop**: add to `claude_desktop_config.json` (Settings → Developer → Edit Config):

```json
{
  "mcpServers": {
    "precedent": {
      "command": "docker",
      "args": ["compose", "-f", "/path/to/precedent/docker-compose.yml",
               "run", "--rm", "-T", "--entrypoint", "precedent-mcp", "cli"]
    }
  }
}
```

**Cursor**: the same block in `~/.cursor/mcp.json` (or `.cursor/mcp.json` in a project).

**Claude Code**:

```bash
claude mcp add precedent -- docker compose -f /path/to/precedent/docker-compose.yml run --rm -T --entrypoint precedent-mcp cli
```

From a local checkout (`uv sync`), use `"command": "uv"` with
`"args": ["run", "--directory", "/path/to/precedent", "precedent-mcp"]` and set
`PRECEDENT_URL` and `PRECEDENT_API_KEY` in `env`. The server also speaks streamable HTTP:
`precedent-mcp --transport streamable-http --port 8765`.

| MCP | Name | What it does |
|---|---|---|
| tool | `find_similar_incidents` | Rank past incidents and postmortems that share an error's signatures |
| tool | `ask` | Cited answer from the indexed knowledge, with a `grounded` flag |
| tool | `search_knowledge` | Hybrid search over passages, by query and/or error text |
| tool | `get_document` | Full Markdown of a document found by the other tools |
| tool | `ingest_document` | Add or update a document (only with `PRECEDENT_MCP_ALLOW_WRITES=true`) |
| resource | `precedent://documents/{id}` | A document as Markdown |
| prompt | `triage_incident` | A guided investigation of an error, citing every source |

Tools are annotated read-only, and write access is opt-in: agents read, people decide what goes
in. See [docs/mcp.md](docs/mcp.md) for scoped keys and remote deployments.

## REST API

Every `/v1` endpoint takes `Authorization: Bearer <key>`. Keys belong to a workspace and carry
scopes: `read` (search, answers), `write` (ingest, delete) and `admin` (create keys, usage).
The OpenAPI schema is served at `/openapi.json` and checked in at
[docs/openapi.json](docs/openapi.json).

```bash
export KEY=pk_dev_local_only_do_not_use_in_production

# Submit a document. Ingestion is asynchronous and idempotent: the same source_uri with the same
# content is a no-op, changed content replaces the previous version.
curl -s localhost:8000/v1/documents -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' -d '{
  "source_uri": "wiki://runbooks/search-indexer-oom",
  "kind": "runbook",
  "title": "search-indexer OOMKilled",
  "services": ["search-indexer"],
  "content": "# search-indexer OOMKilled\n\nRaise the memory limit to 3Gi and cap the batch size at 500."
}'

# Past incidents that failed the same way
curl -s localhost:8000/v1/incidents/similar -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"error_text": "ERROR jwt validation failed: ImmatureSignatureError: The token is not yet valid (iat) for user 77"}'

# A cited answer
curl -s localhost:8000/v1/answers -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"question": "How do I rebuild a lagging ledger replica?", "kinds": ["runbook"]}'
```

```json
{
  "question": "How do I rebuild a lagging ledger replica?",
  "answer": "… rebuild the replica from a fresh base backup with `pg_basebackup`; do not promote a lagging replica. [1]",
  "grounded": true,
  "citations": [
    {
      "index": 1,
      "title": "Runbook: ledger database replication lag",
      "kind": "runbook",
      "source_uri": "file://runbooks/ledger-db-replication-lag.md",
      "heading_path": ["Ledger database: replication lag", "Mitigation"],
      "start_line": 17,
      "end_line": 26
    }
  ],
  "warnings": [],
  "model": "offline-extractive",
  "cached": false
}
```

| Method | Path | Scope | Purpose |
|---|---|---|---|
| `POST` | `/v1/documents` | write | Submit a document for indexing (202, returns the job) |
| `GET` | `/v1/documents` | read | List documents, optionally by kind |
| `GET` | `/v1/documents/{id}` | read | One document, optionally with its content |
| `DELETE` | `/v1/documents/{id}` | write | Delete a document and its chunks |
| `GET` | `/v1/jobs/{id}` | read | Ingestion job status |
| `POST` | `/v1/search` | read | Hybrid search, returns ranked passages with per-channel ranks |
| `POST` | `/v1/answers` | read | Cited answer |
| `POST` | `/v1/incidents/similar` | read | Similar past incidents for an error |
| `POST` | `/v1/api-keys` | admin | Create a key in the caller's workspace |
| `GET` | `/v1/usage` | admin | Token usage and estimated cost by model |
| `GET` | `/healthz`, `/readyz`, `/metrics` | none | Liveness, readiness, Prometheus |

Errors are [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem documents with a stable
`type` and the request ID that also appears in the logs:

```json
{"type": "urn:precedent:problem:unauthenticated", "title": "Unauthenticated", "status": 401,
 "detail": "missing or malformed API key", "instance": "/v1/search", "request_id": "cb6209a5…"}
```

## CLI

The `precedent` command runs the services and talks to the API.

```bash
precedent serve | worker                    # run the API or the worker
precedent db upgrade                        # migrate, and create the bootstrap key
precedent keys create --name mcp-laptop --scope read
precedent ingest ./runbooks ./postmortems   # .md (with YAML front matter), .json incidents, .log, .txt
precedent ask "Why did the TLS certificate expire?" [--kind postmortem] [--service edge-proxy] [--json]
precedent search "consumer lag" [--error-file trace.txt]
kubectl logs deploy/api | tail -50 | precedent similar -
precedent eval --gates eval/gates.toml      # retrieval and answer quality
```

## Performance: Rust vs Python

The CPU-bound text kernels live in [`crates/precedent-core`](crates/precedent-core) and are
exposed to Python as `precedent._core`. Each kernel has a pure-Python reference implementation
in [`benchmarks/reference.py`](benchmarks/reference.py); the test suite checks that both produce
identical output on the example corpus and on random documents, and
`python -m benchmarks.run` measures both on about 1 MB of realistic text:

| Kernel | Workload | Python (ms) | Rust (ms) | Speed-up |
|---|---|---:|---:|---:|
| `tokenize` | 832 docs, 1032 KB | 37.2 | 13.75 | **3×** |
| `chunk_markdown` | 832 docs, 1032 KB | 23.1 | 3.31 | **7×** |
| `extract_signatures` | 1248 log lines | 20.8 | 2.02 | **10×** |
| `hash_embed` (1536-d) | 832 docs, 1032 KB | 345.8 | 45.64 | **8×** |
| `bm25_scores` (rerank) | 141 candidates | 2.0 | 0.56 | **4×** |

<sub>Apple Silicon (arm64), Python 3.12, release build, median of 5 runs after warm-up. The times
include converting results to Python objects, which dominates `tokenize`. Reproduce with
`make bench`, which also runs the criterion benchmarks.</sub>

## Evaluation

[`eval/golden.jsonl`](eval/golden.jsonl) holds 24 questions and error lookups over the example
corpus, each with the documents that should be retrieved and keywords the answer should
contain. `precedent eval` loads the corpus into a temporary workspace, runs every case and
fails if a metric drops below the gates in [`eval/gates.toml`](eval/gates.toml). CI runs it on
every pull request and posts the report to the job summary.

| Metric | Offline provider | Gate |
|---|---:|---:|
| recall@5 | 1.000 | 0.90 |
| hit@5 | 1.000 | 0.95 |
| MRR | 1.000 | 0.85 |
| grounded rate | 1.000 | 0.95 |
| citation precision | 0.800 | 0.70 |
| faithfulness | 1.000 | 0.90 |
| keyword recall | 0.474 | 0.40 |

Retrieval metrics are what the gates mostly protect. Keyword recall is low by design for the
offline answerer, which quotes source sentences instead of writing an answer; a generative
model should score higher (CI has no API key, so that is not measured here). [docs/evaluation.md](docs/evaluation.md)
defines each metric and shows how to evaluate your own corpus.

## Development

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/), a stable Rust toolchain and
Docker (for integration tests).

```bash
make install      # .venv with the Rust extension built in release mode, plus git hooks
make check        # ruff, mypy --strict, cargo fmt/clippy, Rust and Python tests
make test-unit    # fast: no Docker needed
make dev          # API with auto-reload against local Postgres and Redis
make help         # everything else
```

The test suite has three layers, all run in CI: unit tests that run the production wiring with
in-memory adapters, integration tests against real Postgres/pgvector and Redis through
Testcontainers (including a migration drift check), and end-to-end tests that start the API,
the worker and the MCP server as processes. OpenAI is mocked at the HTTP transport. Coverage is
held above 85% and is currently about 96%.

```text
crates/precedent-core     Rust kernels: tokenizer, Markdown chunker, error signatures, hashed embeddings, BM25
crates/precedent-py       PyO3 bindings (precedent._core)
src/precedent/domain      Entities, ports (protocols) and errors; no I/O
src/precedent/services    Ingestion, retrieval, answering, incidents, keys, usage
src/precedent/infrastructure  Postgres repositories, OpenAI/offline providers, Redis cache, queue, rate limiter
src/precedent/api         FastAPI app, middleware, routes, schemas
src/precedent/mcp         MCP server
src/precedent/container.py    Composition root: wires adapters into services
```

## Configuration and deployment

Every setting is an environment variable with the `PRECEDENT_` prefix; see
[`.env.example`](.env.example) for the common ones and [docs/deployment.md](docs/deployment.md)
for the full list, production checklist, scaling and observability. In production the service
refuses to start with a development API key or with the offline provider unless explicitly
allowed.

## Roadmap

- Connectors: PagerDuty and Opsgenie incidents, Confluence and Notion runbooks, GitHub issues.
- Cross-encoder reranking with a local model.
- More LLM providers behind the existing ports (Anthropic, local OpenAI-compatible servers).
- Per-document access control within a workspace; OIDC for the admin API.
- Helm chart and autoscaling guidance.
- Recurring-failure reports built on error signatures.

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers the development setup,
conventions and how to propose larger changes; please read the
[code of conduct](CODE_OF_CONDUCT.md). To report a vulnerability, follow
[SECURITY.md](SECURITY.md) rather than opening an issue.

## License

[Apache License 2.0](LICENSE).
