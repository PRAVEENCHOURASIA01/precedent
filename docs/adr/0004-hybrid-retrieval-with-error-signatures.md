# 4. Hybrid retrieval with an error-signature channel

* Status: Accepted
* Date: 2026-12-16

## Context

Incident questions mix natural language ("why did checkout fail after the deploy?") with literal
artefacts (error messages, service names, config keys). Dense retrieval handles the first and
misses exact identifiers; lexical retrieval does the opposite. Neither recognises that two log
lines differing only in IPs, IDs and timings describe the same failure.

## Decision

Retrieval runs three candidate channels in parallel and fuses them:

1. **Dense**: cosine similarity on embeddings of contextualised chunks (title + heading path +
   text).
2. **Lexical**: Postgres full-text search with an OR query over the query's tokens, ranked with
   `ts_rank_cd`.
3. **Signature**: error lines in the query are fingerprinted (Rust) and matched against chunk
   fingerprints by array overlap.

Candidates are fused with Reciprocal Rank Fusion (k = 60), which needs no score calibration
between channels. A pluggable reranker then re-orders the fused pool:

* `bm25` (default): Okapi BM25 over the candidate texts (Rust), blended with the fused score.
* `llm`: a GPT listwise reranker for higher precision at extra cost and latency.
* `none`: fused order only.

## Consequences

Each channel is independently testable and observable (per-channel ranks are returned in the
search response for debugging). The evaluation harness measures the combined effect in CI.
Postgres `ts_rank_cd` is not BM25; BM25 is applied at the rerank stage, over the fused pool.
