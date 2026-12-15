# Deployment and operations

Precedent ships as one container image that plays every role (API, worker, migrations, CLI,
MCP server), plus Postgres with the pgvector extension and Redis.

## Topology

| Role | Command | Scaling | Health |
|---|---|---|---|
| API | `precedent serve` | Stateless; run several behind a load balancer | `GET /healthz` (liveness), `GET /readyz` (database and Redis) |
| Worker | `precedent worker` | Stateless; add replicas for ingestion throughput (`PRECEDENT_WORKER_CONCURRENCY` jobs each) | Prometheus endpoint on `PRECEDENT_WORKER_METRICS_PORT` (9100) |
| Migrations | `precedent db upgrade` | Run once per release, before the API and workers start | Exit code |
| Postgres with pgvector 0.8+ (tested on PostgreSQL 17) | | Vertical | `pg_isready` |
| Redis 7+ | | One instance; persistence optional (it holds the queue and caches) | `redis-cli ping` |

`docker-compose.yml` is a complete single-host deployment and a good template for others: a
one-shot `migrate` service gates `api` and `worker` with `service_completed_successfully`, and
every container has a health check. On Kubernetes, run the migration as a Job before each
rollout (for example a Helm pre-upgrade hook), point the liveness probe at `/healthz` and the
readiness probe at `/readyz`.

## Production checklist

- [ ] `PRECEDENT_ENV=production`. Startup then refuses the development defaults: an API key
      that starts with `pk_dev_` or is shorter than 32 characters, the default database
      password, and the offline provider (unless `PRECEDENT_ALLOW_OFFLINE_IN_PRODUCTION=true`).
- [ ] A real bootstrap key: `python -c "import secrets; print('pk_' + secrets.token_urlsafe(32))"`.
      Use it once to create per-team and per-agent keys with `POST /v1/api-keys` or
      `precedent keys create`, then remove `PRECEDENT_BOOTSTRAP_API_KEY` from the environment.
- [ ] `PRECEDENT_LLM_PROVIDER=openai` and `PRECEDENT_OPENAI_API_KEY` from a secret store.
- [ ] TLS terminated at the load balancer or ingress; the API itself speaks plain HTTP.
- [ ] `PRECEDENT_CORS_ORIGINS` only if a browser front end calls the API directly.
- [ ] `PRECEDENT_EXPOSE_DOCS=false` if the interactive API docs should not be public.
- [ ] Postgres backups. Redis needs none: losing it loses in-flight jobs and caches only
      (re-enqueue with `precedent reindex --pending`).
- [ ] Scrape `/metrics` and the worker's metrics port; ship stdout JSON logs.

## Configuration reference

All settings are environment variables with the `PRECEDENT_` prefix (case-insensitive), read
from the environment or a `.env` file. Invalid values stop the process at startup with a
message naming the setting. The source of truth is `src/precedent/config.py`.

### Runtime and storage

| Variable | Default | Notes |
|---|---|---|
| `PRECEDENT_ENV` | `development` | `development`, `test` or `production` |
| `PRECEDENT_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `PRECEDENT_LOG_JSON` | `true` | `false` for human-readable console logs |
| `PRECEDENT_DATABASE_URL` | `postgresql+asyncpg://precedent:precedent@localhost:5432/precedent` | SQLAlchemy URL with the `asyncpg` driver |
| `PRECEDENT_DATABASE_POOL_SIZE` | `10` | Per process |
| `PRECEDENT_DATABASE_MAX_OVERFLOW` | `10` | |
| `PRECEDENT_DATABASE_STATEMENT_TIMEOUT_MS` | `15000` | Applied to every connection |
| `PRECEDENT_REDIS_URL` | `redis://localhost:6379/0` | Empty disables Redis: ingestion runs in-process, no cache, no rate limiting. For development and tests only |

### Models

| Variable | Default | Notes |
|---|---|---|
| `PRECEDENT_LLM_PROVIDER` | `offline` | `offline` or `openai` |
| `PRECEDENT_OPENAI_API_KEY` | | Required for `openai` |
| `PRECEDENT_OPENAI_BASE_URL` | | Azure OpenAI, a gateway or a compatible server |
| `PRECEDENT_OPENAI_CHAT_MODEL` | `gpt-5-mini` | Answers and the LLM reranker |
| `PRECEDENT_OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | Requested at 1536 dimensions ([ADR 0007](adr/0007-fixed-embedding-dimension.md)) |
| `PRECEDENT_OPENAI_TIMEOUT_S` | `30` | |
| `PRECEDENT_OPENAI_MAX_RETRIES` | `3` | SDK retries with backoff, per call |
| `PRECEDENT_OPENAI_MAX_COMPLETION_TOKENS` | `900` | |
| `PRECEDENT_OPENAI_TEMPERATURE` | unset | Some reasoning models accept only the default |
| `PRECEDENT_EMBEDDING_BATCH_SIZE` | `128` | Texts per embeddings request |
| `PRECEDENT_MODEL_PRICES_JSON` | `{}` | `{"model": [prompt_usd_per_1M, completion_usd_per_1M]}` for cost estimates |

### Ingestion and retrieval

| Variable | Default | Notes |
|---|---|---|
| `PRECEDENT_CHUNK_MAX_TOKENS` | `350` | |
| `PRECEDENT_CHUNK_OVERLAP_TOKENS` | `40` | Must be smaller than the maximum |
| `PRECEDENT_MAX_DOCUMENT_BYTES` | `2000000` | Larger documents are rejected with 422 |
| `PRECEDENT_MAX_SIGNATURES_PER_CHUNK` | `16` | |
| `PRECEDENT_WORKER_MAX_TRIES` | `5` | Attempts for transient provider errors |
| `PRECEDENT_WORKER_CONCURRENCY` | `8` | Jobs per worker process |
| `PRECEDENT_WORKER_JOB_TIMEOUT_S` | `600` | |
| `PRECEDENT_WORKER_METRICS_PORT` | `9100` | Empty disables the endpoint |
| `PRECEDENT_RERANKER` | `bm25` | `bm25`, `llm` (needs `openai`) or `none` |
| `PRECEDENT_CANDIDATE_POOL` | `40` | Candidates per retrieval channel |
| `PRECEDENT_RRF_K` | `60` | |
| `PRECEDENT_RRF_WEIGHT_DENSE` / `_LEXICAL` / `_SIGNATURE` | `1.0` / `1.0` / `1.5` | Channel weights in fusion |
| `PRECEDENT_BM25_BLEND` | `0.35` | Weight of the BM25 score in the default reranker |
| `PRECEDENT_HNSW_EF_SEARCH` | `100` | pgvector recall/speed trade-off |
| `PRECEDENT_DEFAULT_SEARCH_LIMIT` | `8` | |
| `PRECEDENT_CONTEXT_TOKEN_BUDGET` | `3000` | Source tokens placed in an answer prompt |
| `PRECEDENT_EMBEDDING_CACHE_TTL_S` | `2592000` | 30 days; `0` keeps entries until evicted |
| `PRECEDENT_ANSWER_CACHE_TTL_S` | `600` | Cached answers are also invalidated by any corpus change |

### API

| Variable | Default | Notes |
|---|---|---|
| `PRECEDENT_API_HOST` / `PRECEDENT_API_PORT` | `0.0.0.0` / `8000` | |
| `PRECEDENT_API_ROOT_PATH` | | When served under a path prefix by a proxy |
| `PRECEDENT_CORS_ORIGINS` | `[]` | JSON list |
| `PRECEDENT_RATE_LIMIT_PER_MINUTE` | `120` | Per API key; `0` disables |
| `PRECEDENT_MAX_REQUEST_BYTES` | `4000000` | Larger request bodies get 413 |
| `PRECEDENT_BOOTSTRAP_WORKSPACE` | `default` | Created by `precedent db upgrade` |
| `PRECEDENT_BOOTSTRAP_API_KEY` | | Admin key created for that workspace by `precedent db upgrade` |
| `PRECEDENT_EXPOSE_DOCS` | `true` | `/docs`, `/redoc` and `/openapi.json` |

### Observability

| Variable | Default | Notes |
|---|---|---|
| `PRECEDENT_METRICS_ENABLED` | `true` | `/metrics` on the API |
| `PRECEDENT_TRACING_ENABLED` | `false` | OpenTelemetry traces over OTLP/HTTP |
| `PRECEDENT_OTLP_ENDPOINT` | | e.g. `http://otel-collector:4318`; standard `OTEL_*` variables also apply |
| `PRECEDENT_SERVICE_NAME` | `precedent` | Prefix of the trace `service.name`: `precedent-api`, `precedent-worker` |

### Clients (CLI and MCP server)

| Variable | Default | Notes |
|---|---|---|
| `PRECEDENT_URL` | `http://localhost:8000` | API base URL |
| `PRECEDENT_API_KEY` | | Key used by `ingest`, `ask`, `search`, `similar` and `precedent-mcp` |
| `PRECEDENT_MCP_ALLOW_WRITES` | `false` | Registers the `ingest_document` MCP tool |

## Observability

**Logs** are one JSON object per line on stdout, with `timestamp`, `level`, `event`,
`logger` and, inside a request, `request_id`, which is also returned in the `X-Request-ID`
header and in every error response. Each request produces one `http.request` access line with
method, route template, status and duration. Secrets are never logged: API keys are stored and
compared as SHA-256 hashes.

**Metrics** (Prometheus):

| Metric | Type | Labels |
|---|---|---|
| `precedent_http_requests_total` | counter | method, route, status |
| `precedent_http_request_duration_seconds` | histogram | method, route |
| `precedent_retrieval_duration_seconds` | histogram | stage (`embed`, `channels`, `rerank`) |
| `precedent_llm_requests_total` | counter | operation, model, outcome (`ok`, `transient_error`, `error`) |
| `precedent_llm_tokens_total` | counter | operation, model, kind |
| `precedent_cache_events_total` | counter | cache (`embedding`, `answer`), result (`hit`, `miss`) |
| `precedent_ingestion_jobs_total` | counter | status |
| `precedent_ingestion_chunks_total`, `precedent_flagged_chunks_total` | counter | |
| `precedent_answers_total` | counter | grounded, cached |
| `precedent_rate_limited_total` | counter | |
| `precedent_build_info` | gauge | version, provider |

Useful alerts: readiness failing; `precedent_ingestion_jobs_total{status="failed"}` increasing;
the share of `precedent_answers_total{grounded="false"}` rising (the corpus is missing
something people ask about); `precedent_llm_requests_total{outcome="error"}`; p95 of
`precedent_http_request_duration_seconds` for `/v1/answers`.

**Traces.** With tracing enabled, each API request and the service spans inside it
(`retrieval.search`, `answer.ask`) and the worker's `ingestion.process` spans are exported over
OTLP/HTTP, with candidate counts per retrieval channel, chunk counts and job IDs as
attributes. `docker compose --profile
observability up -d` starts Prometheus on <http://localhost:9090> and Jaeger on
<http://localhost:16686>; set `PRECEDENT_TRACING_ENABLED=true` in `.env` to send traces to it.

## Shutdown and upgrades

On `SIGTERM` the API stops accepting connections, finishes in-flight requests, then closes the
database pool and Redis connection. The worker stops taking jobs and cancels running ones; arq
redelivers an unfinished job, and processing is idempotent, so running a job twice is safe.

Run `precedent db upgrade` before rolling out a new version. Every migration also has a working
`downgrade`, and the test suite checks upgrade, downgrade and drift between the SQLAlchemy
models and the migrations.

## Sizing notes

Storage is dominated by embeddings: a 1536-dimension float32 vector is 6 KB, and the HNSW
index needs roughly as much again, so plan on about 15 KB per chunk including text, or around
1.5 GB for 100,000 chunks (on the order of 10,000 long documents). These are estimates. Search latency
on the example corpus is under 10 ms at p50 without network; with OpenAI it is dominated by the
query embedding (cached) and, for answers, by generation.
