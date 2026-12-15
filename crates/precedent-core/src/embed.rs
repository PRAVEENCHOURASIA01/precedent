//! Feature-hashed text embeddings.
//!
//! These embeddings power the offline provider: a deterministic, dependency-free stand-in for a
//! neural embedding model, used so the service runs, tests and evaluates without network access
//! or an API key. They are also a reasonable lexical baseline for evaluation.
//!
//! Features are unigrams and adjacent-word bigrams from [`crate::tokenize::tokenize`], weighted by
//! sublinear term frequency (`1 + ln tf`) and projected into `dim` buckets with the signed
//! hashing trick (FNV-1a 64-bit; the top bit chooses the sign). The result is L2-normalised, so
//! the dot product of two embeddings is their cosine similarity.

use std::collections::HashMap;

use crate::tokenize::tokenize;

const FNV_OFFSET: u64 = 0xcbf2_9ce4_8422_2325;
const FNV_PRIME: u64 = 0x0000_0100_0000_01b3;

/// 64-bit FNV-1a hash of `bytes`.
#[must_use]
pub fn fnv1a64(bytes: &[u8]) -> u64 {
    let mut hash = FNV_OFFSET;
    for &byte in bytes {
        hash ^= u64::from(byte);
        hash = hash.wrapping_mul(FNV_PRIME);
    }
    hash
}

/// Embeds `text` into a unit vector of length `dim` (all zeros if `text` has no tokens).
///
/// # Panics
///
/// Panics if `dim` is zero.
#[must_use]
pub fn hash_embed(text: &str, dim: usize) -> Vec<f64> {
    assert!(dim > 0, "embedding dimension must be positive");
    let tokens = tokenize(text);

    // Count features in first-seen order so accumulation order is deterministic.
    let mut order: Vec<String> = Vec::new();
    let mut counts: HashMap<String, u32> = HashMap::new();
    let mut push = |feature: String| {
        let entry = counts.entry(feature.clone()).or_insert(0);
        if *entry == 0 {
            order.push(feature);
        }
        *entry += 1;
    };
    for (i, token) in tokens.iter().enumerate() {
        push(token.clone());
        if let Some(next) = tokens.get(i + 1) {
            push(format!("{token} {next}"));
        }
    }

    let mut vector = vec![0.0_f64; dim];
    let dim_u64 = dim as u64;
    for feature in &order {
        let tf = f64::from(counts[feature]);
        let weight = 1.0 + tf.ln();
        let hash = fnv1a64(feature.as_bytes());
        // `hash % dim_u64 < dim`, so the conversion back to usize is lossless.
        #[allow(clippy::cast_possible_truncation)]
        let index = (hash % dim_u64) as usize;
        let sign = if hash >> 63 == 1 { -1.0 } else { 1.0 };
        vector[index] += sign * weight;
    }

    let norm = vector.iter().map(|v| v * v).sum::<f64>().sqrt();
    if norm > 0.0 {
        for value in &mut vector {
            *value /= norm;
        }
    }
    vector
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cosine(a: &[f64], b: &[f64]) -> f64 {
        a.iter().zip(b).map(|(x, y)| x * y).sum()
    }

    #[test]
    fn fnv_matches_reference_values() {
        assert_eq!(fnv1a64(b""), 0xcbf2_9ce4_8422_2325);
        assert_eq!(fnv1a64(b"a"), 0xaf63_dc4c_8601_ec8c);
    }

    #[test]
    fn embeddings_are_unit_length_and_deterministic() {
        let a = hash_embed("database connection pool exhausted", 256);
        let b = hash_embed("database connection pool exhausted", 256);
        assert_eq!(a, b);
        let norm: f64 = a.iter().map(|v| v * v).sum::<f64>().sqrt();
        assert!((norm - 1.0).abs() < 1e-12);
    }

    #[test]
    fn similar_texts_are_closer_than_unrelated_ones() {
        let q = hash_embed("postgres connection pool exhausted", 512);
        let near = hash_embed(
            "the connection pool to postgres was exhausted during peak",
            512,
        );
        let far = hash_embed("rotate the TLS certificate on the edge proxy", 512);
        assert!(cosine(&q, &near) > cosine(&q, &far));
    }

    #[test]
    fn empty_text_is_zero_vector() {
        assert!(hash_embed("the a of", 8).iter().all(|v| *v == 0.0));
    }
}
