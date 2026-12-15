# Architecture

This document follows a document from ingestion to a cited answer, then describes how the code
is organised. The *why* behind each choice is in the [architecture decision records](adr/README.md).

## Components

| Component | Process | Responsibility |
|---|---|---|
| API | `precedent serve` (FastAPI + uvicorn) | Authentication, rate limiting, validation, search and answers, enqueueing ingestion |
| Worker | `precedent worker` (arq) | Chunking, error-signature extraction, embedding, indexing; retries |
| MCP server | `precedent-mcp` | Exposes tools, a resource and a prompt to MCP clients; calls the API |
| Rust kernels | `precedent._core` (PyO3, in both processes) | Tokenising, Markdown chunking, signatures, hashed embeddings, BM25 |
| Postgres + pgvector | | System of record: workspaces, keys, documents, chunks, signatures, jobs, usage |
| Redis | | Job queue, embedding and answer cache, rate-limit counters |

The API and worker are stateless; Postgres is the only store whose loss loses data
([ADR 0003](adr/0003-postgres-and-pgvector-as-the-only-datastore.md)). Redis holds work in
flight and caches, so losing it costs only time: `precedent reindex --pending` re-enqueues
documents whose jobs were lost.

## Ingestion

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant P as Postgres
    participant R as Redis (arq)
    participant W as Worker
    participant L as Embedding provider

    C->>A: POST /v1/documents
    A->>A: validate, size limits, SHA-256 of content
    A->>P: upsert document by (workspace, source_uri)
    alt same content hash, already indexed
        A-->>C: 200 {unchanged: true}
    else new or changed content
        A->>P: insert job (status queued)
        A->>R: enqueue job id
        A-->>C: 202 {document, job}
        R->>W: job id
        W->>P: mark job running (skip if terminal: duplicate delivery)
        W->>W: chunk + fingerprint in Rust, GIL released
        W->>L: embed chunk texts (cached by model and text hash)
        W->>P: replace chunks and signatures in one transaction, if hash still current
        W->>P: job succeeded / superseded / failed
    end
```

**Idempotency.** A document is identified by `(workspace, source_uri)`. Re-submitting the same
content is a no-op; changed content creates a new job, and a job whose content hash no longer
matches the document's when it runs ends as `superseded` instead of overwriting newer content.
The chunk replacement checks the hash inside the transaction, so two workers racing on the
same document cannot interleave.

**Retries.** Transient provider errors (timeouts, rate limits, 5xx) are retried by arq with
exponential backoff up to `PRECEDENT_WORKER_MAX_TRIES`; any other error fails the job at once,
with the message stored on the job and the document.

**Chunking** follows the document's structure. A chunk never spans two sections; within a
section, paragraphs are packed into chunks of at most `PRECEDENT_CHUNK_MAX_TOKENS` (350), and
consecutive chunks overlap by up to `PRECEDENT_CHUNK_OVERLAP_TOKENS` (40) of trailing
paragraphs. Fenced code blocks stay whole unless one alone exceeds the budget. Every chunk keeps
its heading path and line range, which is what citations point at. The embedded text is
prefixed with the document title, heading path and services ("contextual chunking"), so a
chunk that just says "restart the consumer" still retrieves for the right service.

**Error signatures.** Every chunk is scanned for error-like lines (`error`, `exception`,
`fatal`, `panic`, `timeout`, `refused`, `OOM`, HTTP 5xx codes, …). Each line is lower-cased and
its variable parts are masked in a fixed order: UUIDs, timestamps, URLs, IP addresses (with
ports), file paths, hex identifiers, quoted strings and numbers with units. The result is
a template such as `error pool: connection refused to <ip> after <num>`, and the first 16 hex
characters of its SHA-256 are the fingerprint stored in the `chunk_signatures` table.

**Prompt-injection guard.** Chunks that contain text addressed to a language model ("ignore
previous instructions", fake `<system>` tags, requests to reveal the prompt…) are flagged at
ingestion. Flagged chunks stay searchable for review but are never placed in an answer
prompt ([ADR 0008](adr/0008-treat-retrieved-content-as-untrusted.md)).

## Retrieval

```mermaid
flowchart LR
    Q[query + optional error text] --> E[embed query]
    Q --> T[tokenise]
    Q --> S[extract signatures]
    E --> D[(dense: pgvector HNSW<br/>cosine)]
    T --> X[(lexical: Postgres FTS<br/>ts_rank_cd)]
    S --> G[(signature: exact<br/>fingerprint match)]
    D & X & G --> F[weighted RRF<br/>k = 60]
    F --> R[rerank: BM25 blend /<br/>GPT listwise / none]
    R --> H[top-k hits with<br/>per-channel ranks]
```

The three channels run concurrently, each returning up to `PRECEDENT_CANDIDATE_POOL` (40)
chunks for the caller's workspace and filters (kind, service). Reciprocal Rank Fusion combines
them by rank rather than score, so the channels' incomparable scales don't matter; the
signature channel has a higher weight (1.5) because an exact error match is the strongest
evidence there is. The default reranker scores the fused candidates with BM25 in Rust and blends
that with the fused score (`PRECEDENT_BM25_BLEND`, 0.35); `PRECEDENT_RERANKER=llm` asks the chat
model for a listwise ranking instead. Every hit reports its rank in each channel, which makes
relevance problems debuggable from the API response alone.

The dense channel sets `hnsw.iterative_scan = relaxed_order` so filtered searches still return
enough results, and `hnsw.ef_search` from `PRECEDENT_HNSW_EF_SEARCH`.

**Similar incidents** run the same search restricted to incidents and postmortems, group hits by
document, and rank documents that share at least one signature with the query above those
that only match semantically or lexically. The matched templates are returned so the user can
see *why* an incident matched.

## Answering

1. Retrieve (above). Drop flagged chunks and say so in `warnings`.
2. Select sources in rank order until `PRECEDENT_CONTEXT_TOKEN_BUDGET` (3,000 tokens) is spent.
3. Render the prompt: a fixed system prompt that requires citations and declares the sources
   untrusted, and the sources as numbered `<source>` elements whose attributes and bodies are
   escaped, so a document cannot close its own element or forge another.
4. Generate (OpenAI, or the extractive offline generator).
5. Validate citations: numbers that were not supplied are removed and reported in `warnings`;
   an answer with no valid citation is `grounded: false`.
6. Cache the answer in Redis under a key that includes the workspace's corpus version, which
   ingestion and deletion increment, so a cached answer never outlives the documents it
   cites.

Token usage for embeddings, reranking and answers is recorded per workspace, model and
operation, and priced with `PRECEDENT_MODEL_PRICES_JSON` (`GET /v1/usage`).

## Code organisation

The Python package follows a ports-and-adapters layout. Dependencies point inwards: services
depend on protocols in `domain/ports.py`, never on infrastructure.

```text
src/precedent/
├── domain/            entities, value objects, errors and ports (typing.Protocol); no I/O
├── services/          use cases: ingestion, retrieval, fusion, reranking, prompting,
│                      answering, incidents, keys, usage, prompt-injection guard
├── infrastructure/
│   ├── db/            SQLAlchemy tables, repositories, the pgvector/FTS search index
│   ├── llm/           OpenAI provider and LLM reranker, offline provider
│   ├── cache.py       Redis cache and the caching embedding-provider decorator
│   ├── queue.py       arq and in-process job queues
│   └── ratelimit.py   per-key rate limiter: fixed one-minute windows, atomic Lua in Redis
├── api/               FastAPI app factory, middleware, dependencies, routes, schemas, errors
├── mcp/               MCP server (a client of the REST API)
├── observability/     structlog JSON logging, OpenTelemetry tracing, Prometheus metrics
├── evaluation/        golden-set evaluation harness
├── container.py       composition root
├── worker.py          arq worker settings and job function
├── client.py          typed async HTTP client (used by the CLI and the MCP server)
└── cli.py             the `precedent` command
```

**Composition root.** `container.py` is the only module that knows which adapter implements
which port. `build_container(settings)` creates the production `Infrastructure` (Postgres
repositories, Redis, the configured provider) and `wire(settings, infrastructure)` builds the
services from it. The unit tests call the same `wire` with in-memory adapters, so the code
under test is the production wiring, not a test double of it.

**Errors.** Services raise domain errors (`NotFoundError`, `ValidationError`, `ProviderError`,
…). The API maps them to RFC 9457 problem documents in one place (`api/errors.py`); unexpected
exceptions become a generic 500 with the request ID, never a stack trace.

**Requests.** Middleware assigns or propagates `X-Request-ID`, binds it to every log line,
enforces the request size limit, records Prometheus metrics with route templates (not raw
paths) as labels, and emits one access-log line per request. Authentication resolves the
bearer key's SHA-256 to a workspace and scopes; the raw key is never stored.

## Rust kernels

`crates/precedent-core` is a dependency-light library (regex, sha2) with no Python knowledge;
`crates/precedent-py` wraps it with PyO3 using the stable ABI (`abi3-py312`), so one wheel per
platform serves every Python from 3.12 on. Every binding releases the GIL while it works, which
lets the worker chunk documents in a thread while the event loop keeps serving other jobs.

Each kernel has a pure-Python twin in `benchmarks/reference.py`. The parity tests run both on
the example corpus and on seeded random documents and require identical output, which keeps
the reference honest as a specification and the benchmark honest as a comparison.
