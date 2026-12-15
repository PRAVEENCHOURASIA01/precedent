//! Okapi BM25 scoring over a candidate set.
//!
//! Precedent's first retrieval stage fuses dense, full-text and signature candidates; this kernel
//! re-scores that fused set with BM25 so exact term matches (service names, error codes,
//! configuration keys) are rewarded consistently with the rest of the lexical pipeline. IDF is
//! computed over the candidate set, which is the standard "local BM25" reranking formulation.

use std::collections::HashMap;

use crate::tokenize::tokenize;

/// BM25 parameters.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Bm25Params {
    /// Term-frequency saturation.
    pub k1: f64,
    /// Length normalisation strength (0 = none, 1 = full).
    pub b: f64,
}

impl Default for Bm25Params {
    fn default() -> Self {
        Self { k1: 1.2, b: 0.75 }
    }
}

/// Scores every document in `docs` against `query`. Returns one score per document, in order.
#[must_use]
pub fn bm25_scores<S: AsRef<str>>(query: &str, docs: &[S], params: Bm25Params) -> Vec<f64> {
    // Unique query terms, in first-seen order, mapped to a dense index.
    let mut terms: Vec<String> = Vec::new();
    let mut term_index: HashMap<String, usize> = HashMap::new();
    for term in tokenize(query) {
        if !term_index.contains_key(&term) {
            term_index.insert(term.clone(), terms.len());
            terms.push(term);
        }
    }
    if docs.is_empty() {
        return Vec::new();
    }
    if terms.is_empty() {
        return vec![0.0; docs.len()];
    }

    // Term frequencies as a dense `docs x terms` matrix.
    let width = terms.len();
    let mut tf = vec![0_u32; docs.len() * width];
    let mut lengths: Vec<f64> = Vec::with_capacity(docs.len());
    let mut df = vec![0_u32; width];
    for (row, doc) in docs.iter().enumerate() {
        let tokens = tokenize(doc.as_ref());
        lengths.push(tokens.len() as f64);
        let counts = &mut tf[row * width..(row + 1) * width];
        for token in &tokens {
            if let Some(&column) = term_index.get(token.as_str()) {
                counts[column] += 1;
            }
        }
        for (column, &count) in counts.iter().enumerate() {
            if count > 0 {
                df[column] += 1;
            }
        }
    }

    let n = docs.len() as f64;
    let avgdl = {
        let mean = lengths.iter().sum::<f64>() / n;
        if mean > 0.0 { mean } else { 1.0 }
    };
    let idf: Vec<f64> = df
        .iter()
        .map(|&df| {
            let df = f64::from(df);
            (1.0 + (n - df + 0.5) / (df + 0.5)).ln()
        })
        .collect();

    tf.chunks_exact(width)
        .zip(&lengths)
        .map(|(counts, &dl)| {
            let norm = params.k1 * (1.0 - params.b + params.b * dl / avgdl);
            counts
                .iter()
                .zip(&idf)
                .filter(|(count, _)| **count > 0)
                .map(|(&count, &idf)| {
                    let f = f64::from(count);
                    idf * f * (params.k1 + 1.0) / (f + norm)
                })
                .sum()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranks_matching_documents_higher() {
        let docs = [
            "restart the ledger service after a deploy",
            "ledger database replication lag runbook ledger",
            "edge proxy certificate rotation",
        ];
        let scores = bm25_scores("ledger replication lag", &docs, Bm25Params::default());
        assert!(scores[1] > scores[0]);
        assert!(scores[0] > scores[2]);
        assert_eq!(scores[2], 0.0);
    }

    #[test]
    fn empty_inputs() {
        let empty: [&str; 0] = [];
        assert!(bm25_scores("anything", &empty, Bm25Params::default()).is_empty());
        assert_eq!(
            bm25_scores("the of", &["doc"], Bm25Params::default()),
            vec![0.0]
        );
    }

    #[test]
    fn repeated_query_terms_count_once() {
        let docs = ["timeout calling ledger", "nothing relevant here"];
        let once = bm25_scores("timeout", &docs, Bm25Params::default());
        let twice = bm25_scores("timeout timeout", &docs, Bm25Params::default());
        assert_eq!(once, twice);
    }
}
