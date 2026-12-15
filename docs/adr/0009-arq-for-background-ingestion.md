# 9. arq on Redis for background ingestion

* Status: Accepted
* Date: 2026-12-16

## Context

Indexing a document calls the embedding API and can take seconds; it must not hold an HTTP
request open, must retry transient provider failures and must be safe to run more than once.

## Decision

Ingestion requests write the document and an `ingestion_jobs` row, then enqueue the job ID on
arq (asyncio-native, Redis-backed, already a dependency for caching). The worker:

* is idempotent: a job whose document content hash has changed since enqueueing is marked
  `superseded` instead of overwriting newer content;
* retries transient provider errors with exponential backoff (`arq.Retry`), up to a bounded
  number of attempts, and records permanent failures on the job;
* replaces a document's chunks in a single transaction.

The job table, not Redis, is the source of truth for job status, so losing Redis loses only
queued work, which `precedent reindex --pending` re-enqueues.

## Consequences

Celery would offer more features (routing, beat, a dashboard) at the cost of a synchronous worker
model; arq matches the async service code. The queue sits behind a `JobQueue` port, so swapping it
is a local change.
