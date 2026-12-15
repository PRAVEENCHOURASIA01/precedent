# 3. Postgres + pgvector as the only system of record

* Status: Accepted
* Date: 2026-12-16

## Context

Retrieval needs dense vectors, full-text search, array overlap (for error signatures), metadata
filters and transactional updates when a document is re-indexed. A dedicated vector database
(Qdrant, Weaviate, Pinecone) would handle the first well and the rest poorly or not at all, and
would add a second source of truth to keep consistent with document metadata.

## Decision

Postgres 17 with the pgvector extension is the only system of record:

* `vector(1536)` column with an HNSW index (cosine) for dense search, using pgvector's iterative
  index scans so workspace filters do not starve the result set.
* A generated `tsvector` column with a GIN index for lexical search.
* A `text[]` column of signature fingerprints with a GIN index for overlap queries.
* Chunks are replaced in a single transaction, so readers never see a half-indexed document.

Redis is used only for derived, disposable state: the job queue, caches and rate-limit counters.

## Consequences

One database to back up, migrate (Alembic) and secure. Teams already running Postgres can use a
managed instance. At very large scale (tens of millions of chunks per workspace) a dedicated vector
store may become attractive; the `SearchIndex` port keeps that change local to one adapter.
