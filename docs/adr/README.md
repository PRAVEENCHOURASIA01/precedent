# Architecture decision records

Each record captures one decision, the context that forced it and its consequences, in the
format described by Michael Nygard. Records are immutable once accepted; a later record may
supersede an earlier one.

| # | Decision | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-python-service-with-rust-kernels.md) | Python service with Rust kernels via PyO3 | Accepted |
| [0003](0003-postgres-and-pgvector-as-the-only-datastore.md) | Postgres + pgvector as the only system of record | Accepted |
| [0004](0004-hybrid-retrieval-with-error-signatures.md) | Hybrid retrieval with an error-signature channel | Accepted |
| [0005](0005-mcp-server-as-a-thin-api-client.md) | MCP server as a thin client of the REST API | Accepted |
| [0006](0006-offline-provider.md) | A deterministic offline provider | Accepted |
| [0007](0007-fixed-embedding-dimension.md) | A fixed embedding dimension of 1536 | Accepted |
| [0008](0008-treat-retrieved-content-as-untrusted.md) | Treat retrieved content as untrusted | Accepted |
| [0009](0009-arq-for-background-ingestion.md) | arq on Redis for background ingestion | Accepted |
