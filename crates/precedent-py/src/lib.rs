//! Python bindings for `precedent-core`, importable as `precedent._core`.
//!
//! Every entry point copies its inputs into Rust-owned memory and then releases the GIL for the
//! actual work, so ingestion workers can process documents on multiple threads in parallel.

// PyO3 converts Python arguments into owned Rust values; taking them by value is the idiom and
// lets the GIL be released without borrowing from Python objects.
#![allow(clippy::needless_pass_by_value)]

use precedent_core as core;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// A chunk of a source document.
#[pyclass(module = "precedent._core", name = "Chunk", frozen, get_all)]
#[derive(Debug, Clone)]
struct PyChunk {
    text: String,
    heading_path: Vec<String>,
    start_line: usize,
    end_line: usize,
    token_estimate: usize,
}

#[pymethods]
impl PyChunk {
    fn __repr__(&self) -> String {
        format!(
            "Chunk(lines={}-{}, tokens={}, heading_path={:?})",
            self.start_line, self.end_line, self.token_estimate, self.heading_path
        )
    }
}

impl From<core::Chunk> for PyChunk {
    fn from(chunk: core::Chunk) -> Self {
        Self {
            text: chunk.text,
            heading_path: chunk.heading_path,
            start_line: chunk.start_line,
            end_line: chunk.end_line,
            token_estimate: chunk.token_estimate,
        }
    }
}

/// A normalised error signature.
#[pyclass(module = "precedent._core", name = "Signature", frozen, get_all)]
#[derive(Debug, Clone)]
struct PySignature {
    template: String,
    fingerprint: String,
    count: usize,
    first_line: usize,
}

#[pymethods]
impl PySignature {
    fn __repr__(&self) -> String {
        format!(
            "Signature(fingerprint={:?}, count={}, template={:?})",
            self.fingerprint, self.count, self.template
        )
    }
}

impl From<core::Signature> for PySignature {
    fn from(sig: core::Signature) -> Self {
        Self {
            template: sig.template,
            fingerprint: sig.fingerprint,
            count: sig.count,
            first_line: sig.first_line,
        }
    }
}

/// Split text into lower-cased lexical tokens.
#[pyfunction]
fn tokenize(py: Python<'_>, text: String) -> Vec<String> {
    py.detach(|| core::tokenize(&text))
}

/// Estimate the number of LLM tokens in text (ceil(chars / 4)).
#[pyfunction]
fn estimate_tokens(text: &str) -> usize {
    core::estimate_tokens(text)
}

/// Split Markdown or plain text into structure-aware chunks.
#[pyfunction]
#[pyo3(signature = (text, max_tokens = 350, overlap_tokens = 40))]
fn chunk_markdown(
    py: Python<'_>,
    text: String,
    max_tokens: usize,
    overlap_tokens: usize,
) -> PyResult<Vec<PyChunk>> {
    if max_tokens == 0 {
        return Err(PyValueError::new_err("max_tokens must be positive"));
    }
    let config = core::ChunkerConfig {
        max_tokens,
        overlap_tokens,
    };
    let chunks = py.detach(|| core::chunk_markdown(&text, &config));
    Ok(chunks.into_iter().map(PyChunk::from).collect())
}

/// Extract distinct error signatures from log or stack-trace text.
#[pyfunction]
#[pyo3(signature = (text, max_signatures = 32))]
fn extract_signatures(py: Python<'_>, text: String, max_signatures: usize) -> Vec<PySignature> {
    py.detach(|| core::extract_signatures(&text, max_signatures))
        .into_iter()
        .map(PySignature::from)
        .collect()
}

/// Normalise one line into its error-signature template.
#[pyfunction]
fn signature_template(text: &str) -> String {
    core::fingerprint::template(text)
}

/// Embed each text into a unit vector with the signed hashing trick.
#[pyfunction]
#[pyo3(signature = (texts, dim = 1536))]
fn hash_embed(py: Python<'_>, texts: Vec<String>, dim: usize) -> PyResult<Vec<Vec<f64>>> {
    if dim == 0 {
        return Err(PyValueError::new_err("dim must be positive"));
    }
    Ok(py.detach(|| texts.iter().map(|t| core::hash_embed(t, dim)).collect()))
}

/// Score documents against a query with Okapi BM25 (IDF over the given documents).
#[pyfunction]
#[pyo3(signature = (query, docs, k1 = 1.2, b = 0.75))]
fn bm25_scores(
    py: Python<'_>,
    query: String,
    docs: Vec<String>,
    k1: f64,
    b: f64,
) -> PyResult<Vec<f64>> {
    if k1 < 0.0 || !(0.0..=1.0).contains(&b) {
        return Err(PyValueError::new_err("require k1 >= 0 and 0 <= b <= 1"));
    }
    let params = core::Bm25Params { k1, b };
    Ok(py.detach(|| core::bm25_scores(&query, &docs, params)))
}

#[pymodule]
fn _core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_class::<PyChunk>()?;
    m.add_class::<PySignature>()?;
    m.add_function(wrap_pyfunction!(tokenize, m)?)?;
    m.add_function(wrap_pyfunction!(estimate_tokens, m)?)?;
    m.add_function(wrap_pyfunction!(chunk_markdown, m)?)?;
    m.add_function(wrap_pyfunction!(extract_signatures, m)?)?;
    m.add_function(wrap_pyfunction!(signature_template, m)?)?;
    m.add_function(wrap_pyfunction!(hash_embed, m)?)?;
    m.add_function(wrap_pyfunction!(bm25_scores, m)?)?;
    Ok(())
}
