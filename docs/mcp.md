# MCP server

`precedent-mcp` exposes Precedent to any [Model Context Protocol](https://modelcontextprotocol.io)
client. It is a stateless client of the REST API
([ADR 0005](adr/0005-mcp-server-as-a-thin-api-client.md)): it holds no database connection,
authenticates with an ordinary API key and inherits that key's workspace, scopes and rate
limit. Anything an agent can do through MCP, the same key could do through the API, and
nothing more.

## Configuration

| Variable | Purpose |
|---|---|
| `PRECEDENT_URL` | API base URL, e.g. `http://localhost:8000` |
| `PRECEDENT_API_KEY` | API key; a `read`-scoped key is enough unless writes are enabled |
| `PRECEDENT_MCP_ALLOW_WRITES` | `true` registers `ingest_document` (the key then needs `write`) |
| `PRECEDENT_LOG_LEVEL`, `PRECEDENT_LOG_JSON` | Logs go to stderr; stdout carries the protocol |

Create a dedicated key for each agent or person so usage and rate limits are attributable:

```bash
docker compose run --rm cli keys create --name claude-desktop --scope read
```

## Client setup

Each example starts the server through Docker Compose from a checkout of this repository, so
the client needs only Docker. `docker compose run` also starts the stack if it is not running.
Pass your own key by adding `-e PRECEDENT_API_KEY=pk_...` before `cli` in the arguments;
without it the development key from the Compose file is used.

### Claude Desktop

Settings → Developer → Edit Config, then add:

```json
{
  "mcpServers": {
    "precedent": {
      "command": "docker",
      "args": ["compose", "-f", "/path/to/precedent/docker-compose.yml",
               "run", "--rm", "-T", "--entrypoint", "precedent-mcp", "cli"]
    }
  }
}
```

Restart Claude Desktop; the tools appear under the tools menu in a new chat.

### Cursor

Add the same `mcpServers` block to `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json`
(one project).

### Claude Code

```bash
claude mcp add precedent -- docker compose -f /path/to/precedent/docker-compose.yml run --rm -T --entrypoint precedent-mcp cli
```

### Without Docker

After `uv sync` in a checkout:

```json
{
  "mcpServers": {
    "precedent": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/precedent", "precedent-mcp"],
      "env": {
        "PRECEDENT_URL": "https://precedent.internal.example.com",
        "PRECEDENT_API_KEY": "pk_..."
      }
    }
  }
}
```

### Streamable HTTP

For a shared deployment, run the server once and point clients at it:

```bash
precedent-mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

The HTTP transport has no authentication of its own: everyone who can reach it acts with the
server's API key. Keep it on localhost or a private network, or put it behind a proxy that
authenticates users, and give it a `read`-scoped key.

## Tools, resources and prompts

### `find_similar_incidents`

Ranks past incidents and postmortems that share signatures with an error.

| Argument | Type | Notes |
|---|---|---|
| `error_text` | string (≤ 8,000 chars) | Log lines or a stack trace, pasted verbatim |
| `services` | list of strings, optional | Restrict to these services |
| `limit` | 1–20, default 5 | |

Returns `incidents[]` with `title`, `severity`, `occurred_at`, `services`, `score`,
`matched_signatures` (the normalised error templates both sides share), `snippet` and
`document_id`, plus `query_signatures`.

### `ask`

Answers a question from the indexed documents. Arguments: `question` (≤ 2,000 chars), and
optional `kinds` (`runbook`, `postmortem`, `incident`, `log`, `doc`) and `services`. Returns
`answer` with `[n]` markers, `citations[]` (title, source URI, heading path, line range),
`grounded` and `warnings`. When `grounded` is false the knowledge base did not support an
answer, and agents should say so rather than improvise.

### `search_knowledge`

Hybrid search returning ranked passages. Arguments: `query`, `error_text` (either or both),
`kinds`, `services`, `limit` (1–50). Each hit reports its rank in the dense, lexical and
signature channels.

### `get_document`

Full Markdown and metadata of a document, by the `document_id` the other tools return.

### `ingest_document` (opt-in)

Registered only with `PRECEDENT_MCP_ALLOW_WRITES=true`. Arguments mirror `POST /v1/documents`:
`source_uri`, `kind`, `title`, `content`, and optional `services`, `tags`, `severity`.
Re-using a `source_uri` updates that document.

### Resource: `precedent://documents/{document_id}`

The document as Markdown, for clients that attach resources to the conversation.

### Prompt: `triage_incident`

Arguments: `error_text`, optional `service`. Produces a step-by-step investigation that calls
`find_similar_incidents`, reads the best matches, asks for runbook steps and proposes next
steps with citations, without running anything unapproved.

## Design notes

- **Read-only by default.** Read tools carry `readOnlyHint: true`; the write tool is
  `idempotentHint: true`, `destructiveHint: false`. Agents can investigate freely; adding
  knowledge is a human decision unless an operator opts in.
- **Errors are tool errors.** API failures (validation, rate limits, auth) come back as MCP
  tool errors with the API's problem detail and request ID, so the model can correct its call
  and an operator can find the request in the logs.
- **Untrusted content stays untrusted.** Tool results contain text from documents. The server
  `instructions` tell the client to treat it as data; flagged passages are excluded from
  answers by the API itself ([ADR 0008](adr/0008-treat-retrieved-content-as-untrusted.md)).
