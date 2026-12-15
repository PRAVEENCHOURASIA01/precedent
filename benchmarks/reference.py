"""Pure-Python reference implementations of the Rust kernels in ``crates/precedent-core``.

They exist for two reasons:

1. **Parity tests** (``tests/unit/test_native_parity.py``) assert that the Rust kernels and these
   implementations produce the same output, which keeps the algorithms specified in one
   readable place and guards the Rust code against regressions.
2. **Benchmarks** (``benchmarks/run.py``) compare like with like when reporting the speed-up.

The code is idiomatic Python (regular expressions, dicts, comprehensions); it is not written to
be slow. Unicode handling matches Rust for Latin scripts; scripts with combining marks may
tokenise differently because Python's ``\\w`` and Rust's ``char::is_alphanumeric`` disagree there.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass

# Must match `STOPWORDS` in crates/precedent-core/src/tokenize.rs.
STOPWORDS = frozenset({
    "a", "about", "after", "all", "also", "an", "and", "any", "are", "as", "at", "be", "been",
    "before", "but", "by", "can", "could", "did", "do", "does", "for", "from", "had", "has",
    "have", "how", "if", "in", "into", "is", "it", "its", "of", "on", "or", "our", "should", "so",
    "than", "that", "the", "their", "then", "there", "these", "this", "those", "to", "us", "was",
    "we", "were", "what", "when", "where", "which", "while", "who", "why", "will", "with", "would",
    "you", "your",
})  # fmt: skip

_WORD = re.compile(r"[^\W_]+")


def tokenize(text: str) -> list[str]:
    tokens = []
    for piece in _WORD.findall(text):
        lower = piece.lower()
        if len(lower) < 2 or lower in STOPWORDS:
            continue
        tokens.append(lower)
    return tokens


def estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4


# --------------------------------------------------------------------------- chunker


@dataclass(frozen=True)
class Chunk:
    text: str
    heading_path: list[str]
    start_line: int
    end_line: int
    token_estimate: int


@dataclass(frozen=True)
class _Block:
    text: str
    chars: int
    section: int
    start_line: int
    end_line: int
    is_heading: bool


def _block(lines: list[str], section: int, start_line: int, *, is_heading: bool) -> _Block:
    text = "\n".join(lines)
    return _Block(text, len(text), section, start_line, start_line + len(lines) - 1, is_heading)


def _parse_heading(line: str) -> tuple[int, str] | None:
    trimmed = line.lstrip()
    level = len(trimmed) - len(trimmed.lstrip("#"))
    if level == 0 or level > 6:
        return None
    rest = trimmed[level:]
    if rest and not rest.startswith((" ", "\t")):
        return None
    return level, rest.strip().rstrip("#").strip()


def _fence_marker(line: str) -> str | None:
    trimmed = line.lstrip()
    if trimmed.startswith("```"):
        return "```"
    if trimmed.startswith("~~~"):
        return "~~~"
    return None


def _parse_blocks(text: str) -> tuple[list[_Block], list[list[str]]]:
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    blocks: list[_Block] = []
    section_paths: list[list[str]] = [[]]
    stack: list[tuple[int, str]] = []
    section = 0
    current: list[str] = []
    current_start = 0
    fence: str | None = None

    def flush() -> None:
        if current:
            blocks.append(_block(list(current), section, current_start, is_heading=False))
            current.clear()

    for index, line in enumerate(lines):
        line_no = index + 1
        if fence is not None:
            current.append(line)
            if _fence_marker(line) == fence:
                fence = None
                flush()
            continue
        marker = _fence_marker(line)
        if marker is not None:
            flush()
            fence = marker
            current_start = line_no
            current.append(line)
            continue
        heading = _parse_heading(line)
        if heading is not None:
            flush()
            level, title = heading
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            section += 1
            section_paths.append([t for _, t in stack])
            blocks.append(_block([line], section, line_no, is_heading=True))
            continue
        if not line.strip():
            flush()
            continue
        if not current:
            current_start = line_no
        current.append(line)
    flush()
    return blocks, section_paths


def _split_long_line(line: str, max_chars: int) -> list[str]:
    pieces = []
    start = 0
    while start < len(line):
        hard_end = min(start + max_chars, len(line))
        end = hard_end
        if hard_end < len(line):
            space = line.rfind(" ", start, hard_end)
            if space != -1 and space - start >= max_chars // 2:
                end = space + 1
        pieces.append(line[start:end])
        start = end
    return pieces


def _split_oversized(blocks: list[_Block], max_tokens: int) -> list[_Block]:
    max_chars = max_tokens * 4
    out: list[_Block] = []
    for block in blocks:
        if (block.chars + 3) // 4 <= max_tokens:
            out.append(block)
            continue
        units: list[tuple[int, str]] = []
        for offset, line in enumerate(block.text.split("\n")):
            line_no = block.start_line + offset
            if estimate_tokens(line) > max_tokens:
                units.extend((line_no, piece) for piece in _split_long_line(line, max_chars))
            else:
                units.append((line_no, line))
        piece: list[tuple[int, str]] = []
        piece_chars = 0
        for unit in units:
            unit_chars = len(unit[1])
            added = unit_chars if not piece else piece_chars + 1 + unit_chars
            if piece and (added + 3) // 4 > max_tokens:
                out.append(_piece_block(piece, block.section))
                piece = []
                piece_chars = unit_chars
            else:
                piece_chars = added
            piece.append(unit)
        if piece:
            out.append(_piece_block(piece, block.section))
    return out


def _piece_block(piece: list[tuple[int, str]], section: int) -> _Block:
    text = "\n".join(t for _, t in piece)
    return _Block(text, len(text), section, piece[0][0], piece[-1][0], is_heading=False)


def _joined_tokens(blocks: list[_Block]) -> int:
    if not blocks:
        return 0
    return (sum(b.chars for b in blocks) + 2 * (len(blocks) - 1) + 3) // 4


def _tokens_with(blocks: list[_Block], extra: _Block) -> int:
    if not blocks:
        return (extra.chars + 3) // 4
    return (sum(b.chars for b in blocks) + 2 * len(blocks) + extra.chars + 3) // 4


def _overlap_tail(
    emitted: list[_Block], nxt: _Block, max_tokens: int, overlap: int
) -> list[_Block]:
    tail: list[_Block] = []
    for block in reversed(emitted):
        if block.is_heading or block.section != nxt.section:
            break
        candidate = [block, *tail]
        if _joined_tokens(candidate) > overlap:
            break
        tail = candidate
    if tail and _tokens_with(tail, nxt) > max_tokens:
        tail = []
    return tail


def _emit(blocks: list[_Block], section_paths: list[list[str]], out: list[Chunk]) -> None:
    if not blocks:
        return
    text = "\n\n".join(b.text for b in blocks)
    out.append(
        Chunk(
            text=text,
            heading_path=list(section_paths[blocks[-1].section]),
            start_line=blocks[0].start_line,
            end_line=blocks[-1].end_line,
            token_estimate=estimate_tokens(text),
        )
    )


def chunk_markdown(text: str, max_tokens: int = 350, overlap_tokens: int = 40) -> list[Chunk]:
    max_tokens = max(max_tokens, 1)
    overlap_tokens = min(overlap_tokens, max_tokens)
    raw_blocks, section_paths = _parse_blocks(text)
    blocks = _split_oversized(raw_blocks, max_tokens)
    chunks: list[Chunk] = []
    current: list[_Block] = []
    for block in blocks:
        if (
            current
            and block.section != current[-1].section
            and not all(b.is_heading for b in current)
        ):
            _emit(current, section_paths, chunks)
            current = []
        if current and _tokens_with(current, block) > max_tokens:
            _emit(current, section_paths, chunks)
            current = _overlap_tail(current, block, max_tokens, overlap_tokens)
        current.append(block)
    _emit(current, section_paths, chunks)
    return chunks


# --------------------------------------------------------------------------- fingerprints

_ERROR_LINE = re.compile(
    r"(?i)(?:\w*(?:error|exception)s?\b|\b(?:fatal|panic|panicked|traceback|failed|failure|"
    r"timeout|timed out|refused|denied|unavailable|unreachable|oom|out of memory|killed|crash|"
    r"crashed|deadlock|segfault|5\d\d)\b)"
)
_MASKS = [
    (re.compile(p), r)
    for p, r in (
        (r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "<uuid>"),
        (r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?", "<ts>"),
        (r"\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b", "<ts>"),
        (r"\b[a-zA-Z][a-zA-Z0-9+.\-]*://\S+", "<url>"),
        (r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "<ip>"),
        (r"(?:/[\w.\-]+){2,}/?", "<path>"),
        (r"\b0x[0-9a-fA-F]+\b", "<hex>"),
        (r"\b[0-9a-fA-F]{10,}\b", "<hex>"),
        (r'"[^"]*"', '"<str>"'),
        (r"'[^']*'", "'<str>'"),
        (r"\b\d+(?:\.\d+)?(?:ms|s|m|h|kb|mb|gb|b)?\b", "<num>"),
        (r"\[?<ts>\]?", ""),
    )
]
_GENERIC = frozenset(
    {
        "traceback (most recent call last):",
        "the above exception was the direct cause of the following exception:",
        "during handling of the above exception, another exception occurred:",
    }
)


@dataclass(frozen=True)
class Signature:
    template: str
    fingerprint: str
    count: int
    first_line: int


def template(line: str) -> str:
    masked = line
    for pattern, replacement in _MASKS:
        masked = pattern.sub(lambda _m, r=replacement: r, masked)
    return " ".join(masked.split()).lower()[:240]


def fingerprint(tpl: str) -> str:
    return hashlib.sha256(tpl.encode()).hexdigest()[:16]


def extract_signatures(text: str, max_signatures: int = 32) -> list[Signature]:
    found: dict[str, list[int]] = {}  # template -> [count, first_line]
    for index, raw in enumerate(text.split("\n")):
        line = raw.removesuffix("\r")
        if not _ERROR_LINE.search(line):
            continue
        tpl = template(line)
        if len(tpl) < 12 or tpl in _GENERIC:
            continue
        if tpl in found:
            found[tpl][0] += 1
        elif len(found) < max_signatures:
            found[tpl] = [1, index + 1]
    return [Signature(t, fingerprint(t), c, first) for t, (c, first) in found.items()]


# --------------------------------------------------------------------------- hashed embeddings

_FNV_OFFSET = 0xCBF29CE484222325
_FNV_PRIME = 0x100000001B3
_MASK64 = 0xFFFFFFFFFFFFFFFF


def fnv1a64(data: bytes) -> int:
    value = _FNV_OFFSET
    for byte in data:
        value = ((value ^ byte) * _FNV_PRIME) & _MASK64
    return value


def hash_embed(text: str, dim: int = 1536) -> list[float]:
    tokens = tokenize(text)
    counts: dict[str, int] = {}
    for i, token in enumerate(tokens):
        counts[token] = counts.get(token, 0) + 1
        if i + 1 < len(tokens):
            bigram = f"{token} {tokens[i + 1]}"
            counts[bigram] = counts.get(bigram, 0) + 1
    vector = [0.0] * dim
    for feature, tf in counts.items():
        h = fnv1a64(feature.encode())
        vector[h % dim] += (-1.0 if h >> 63 else 1.0) * (1.0 + math.log(tf))
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm > 0 else vector


# --------------------------------------------------------------------------- BM25


def bm25_scores(query: str, docs: list[str], k1: float = 1.2, b: float = 0.75) -> list[float]:
    terms = list(dict.fromkeys(tokenize(query)))
    if not docs:
        return []
    if not terms:
        return [0.0] * len(docs)
    term_set = set(terms)
    freqs = []
    lengths = []
    for doc in docs:
        tokens = tokenize(doc)
        lengths.append(len(tokens))
        tf: dict[str, int] = {}
        for token in tokens:
            if token in term_set:
                tf[token] = tf.get(token, 0) + 1
        freqs.append(tf)
    n = len(docs)
    avgdl = (sum(lengths) / n) or 1.0
    idf = {
        t: math.log(1 + (n - sum(t in f for f in freqs) + 0.5) / (sum(t in f for f in freqs) + 0.5))
        for t in terms
    }
    scores = []
    for tf, dl in zip(freqs, lengths, strict=True):
        score = 0.0
        for term in terms:
            f = tf.get(term, 0)
            if f:
                score += idf[term] * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / avgdl))
        scores.append(score)
    return scores
