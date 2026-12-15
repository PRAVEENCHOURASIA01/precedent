# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0, minor versions may
contain breaking changes, which are called out.

## [Unreleased]

## [0.1.0] - 2026-12-16

First public release.

### Added

- REST API (`/v1`) for documents, ingestion jobs, hybrid search, cited answers, similar
  incidents, API keys and token usage, with RFC 9457 problem responses and an OpenAPI schema.
- Workspaces and API keys with `read`, `write` and `admin` scopes; keys stored as SHA-256
  hashes; per-key rate limiting in Redis; request and document size limits.
- Asynchronous, idempotent ingestion on arq: content hashing, superseded-job detection and
  retries with exponential backoff for transient provider errors.
- Hybrid retrieval: pgvector HNSW, Postgres full-text search and an error-signature channel,
  fused with weighted Reciprocal Rank Fusion and reranked with BM25 (Rust) or GPT listwise.
- Grounded answers with numbered citations validated against the supplied sources, a
  prompt-injection guard that quarantines suspicious chunks, and an answer cache invalidated
  by corpus changes.
- OpenAI provider (embeddings, chat, reranking) with token and cost accounting, and an offline
  provider (hashed embeddings, extractive answers) that needs no API key.
- Rust kernels via PyO3 (`precedent._core`): tokenizer, structure-aware Markdown chunker,
  error-signature fingerprinting, hashed embeddings and BM25, 3–10× faster than the pure-Python
  references they are tested against.
- MCP server (`precedent-mcp`, stdio and streamable HTTP) with `find_similar_incidents`, `ask`,
  `search_knowledge` and `get_document` tools, an opt-in `ingest_document` tool, a document
  resource and a `triage_incident` prompt.
- `precedent` CLI: serve, worker, migrations, keys, ingest (Markdown with front matter, JSON
  incident records, logs), ask, search, similar, reindex and eval.
- Evaluation harness with a 24-case golden set over an example incident corpus, and quality
  gates enforced in CI.
- JSON logging with request IDs, Prometheus metrics, OpenTelemetry tracing, liveness and
  readiness probes, graceful shutdown.
- Multi-stage container image running as a non-root user, Docker Compose stack with an
  optional Prometheus and Jaeger profile, GitHub Actions for CI, security scanning and
  tag-driven releases.

[Unreleased]: https://github.com/PRAVEENCHOURASIA01/precedent/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/PRAVEENCHOURASIA01/precedent/releases/tag/v0.1.0
