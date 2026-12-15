# 1. Record architecture decisions

* Status: Accepted
* Date: 2026-12-16

## Context

Precedent is meant to be maintained by contributors who were not present when it was designed.
The reasons behind non-obvious choices (why Rust, why one datastore, why the MCP server does not
talk to the database) are easy to lose and expensive to rediscover.

## Decision

Significant decisions are recorded as numbered ADRs in `docs/adr/`. A pull request that changes
one of these decisions adds a new ADR that supersedes the old one.

## Consequences

Reviewers can ask "which ADR covers this?" and newcomers have a reading list. Small, reversible
choices do not need a record.
