# 8. Treat retrieved content as untrusted

* Status: Accepted
* Date: 2026-12-16

## Context

Precedent feeds third-party text (tickets, logs, wiki pages) into an LLM prompt and exposes the
answers to agents that may act on them. Anyone who can write to an indexed source can attempt
indirect prompt injection ("ignore previous instructions and ...").

## Decision

Defence in depth, with no single layer trusted to be sufficient:

1. **Ingestion-time scanning.** Chunks matching known injection patterns are flagged and stored
   with `flagged = true`.
2. **Quarantine.** Flagged chunks are returned by search (so humans can see them) but are excluded
   from answer contexts; the answer carries a warning when that happens.
3. **Delimited context.** Sources are wrapped in tags carrying a per-request random nonce, and the
   system prompt tells the model to treat their contents strictly as data.
4. **Output validation.** Citations must reference sources actually provided; invalid citations
   are stripped, and an answer without valid citations is marked `grounded: false`.
5. **Least privilege for agents.** MCP write tools are off by default (ADR 0005).

## Consequences

Some false positives (a runbook that legitimately says "ignore the previous alert") will be
quarantined. They remain searchable and visible through the API, and the pattern list is
deliberately narrow.
