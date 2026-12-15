# 5. MCP server as a thin client of the REST API

* Status: Accepted
* Date: 2026-12-16

## Context

MCP servers usually run next to the MCP client: on an engineer's laptop (stdio, launched by
Claude Desktop or Cursor) or as a sidecar. If the MCP server talked to Postgres directly, every
laptop would need database credentials and network access to the database, and authorisation,
rate limiting and usage accounting would be duplicated.

## Decision

`precedent-mcp` is a thin, stateless client of the REST API. It authenticates with an ordinary
API key and inherits that key's workspace, scopes and rate limit. Write tools
(`ingest_document`) are only registered when `PRECEDENT_MCP_ALLOW_WRITES=true`, and even then the
API key must have the `write` scope. It supports stdio and streamable-HTTP transports.

## Consequences

* One security boundary (the API) instead of two.
* The MCP server can be installed with `uvx` and pointed at a shared deployment.
* An extra HTTP hop per tool call, which is negligible next to retrieval and generation latency.
