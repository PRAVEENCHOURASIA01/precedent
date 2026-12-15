//! # precedent-core
//!
//! CPU-bound text kernels used on Precedent's ingestion and retrieval paths:
//!
//! * [`chunker`]: structure-aware Markdown chunking with heading paths and overlap.
//! * [`fingerprint`]: error-signature extraction for logs and stack traces.
//! * [`embed`]: deterministic feature-hashed embeddings (offline provider).
//! * [`bm25`]: Okapi BM25 scoring for reranking.
//! * [`tokenize`]: the shared tokeniser.
//!
//! The crate is pure Rust with no Python dependency; `precedent-py` exposes it to Python.
#![forbid(unsafe_code)]

pub mod bm25;
pub mod chunker;
pub mod embed;
pub mod fingerprint;
pub mod tokenize;

pub use bm25::{Bm25Params, bm25_scores};
pub use chunker::{Chunk, ChunkerConfig, chunk_markdown};
pub use embed::hash_embed;
pub use fingerprint::{Signature, extract_signatures};
pub use tokenize::{estimate_tokens, tokenize};
