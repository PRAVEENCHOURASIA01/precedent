//! Error-signature fingerprinting for log lines and stack traces.
//!
//! Two occurrences of the same failure rarely share a literal string: request IDs, IP addresses,
//! timestamps, durations and file paths differ every time. This module turns error-like lines
//! into *templates* by masking those variable parts, then hashes each template into a short,
//! stable fingerprint. Matching fingerprints is how Precedent finds "the same error" across
//! incidents, hosts and log formats.
//!
//! ```text
//! 2024-03-02T10:15:01Z ERROR pool: connection refused to 10.0.3.17:5432 after 3012ms
//!   -> template:    "error pool: connection refused to <ip> after <num>"
//!   -> fingerprint: "0d9c2b6f8e1a4c37"   (first 16 hex chars of SHA-256)
//! ```
//!
//! The masking rules are applied in a fixed order and mirrored exactly by the pure-Python
//! reference implementation used for parity tests and benchmarks.

use std::collections::HashMap;
use std::fmt::Write as _;
use std::sync::LazyLock;

use regex::Regex;
use sha2::{Digest, Sha256};

/// Maximum characters kept in a template.
pub const MAX_TEMPLATE_CHARS: usize = 240;

/// Minimum characters for a template to be considered a useful signature.
pub const MIN_TEMPLATE_CHARS: usize = 12;

/// A normalised error signature.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Signature {
    /// The masked, lower-cased line.
    pub template: String,
    /// First 16 hex characters of the SHA-256 of `template`.
    pub fingerprint: String,
    /// Number of lines in the input that produced this template.
    pub count: usize,
    /// 1-based line number of the first occurrence.
    pub first_line: usize,
}

static ERROR_LINE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(
        r"(?i)(?:\w*(?:error|exception)s?\b|\b(?:fatal|panic|panicked|traceback|failed|failure|timeout|timed out|refused|denied|unavailable|unreachable|oom|out of memory|killed|crash|crashed|deadlock|segfault|5\d\d)\b)",
    )
    .expect("valid error regex")
});

/// Masking rules, applied in order. Order matters: URLs before IPs and paths, paths before hex
/// identifiers, timestamps before plain numbers, and so on.
static MASKS: LazyLock<Vec<(Regex, &'static str)>> = LazyLock::new(|| {
    [
        (
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
            "<uuid>",
        ),
        (
            r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
            "<ts>",
        ),
        (r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b", "<ts>"),
        (r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://\S+", "<url>"),
        (r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "<ip>"),
        (r"(?:/[\w.\-]+){2,}/?", "<path>"),
        (r"\b0x[0-9a-fA-F]+\b", "<hex>"),
        (r"\b[0-9a-fA-F]{10,}\b", "<hex>"),
        (r#""[^"]*""#, "\"<str>\""),
        (r"'[^']*'", "'<str>'"),
        (r"\b\d+(?:\.\d+)?(?:ms|s|m|h|kb|mb|gb|b)?\b", "<num>"),
        (r"\[?<ts>\]?", ""),
    ]
    .into_iter()
    .map(|(pattern, replacement)| (Regex::new(pattern).expect("valid mask regex"), replacement))
    .collect()
});

/// Templates that match the error heuristic but carry no information about the failure.
const GENERIC_TEMPLATES: &[&str] = &[
    "traceback (most recent call last):",
    "the above exception was the direct cause of the following exception:",
    "during handling of the above exception, another exception occurred:",
];

/// Returns `true` if `line` looks like it describes an error.
#[must_use]
pub fn is_error_line(line: &str) -> bool {
    ERROR_LINE.is_match(line)
}

/// Normalises a single line into a template by masking variable tokens.
#[must_use]
pub fn template(line: &str) -> String {
    let mut masked = line.to_owned();
    for (regex, replacement) in MASKS.iter() {
        if regex.is_match(&masked) {
            masked = regex.replace_all(&masked, *replacement).into_owned();
        }
    }
    let collapsed = masked.split_whitespace().collect::<Vec<_>>().join(" ");
    let lower = collapsed.to_lowercase();
    lower.chars().take(MAX_TEMPLATE_CHARS).collect()
}

/// Computes the 16-hex-character fingerprint of a template.
#[must_use]
pub fn fingerprint(template: &str) -> String {
    let digest = Sha256::digest(template.as_bytes());
    let mut out = String::with_capacity(16);
    for byte in &digest[..8] {
        // Writing to a String cannot fail.
        let _ = write!(out, "{byte:02x}");
    }
    out
}

/// Extracts up to `max_signatures` distinct error signatures from `text`, in order of first
/// appearance, with occurrence counts.
#[must_use]
pub fn extract_signatures(text: &str, max_signatures: usize) -> Vec<Signature> {
    let mut order: Vec<String> = Vec::new();
    let mut found: HashMap<String, Signature> = HashMap::new();

    for (index, raw_line) in text.split('\n').enumerate() {
        let line = raw_line.strip_suffix('\r').unwrap_or(raw_line);
        if !is_error_line(line) {
            continue;
        }
        let tpl = template(line);
        if tpl.chars().count() < MIN_TEMPLATE_CHARS || GENERIC_TEMPLATES.contains(&tpl.as_str()) {
            continue;
        }
        if let Some(existing) = found.get_mut(&tpl) {
            existing.count += 1;
            continue;
        }
        if order.len() >= max_signatures {
            continue;
        }
        order.push(tpl.clone());
        let fp = fingerprint(&tpl);
        found.insert(
            tpl.clone(),
            Signature {
                template: tpl,
                fingerprint: fp,
                count: 1,
                first_line: index + 1,
            },
        );
    }

    order
        .into_iter()
        .filter_map(|tpl| found.remove(&tpl))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn masks_variable_tokens() {
        let line = "2024-03-02T10:15:01.123Z ERROR pool: connection refused to 10.0.3.17:5432 after 3012ms (req 9f1c2d3e-0a1b-4c5d-8e9f-001122334455)";
        assert_eq!(
            template(line),
            "error pool: connection refused to <ip> after <num> (req <uuid>)"
        );
    }

    #[test]
    fn same_failure_same_fingerprint() {
        let a = extract_signatures(
            "[2024-01-01 00:00:01] ERROR connection refused to 10.0.3.17:5432 after 3012ms",
            8,
        );
        let b = extract_signatures(
            "2024-06-09T22:10:44Z ERROR connection refused to 10.9.0.2:5432 after 87ms",
            8,
        );
        assert_eq!(a.len(), 1);
        assert_eq!(a[0].fingerprint, b[0].fingerprint);
        assert_eq!(a[0].fingerprint.len(), 16);
    }

    #[test]
    fn masks_paths_urls_hex_and_strings() {
        assert_eq!(
            template("FATAL could not open /var/lib/postgresql/data/pg_wal/000000010000 at 0x7ffd"),
            "fatal could not open <path> at <hex>"
        );
        assert_eq!(
            template("Request to https://api.example.com/v1/pay?id=7 failed: 'card_declined'"),
            "request to <url> failed: '<str>'"
        );
    }

    #[test]
    fn skips_non_error_and_generic_lines() {
        let log = "INFO started\nTraceback (most recent call last):\n  ok\nValueError: invalid literal for int() with base 10: 'abc'";
        let sigs = extract_signatures(log, 8);
        assert_eq!(sigs.len(), 1);
        assert_eq!(sigs[0].first_line, 4);
        assert_eq!(
            sigs[0].template,
            "valueerror: invalid literal for int() with base <num>: '<str>'"
        );
    }

    #[test]
    fn counts_repeats_and_caps_output() {
        let log = "ERROR timeout after 5s calling ledger\nERROR timeout after 9s calling ledger\nERROR disk full on volume data-1\nERROR oom killed worker 3";
        let sigs = extract_signatures(log, 2);
        assert_eq!(sigs.len(), 2);
        assert_eq!(sigs[0].count, 2);
        assert_eq!(sigs[1].template, "error disk full on volume data-<num>");
    }

    #[test]
    fn http_5xx_counts_as_error() {
        assert!(is_error_line("upstream returned 503 for GET /checkout"));
        assert!(!is_error_line("upstream returned 200 for GET /checkout"));
    }
}
