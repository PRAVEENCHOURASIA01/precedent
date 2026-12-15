//! Okapi BM25 scoring over a candidate set.
//!
//! Precedent's first retrieval stage fuses dense, full-text and signature candidates; this kernel
//! re-scores that fused set with BM25 so exact term matches (service names, error codes,
//! configuration keys) are rewarded consistently with the rest of the lexical pipeline. IDF is
//! computed over the candidate set, which is the standard "local BM25" reranking formulation.

use std::collections::{HashMap, HashSet};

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
    let mut seen = HashSet::new();
    let terms: Vec<String> = tokenize(query)
        .into_iter()
        .filter(|t| seen.insert(t.clone()))
        .collect();
    if docs.is_empty() {
        return Vec::new();
    }
    if terms.is_empty() {
        return vec![0.0; docs.len()];
    }

    let term_set: HashSet<&str> = terms.iter().map(String::as_str).collect();
    let mut term_freqs: Vec<HashMap<String, u32>> = Vec::with_capacity(docs.len());
    let mut lengths: Vec<f64> = Vec::with_capacity(docs.len());
    for doc in docs {
        let tokens = tokenize(doc.as_ref());
        lengths.push(tokens.len() as f64);
        let mut tf: HashMap<String, u32> = HashMap::new();
        for token in tokens {
            if term_set.contains(token.as_str()) {
                *tf.entry(token).or_insert(0) += 1;
            }
        }
        term_freqs.push(tf);
    }

    let n = docs.len() as f64;
    let avgdl = {
        let mean = lengths.iter().sum::<f64>() / n;
        if mean > 0.0 { mean } else { 1.0 }
    };
    let idf: Vec<f64> = terms
        .iter()
        .map(|term| {
            let df = term_freqs.iter().filter(|tf| tf.contains_key(term)).count() as f64;
            (1.0 + (n - df + 0.5) / (df + 0.5)).ln()
        })
        .collect();

    term_freqs
        .iter()
        .zip(&lengths)
        .map(|(tf, &dl)| {
            terms
                .iter()
                .zip(&idf)
                .map(|(term, &idf)| {
                    let f = f64::from(tf.get(term).copied().unwrap_or(0));
                    if f == 0.0 {
                        return 0.0;
                    }
                    let norm = params.k1 * (1.0 - params.b + params.b * dl / avgdl);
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
