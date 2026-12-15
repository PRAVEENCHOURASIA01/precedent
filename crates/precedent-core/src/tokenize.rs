//! Tokenisation shared by the lexical kernels (BM25, hashed embeddings).
//!
//! The rules are intentionally simple and fully specified so that the pure-Python reference
//! implementation in `benchmarks/reference.py` produces identical output:
//!
//! 1. Split on every character that is not alphanumeric (Unicode-aware).
//! 2. Lower-case each piece.
//! 3. Drop pieces shorter than two characters and English stop words.

use std::collections::HashSet;
use std::sync::LazyLock;

/// English stop words removed before lexical scoring. Kept short on purpose: operational text is
/// dense with meaningful short words ("db", "io", "ok"), so only true function words are removed.
pub const STOPWORDS: &[&str] = &[
    "a", "about", "after", "all", "also", "an", "and", "any", "are", "as", "at", "be", "been",
    "before", "but", "by", "can", "could", "did", "do", "does", "for", "from", "had", "has",
    "have", "how", "if", "in", "into", "is", "it", "its", "of", "on", "or", "our", "should", "so",
    "than", "that", "the", "their", "then", "there", "these", "this", "those", "to", "us", "was",
    "we", "were", "what", "when", "where", "which", "while", "who", "why", "will", "with", "would",
    "you", "your",
];

static STOPWORD_SET: LazyLock<HashSet<&'static str>> =
    LazyLock::new(|| STOPWORDS.iter().copied().collect());

/// Returns `true` if `word` (already lower-cased) is a stop word.
#[must_use]
pub fn is_stopword(word: &str) -> bool {
    STOPWORD_SET.contains(word)
}

/// Splits `text` into lower-cased lexical tokens.
#[must_use]
pub fn tokenize(text: &str) -> Vec<String> {
    let mut tokens = Vec::new();
    for piece in text.split(|c: char| !c.is_alphanumeric()) {
        if piece.is_empty() {
            continue;
        }
        let lower = piece.to_lowercase();
        if lower.chars().count() < 2 || is_stopword(&lower) {
            continue;
        }
        tokens.push(lower);
    }
    tokens
}

/// Estimates the number of LLM tokens in `text` using the common four-characters-per-token rule.
///
/// It is a deliberate approximation: exact BPE counts depend on the model, and the estimate is
/// only used for chunk sizing and context budgeting, where a stable, model-independent measure
/// matters more than precision.
#[must_use]
pub fn estimate_tokens(text: &str) -> usize {
    estimate_tokens_from_chars(text.chars().count())
}

/// Token estimate for a known character count (ceil(chars / 4)).
#[must_use]
pub const fn estimate_tokens_from_chars(chars: usize) -> usize {
    chars.div_ceil(4)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splits_on_punctuation_and_lowercases() {
        assert_eq!(
            tokenize("Connection REFUSED to db-primary:5432"),
            vec!["connection", "refused", "db", "primary", "5432"]
        );
    }

    #[test]
    fn drops_stopwords_and_single_characters() {
        assert_eq!(
            tokenize("What is the fix for a 5 x OOM?"),
            vec!["fix", "oom"]
        );
    }

    #[test]
    fn handles_unicode_letters() {
        assert_eq!(tokenize("Café déjà-vu"), vec!["café", "déjà", "vu"]);
    }

    #[test]
    fn underscores_split_tokens() {
        assert_eq!(tokenize("max_connections"), vec!["max", "connections"]);
    }

    #[test]
    fn estimates_tokens_by_characters() {
        assert_eq!(estimate_tokens(""), 0);
        assert_eq!(estimate_tokens("abcd"), 1);
        assert_eq!(estimate_tokens("abcde"), 2);
        assert_eq!(estimate_tokens("ééééé"), 2);
    }
}
