//! Structure-aware chunking for Markdown and plain text.
//!
//! The chunker keeps the parts of a document that belong together in the same chunk:
//!
//! * A chunk never spans two sections (ATX headings start a new section).
//! * Fenced code blocks are kept whole unless they alone exceed the budget.
//! * Paragraphs are packed greedily up to `max_tokens`.
//! * Consecutive chunks of the same section overlap by up to `overlap_tokens` worth of trailing
//!   paragraphs, so a fact split across a boundary is still retrievable.
//! * A section that contains nothing but its heading is merged into the next section rather than
//!   emitted as a useless one-line chunk.
//!
//! Every chunk records its heading path (`["Runbook", "Mitigation"]`) and source line range, which
//! the service uses for contextual embeddings and for citations.
//!
//! The algorithm is mirrored line for line by `benchmarks/reference.py`; the parity tests in
//! `tests/unit/test_native_parity.py` keep the two implementations in lock-step.

use crate::tokenize::{estimate_tokens, estimate_tokens_from_chars};

/// Chunking parameters.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ChunkerConfig {
    /// Upper bound for a chunk's estimated token count.
    pub max_tokens: usize,
    /// Upper bound for the overlap carried from one chunk into the next.
    pub overlap_tokens: usize,
}

impl Default for ChunkerConfig {
    fn default() -> Self {
        Self {
            max_tokens: 350,
            overlap_tokens: 40,
        }
    }
}

/// A chunk of a source document.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Chunk {
    /// Chunk text: the original blocks joined by blank lines.
    pub text: String,
    /// Titles of the enclosing headings, outermost first.
    pub heading_path: Vec<String>,
    /// First source line (1-based, inclusive).
    pub start_line: usize,
    /// Last source line (1-based, inclusive).
    pub end_line: usize,
    /// Estimated token count of `text`.
    pub token_estimate: usize,
}

#[derive(Debug, Clone)]
struct Block {
    text: String,
    chars: usize,
    section: usize,
    start_line: usize,
    end_line: usize,
    is_heading: bool,
}

impl Block {
    fn new(lines: &[&str], section: usize, start_line: usize, is_heading: bool) -> Self {
        let text = lines.join("\n");
        let chars = text.chars().count();
        Self {
            text,
            chars,
            section,
            start_line,
            end_line: start_line + lines.len() - 1,
            is_heading,
        }
    }
}

/// Parses an ATX heading (`## Title`) and returns its level and title.
fn parse_heading(line: &str) -> Option<(usize, String)> {
    let trimmed = line.trim_start();
    let level = trimmed.chars().take_while(|&c| c == '#').count();
    if level == 0 || level > 6 {
        return None;
    }
    let rest = &trimmed[level..];
    if !rest.is_empty() && !rest.starts_with(' ') && !rest.starts_with('\t') {
        return None;
    }
    let title = rest.trim().trim_end_matches('#').trim().to_owned();
    Some((level, title))
}

/// Returns the fence marker (```` ``` ```` or `~~~`) if `line` opens or closes a fenced block.
fn fence_marker(line: &str) -> Option<&'static str> {
    let trimmed = line.trim_start();
    if trimmed.starts_with("```") {
        Some("```")
    } else if trimmed.starts_with("~~~") {
        Some("~~~")
    } else {
        None
    }
}

struct Parsed {
    blocks: Vec<Block>,
    section_paths: Vec<Vec<String>>,
}

fn parse_blocks(text: &str) -> Parsed {
    let lines: Vec<&str> = text
        .split('\n')
        .map(|line| line.strip_suffix('\r').unwrap_or(line))
        .collect();

    let mut blocks = Vec::new();
    let mut section_paths: Vec<Vec<String>> = vec![Vec::new()];
    let mut heading_stack: Vec<(usize, String)> = Vec::new();
    let mut section = 0usize;
    let mut current: Vec<&str> = Vec::new();
    let mut current_start = 0usize;
    let mut fence: Option<&'static str> = None;

    let flush = |current: &mut Vec<&str>, start: usize, section: usize, blocks: &mut Vec<Block>| {
        if !current.is_empty() {
            blocks.push(Block::new(current, section, start, false));
            current.clear();
        }
    };

    for (index, &line) in lines.iter().enumerate() {
        let line_no = index + 1;

        if let Some(marker) = fence {
            current.push(line);
            if fence_marker(line) == Some(marker) {
                fence = None;
                flush(&mut current, current_start, section, &mut blocks);
            }
            continue;
        }

        if let Some(marker) = fence_marker(line) {
            flush(&mut current, current_start, section, &mut blocks);
            fence = Some(marker);
            current_start = line_no;
            current.push(line);
            continue;
        }

        if let Some((level, title)) = parse_heading(line) {
            flush(&mut current, current_start, section, &mut blocks);
            while heading_stack.last().is_some_and(|(l, _)| *l >= level) {
                heading_stack.pop();
            }
            heading_stack.push((level, title));
            section += 1;
            section_paths.push(heading_stack.iter().map(|(_, t)| t.clone()).collect());
            blocks.push(Block::new(&[line], section, line_no, true));
            continue;
        }

        if line.trim().is_empty() {
            flush(&mut current, current_start, section, &mut blocks);
            continue;
        }

        if current.is_empty() {
            current_start = line_no;
        }
        current.push(line);
    }
    flush(&mut current, current_start, section, &mut blocks);

    Parsed {
        blocks,
        section_paths,
    }
}

/// Splits a single over-long line into pieces of at most `max_chars` characters, preferring to
/// break at the last space in the second half of each window.
fn split_long_line(line: &str, max_chars: usize) -> Vec<String> {
    let chars: Vec<char> = line.chars().collect();
    let mut pieces = Vec::new();
    let mut start = 0;
    while start < chars.len() {
        let hard_end = (start + max_chars).min(chars.len());
        let mut end = hard_end;
        if hard_end < chars.len() {
            let window = &chars[start..hard_end];
            if let Some(space) = window.iter().rposition(|&c| c == ' ') {
                if space >= max_chars / 2 {
                    end = start + space + 1;
                }
            }
        }
        pieces.push(chars[start..end].iter().collect());
        start = end;
    }
    pieces
}

/// Splits blocks larger than the budget into line-packed pieces.
fn split_oversized(blocks: Vec<Block>, max_tokens: usize) -> Vec<Block> {
    let max_chars = max_tokens * 4;
    let mut out = Vec::with_capacity(blocks.len());
    for block in blocks {
        if estimate_tokens_from_chars(block.chars) <= max_tokens {
            out.push(block);
            continue;
        }
        // Expand into (line number, text) units, breaking very long lines first.
        let mut units: Vec<(usize, String)> = Vec::new();
        for (offset, line) in block.text.split('\n').enumerate() {
            let line_no = block.start_line + offset;
            if estimate_tokens(line) > max_tokens {
                units.extend(
                    split_long_line(line, max_chars)
                        .into_iter()
                        .map(|p| (line_no, p)),
                );
            } else {
                units.push((line_no, line.to_owned()));
            }
        }
        let mut piece: Vec<(usize, String)> = Vec::new();
        let mut piece_chars = 0usize;
        for unit in units {
            let unit_chars = unit.1.chars().count();
            let added = if piece.is_empty() {
                unit_chars
            } else {
                piece_chars + 1 + unit_chars
            };
            if !piece.is_empty() && estimate_tokens_from_chars(added) > max_tokens {
                out.push(piece_to_block(&piece, block.section));
                piece.clear();
                piece_chars = unit_chars;
            } else {
                piece_chars = added;
            }
            piece.push(unit);
        }
        if !piece.is_empty() {
            out.push(piece_to_block(&piece, block.section));
        }
    }
    out
}

fn piece_to_block(piece: &[(usize, String)], section: usize) -> Block {
    let text = piece
        .iter()
        .map(|(_, t)| t.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    let chars = text.chars().count();
    Block {
        text,
        chars,
        section,
        start_line: piece[0].0,
        end_line: piece[piece.len() - 1].0,
        is_heading: false,
    }
}

/// Estimated tokens of `blocks` joined with blank lines.
fn joined_tokens(blocks: &[Block]) -> usize {
    if blocks.is_empty() {
        return 0;
    }
    let chars: usize = blocks.iter().map(|b| b.chars).sum::<usize>() + 2 * (blocks.len() - 1);
    estimate_tokens_from_chars(chars)
}

fn tokens_with(blocks: &[Block], extra: &Block) -> usize {
    if blocks.is_empty() {
        return estimate_tokens_from_chars(extra.chars);
    }
    let chars: usize =
        blocks.iter().map(|b| b.chars).sum::<usize>() + 2 * blocks.len() + extra.chars;
    estimate_tokens_from_chars(chars)
}

fn overlap_tail(emitted: &[Block], next: &Block, config: &ChunkerConfig) -> Vec<Block> {
    let mut tail: Vec<Block> = Vec::new();
    for block in emitted.iter().rev() {
        if block.is_heading || block.section != next.section {
            break;
        }
        let mut candidate = Vec::with_capacity(tail.len() + 1);
        candidate.push(block.clone());
        candidate.extend(tail.iter().cloned());
        if joined_tokens(&candidate) > config.overlap_tokens {
            break;
        }
        tail = candidate;
    }
    if !tail.is_empty() && tokens_with(&tail, next) > config.max_tokens {
        tail.clear();
    }
    tail
}

fn emit(blocks: &[Block], section_paths: &[Vec<String>], out: &mut Vec<Chunk>) {
    let Some(last) = blocks.last() else {
        return;
    };
    let text = blocks
        .iter()
        .map(|b| b.text.as_str())
        .collect::<Vec<_>>()
        .join("\n\n");
    let token_estimate = estimate_tokens(&text);
    out.push(Chunk {
        text,
        heading_path: section_paths[last.section].clone(),
        start_line: blocks[0].start_line,
        end_line: last.end_line,
        token_estimate,
    });
}

/// Splits `text` into chunks according to `config`.
///
/// `max_tokens` must be at least 1; an `overlap_tokens` of zero disables overlap.
#[must_use]
pub fn chunk_markdown(text: &str, config: &ChunkerConfig) -> Vec<Chunk> {
    let max_tokens = config.max_tokens.max(1);
    let config = ChunkerConfig {
        max_tokens,
        overlap_tokens: config.overlap_tokens.min(max_tokens),
    };
    let parsed = parse_blocks(text);
    let blocks = split_oversized(parsed.blocks, max_tokens);

    let mut chunks = Vec::new();
    let mut current: Vec<Block> = Vec::new();

    for block in blocks {
        if let Some(last) = current.last() {
            if block.section != last.section && !current.iter().all(|b| b.is_heading) {
                emit(&current, &parsed.section_paths, &mut chunks);
                current.clear();
            }
        }
        if !current.is_empty() && tokens_with(&current, &block) > max_tokens {
            emit(&current, &parsed.section_paths, &mut chunks);
            current = overlap_tail(&current, &block, &config);
        }
        current.push(block);
    }
    emit(&current, &parsed.section_paths, &mut chunks);
    chunks
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cfg(max_tokens: usize, overlap_tokens: usize) -> ChunkerConfig {
        ChunkerConfig {
            max_tokens,
            overlap_tokens,
        }
    }

    #[test]
    fn empty_input_produces_no_chunks() {
        assert!(chunk_markdown("", &ChunkerConfig::default()).is_empty());
        assert!(chunk_markdown("\n\n  \n", &ChunkerConfig::default()).is_empty());
    }

    #[test]
    fn sections_are_never_mixed() {
        let doc = "# Runbook\n\nIntro text.\n\n## Detect\n\nCheck the dashboard.\n\n## Mitigate\n\nRestart the pool.";
        let chunks = chunk_markdown(doc, &ChunkerConfig::default());
        assert_eq!(chunks.len(), 3);
        assert_eq!(chunks[0].heading_path, vec!["Runbook"]);
        assert_eq!(chunks[1].heading_path, vec!["Runbook", "Detect"]);
        assert_eq!(chunks[2].heading_path, vec!["Runbook", "Mitigate"]);
        assert_eq!(chunks[2].text, "## Mitigate\n\nRestart the pool.");
        assert_eq!((chunks[2].start_line, chunks[2].end_line), (9, 11));
    }

    #[test]
    fn heading_only_sections_merge_forward() {
        let doc = "# Title\n## Sub\n\nBody.";
        let chunks = chunk_markdown(doc, &ChunkerConfig::default());
        assert_eq!(chunks.len(), 1);
        assert_eq!(chunks[0].text, "# Title\n\n## Sub\n\nBody.");
        assert_eq!(chunks[0].heading_path, vec!["Title", "Sub"]);
    }

    #[test]
    fn hashes_inside_code_fences_are_not_headings() {
        let doc = "## Fix\n\n```bash\n# restart\nsystemctl restart app\n```\n\nDone.";
        let chunks = chunk_markdown(doc, &ChunkerConfig::default());
        assert_eq!(chunks.len(), 1);
        assert!(chunks[0].text.contains("# restart"));
        assert_eq!(chunks[0].heading_path, vec!["Fix"]);
    }

    #[test]
    fn respects_budget_and_overlaps_within_a_section() {
        let para = "word ".repeat(30); // ~38 tokens per paragraph
        let doc = format!("## Section\n\n{para}\n\n{para}\n\n{para}\n\n{para}");
        let chunks = chunk_markdown(&doc, &cfg(90, 40));
        assert!(chunks.len() >= 2);
        for chunk in &chunks {
            assert!(
                chunk.token_estimate <= 90,
                "chunk too large: {}",
                chunk.token_estimate
            );
        }
        // The last paragraph of chunk N reappears at the start of chunk N+1.
        let first_tail = chunks[0].text.rsplit("\n\n").next().unwrap();
        assert!(chunks[1].text.starts_with(first_tail));
    }

    #[test]
    fn oversized_blocks_are_split() {
        let line = "x".repeat(50);
        let block = vec![line.as_str(); 40].join("\n");
        let chunks = chunk_markdown(&block, &cfg(100, 0));
        assert!(chunks.len() > 1);
        assert!(chunks.iter().all(|c| c.token_estimate <= 100));
        assert_eq!(chunks[0].start_line, 1);
        assert_eq!(chunks.last().unwrap().end_line, 40);
    }

    #[test]
    fn very_long_lines_break_at_spaces() {
        let line = "alpha beta gamma delta ".repeat(100);
        let chunks = chunk_markdown(&line, &cfg(50, 0));
        assert!(chunks.len() > 1);
        assert!(chunks.iter().all(|c| c.token_estimate <= 50));
    }

    #[test]
    fn crlf_line_endings_are_normalised() {
        let chunks = chunk_markdown("## A\r\n\r\nbody\r\n", &ChunkerConfig::default());
        assert_eq!(chunks[0].text, "## A\n\nbody");
    }

    #[test]
    fn heading_requires_space() {
        assert_eq!(parse_heading("#hashtag"), None);
        assert_eq!(
            parse_heading("### Title ###"),
            Some((3, "Title".to_owned()))
        );
        assert_eq!(parse_heading("####### seven"), None);
    }
}
