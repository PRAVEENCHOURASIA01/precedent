# Precedent: the idea

## The problem

Every on-call engineer has been paged for an error that someone on the team has seen before.
The fix is written down, but it is scattered:

- **Runbooks** in a wiki that nobody can find at 3 a.m.
- **Postmortems** in a folder of Google Docs, searchable only by title.
- **Incident records** in a ticketing or paging tool, with the timeline in free text.
- **The error itself**, a stack trace or log line, which never matches a search query literally
  because it contains request IDs, timestamps, IP addresses and hostnames.

Keyword search fails on the last point, and generic "chat with your docs" tools fail on all of them:
they don't know that `connection refused to 10.0.3.17:5432 after 3012ms` and
`connection refused to 10.0.9.2:5432 after 87ms` are the same failure. Meanwhile AI coding and
operations agents (Claude, Cursor, internal SRE bots) are increasingly the first responders, and
they have no access to the team's operational memory at all.

## The product

**Precedent** is a self-hosted incident memory service. It answers one question well:

> *Has this happened before, and what fixed it?*

1. **Ingest** runbooks, postmortems, incident records and log excerpts through a REST API or CLI.
2. **Index** them three ways: dense embeddings (semantic), Postgres full-text (lexical) and
   **error signatures**: log and stack-trace lines normalised into stable fingerprints, so the
   same failure matches across hosts, request IDs and timestamps.
3. **Answer** with GPT, grounded only in retrieved sources, with **numbered citations** that are
   validated before the answer is returned.
4. **Expose** everything as an **MCP server**, so any MCP client can call
   `find_similar_incidents`, `search_knowledge` and `ask` during an investigation.

## Target users

- **SRE and platform teams** that want "similar incidents" and cited runbook answers without
  sending their postmortems to a SaaS vendor.
- **Teams building AI operations agents** that need a grounded, auditable knowledge tool with a
  stable contract (MCP) rather than ad-hoc vector-store glue.
- **Engineering organisations** that already run Postgres and want one more service, not a new
  data platform.

## Why this idea

| Criterion | How Precedent meets it |
|---|---|
| Real, recurring problem | Repeat incidents are common, and time-to-mitigate is dominated by "finding the thing we did last time". |
| RAG is essential, not decorative | The answer must come from the team's own documents, with citations an engineer can check. |
| MCP is the natural interface | Agents are already in the incident loop; MCP gives them a typed, permissioned tool instead of a prompt dump. |
| GPT where it adds value | Embeddings and answer synthesis use OpenAI; everything else is deterministic and testable. |
| Rust where it pays | Ingestion has to chew through large log excerpts and document sets: chunking, signature fingerprinting, hashed embeddings and BM25 scoring are CPU-bound text kernels, implemented in Rust and called from Python through PyO3 with the GIL released. The README shows the measured speed-up over a pure-Python baseline. |
| Open-source potential | Self-hostable with `docker compose up`, works offline without an API key, vendor-neutral protocol, clear extension points (providers, rerankers, connectors). |

## Alternatives considered

1. **A general "codebase and docs knowledge engine".** Useful, but crowded: many hosted and
   open-source tools already do it, and the author's existing projects (`rag-lens`,
   `devops-mcp`) cover RAG evaluation and local-repository MCP access. Little room to stand out.
2. **A log-analytics backend with LLM summaries.** Strong Rust story, but it competes with mature
   observability stacks and RAG would be a side feature rather than the core.
3. **A contract/legal document assistant.** Real demand, but the domain needs expertise and
   evaluation data that an open-source project cannot credibly supply.
4. **A customer-support ticket deflection bot.** Well-trodden; the hard parts are CRM integrations,
   not the backend.

Incident memory is narrow enough to do well, technical enough to justify Rust, and close enough to
agent workflows that the MCP interface is the headline feature rather than an add-on.

## Scope

### v1.0 (this repository)

- REST API (FastAPI) with API-key auth, scopes, per-key rate limiting and RFC 9457 errors.
- Asynchronous, idempotent ingestion through a Redis-backed job queue (arq).
- Postgres + pgvector storage with Alembic migrations.
- Hybrid retrieval: dense + lexical + error-signature channels, Reciprocal Rank Fusion, then a
  pluggable reranker (BM25 in Rust, or GPT listwise).
- Cited answers with prompt-injection mitigations and citation validation.
- MCP server (stdio and streamable HTTP) as a thin, permissioned client of the REST API.
- OpenAI provider for embeddings and generation; a deterministic **offline provider** so the whole
  stack runs, tests and evaluates without an API key.
- Token-usage accounting, embedding and answer caching.
- Structured logging, OpenTelemetry tracing, Prometheus metrics, health and readiness probes.
- Evaluation harness with a golden dataset, run in CI with quality gates.
- Docker images, Compose stack, GitHub Actions CI, security scanning and release automation.

### Later

- Connectors: PagerDuty / Opsgenie incidents, Confluence / Notion runbooks, GitHub issues.
- Cross-encoder reranking with a local model.
- Additional LLM providers (Anthropic, local OpenAI-compatible servers) behind the existing ports.
- Per-document ACLs within a workspace; SSO/OIDC for the admin API.
- Helm chart and horizontal autoscaling guidance.
- Incident clustering and "recurring failure" reports built on signatures.
