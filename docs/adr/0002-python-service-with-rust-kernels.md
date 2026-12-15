# 2. Python service with Rust kernels via PyO3

* Status: Accepted
* Date: 2026-12-16

## Context

The service layer is I/O-bound: HTTP, Postgres, Redis and the OpenAI API. Python has the best
ecosystem for that work (FastAPI, SQLAlchemy, the official MCP and OpenAI SDKs). Ingestion,
however, is CPU-bound: documents and log excerpts are chunked, scanned line by line for error
signatures and, with the offline provider, embedded by feature hashing. In pure Python these
kernels dominate ingestion time and hold the GIL, which serialises worker threads.

Options considered:

1. **Pure Python.** Simplest; measured to be one to two orders of magnitude slower on the kernels
   (see the benchmark table in the README).
2. **A separate Rust microservice over gRPC.** Language isolation, but adds a network hop per
   document, a second deployable, service discovery and a protobuf contract for what are pure
   functions.
3. **A Rust extension module (PyO3 + maturin).** Native speed, one deployable, no network hop.

## Decision

Option 3. `crates/precedent-core` is a pure Rust library with no Python dependency, tested and
benchmarked with Cargo. `crates/precedent-py` is a thin binding crate that builds the
`precedent._core` extension (abi3, Python ≥ 3.12). Every binding copies its input into Rust-owned
memory and releases the GIL. A pure-Python reference implementation in `benchmarks/reference.py`
is kept for parity tests and for the published benchmark.

## Consequences

* Building from source needs a Rust toolchain; Docker images and CI install one, and wheels can be
  published so end users don't.
* The Rust/Python boundary is narrow (seven functions, two value types), so the stub file
  `_core.pyi` is easy to keep accurate.
* Parity tests fail if the reference and the kernel diverge, so the benchmark compares like with
  like.
