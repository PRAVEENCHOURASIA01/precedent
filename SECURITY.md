# Security policy

## Supported versions

Security fixes are released for the latest minor version. Before 1.0, that means the most
recent `0.x` release.

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's
[private vulnerability reporting](https://github.com/PRAVEENCHOURASIA01/precedent/security/advisories/new)
(Security tab → *Report a vulnerability*). Do not open a public issue.

Include what you found, how to reproduce it and the impact you expect. We aim to acknowledge
reports within three working days, to agree on a fix and a disclosure date with you, and to
credit you in the advisory unless you prefer otherwise.

## Scope

In scope: the API, worker, MCP server, CLI, Rust extension, container image and the default
configuration in this repository. Particularly interesting:

- Authentication or scope bypass, or access across workspaces.
- Prompt injection that makes answers follow instructions from indexed content, or leaks the
  system prompt or other workspaces' data.
- Denial of service through small requests (for example pathological inputs to the Rust
  kernels).
- Secrets in logs, errors or the image.

Out of scope: findings that require the development defaults in production (the service
refuses to start with them when `PRECEDENT_ENV=production`), and issues in dependencies
without a demonstrated impact on Precedent (report those upstream; Dependabot and the weekly
security workflow track them here).

## Security model in brief

- API keys are random 32-byte secrets with a `pk_` prefix, shown once and stored only as
  SHA-256 hashes. Every key belongs to one workspace, every query is scoped to it, and scopes
  (`read`, `write`, `admin`) gate each endpoint.
- Requests are rate limited per key and size limited per request and per document; inputs are
  validated with Pydantic before reaching services.
- Retrieved content is treated as untrusted (ADR 0008): chunks that look like prompt injection
  are quarantined from answer prompts, sources are escaped and fenced in the prompt, and
  citations are validated against the sources actually provided.
- The MCP server exposes read-only tools unless writes are explicitly enabled, and acts with
  the permissions of an ordinary API key.
- The container runs as an unprivileged user; CI scans dependencies (pip-audit, cargo audit),
  the repository and the image (Trivy) for vulnerabilities and committed secrets.
