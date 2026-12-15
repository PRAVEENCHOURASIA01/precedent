# 7. A fixed embedding dimension of 1536

* Status: Accepted
* Date: 2026-12-16

## Context

pgvector columns and HNSW indexes have a fixed dimension. Making the dimension configurable at
runtime would mean generating DDL from configuration, which breaks the guarantee that migrations
are reviewable, deterministic files.

## Decision

The embedding dimension is the constant `EMBEDDING_DIM = 1536`. OpenAI `text-embedding-3-*`
models are called with `dimensions=1536` (native for `-small`, Matryoshka-truncated for `-large`),
and the offline provider produces 1536-dimensional vectors. Switching embedding models requires
re-indexing, which `precedent reindex` handles.

## Consequences

Changing the dimension is a deliberate migration plus re-index, not a configuration flip.
Providers whose models cannot produce 1536 dimensions need a new migration.
