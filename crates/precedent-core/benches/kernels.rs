//! Criterion benchmarks for the text kernels.
//!
//! Run with `cargo bench -p precedent-core`. The end-to-end Rust-vs-Python comparison that the
//! README reports lives in `benchmarks/run.py`.

use std::fmt::Write as _;
use std::hint::black_box;

use criterion::{Criterion, Throughput, criterion_group, criterion_main};
use precedent_core::{
    Bm25Params, ChunkerConfig, bm25_scores, chunk_markdown, extract_signatures, hash_embed,
};

fn markdown_corpus(sections: usize) -> String {
    let mut doc = String::from("# Payments gateway runbook\n\n");
    for i in 0..sections {
        let _ = write!(
            doc,
            "## Step {i}: check the connection pool\n\n\
             The payments gateway keeps a pool of database connections. When the pool is \
             exhausted requests queue and latency climbs. Check `pool_active` on the dashboard \
             and compare it with `max_connections` on the primary.\n\n\
             ```bash\nkubectl -n payments rollout restart deploy/gateway-{i}\n```\n\n"
        );
    }
    doc
}

fn log_corpus(lines: usize) -> String {
    let mut log = String::new();
    for i in 0..lines {
        let _ = writeln!(
            log,
            "2024-05-0{}T10:{:02}:{:02}.123Z ERROR pool: connection refused to 10.0.{}.{}:5432 after {}ms (req 9f1c2d3e-0a1b-4c5d-8e9f-{:012x})",
            i % 9 + 1,
            i % 60,
            (i * 7) % 60,
            i % 255,
            (i * 3) % 255,
            i * 13 % 5000,
            i
        );
        let _ = writeln!(
            log,
            "2024-05-01T10:00:00Z INFO request {i} served in {}ms",
            i % 300
        );
    }
    log
}

fn benches(c: &mut Criterion) {
    let doc = markdown_corpus(200);
    let mut group = c.benchmark_group("chunk_markdown");
    group.throughput(Throughput::Bytes(doc.len() as u64));
    group.bench_function("200_sections", |b| {
        b.iter(|| chunk_markdown(black_box(&doc), &ChunkerConfig::default()));
    });
    group.finish();

    let log = log_corpus(5_000);
    let mut group = c.benchmark_group("extract_signatures");
    group.throughput(Throughput::Bytes(log.len() as u64));
    group.bench_function("10k_lines", |b| {
        b.iter(|| extract_signatures(black_box(&log), 64))
    });
    group.finish();

    let chunks: Vec<String> = chunk_markdown(&doc, &ChunkerConfig::default())
        .into_iter()
        .map(|c| c.text)
        .collect();
    c.bench_function("hash_embed/1536d_per_chunk", |b| {
        b.iter(|| {
            for chunk in &chunks {
                black_box(hash_embed(chunk, 1536));
            }
        });
    });
    c.bench_function("bm25/rerank_candidates", |b| {
        b.iter(|| {
            bm25_scores(
                black_box("connection pool exhausted gateway"),
                &chunks,
                Bm25Params::default(),
            )
        });
    });
}

criterion_group!(kernels, benches);
criterion_main!(kernels);
