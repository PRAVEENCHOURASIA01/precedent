"""Prometheus metrics.

Metric names follow Prometheus conventions (``_total`` for counters, base units for histograms).
Labels are bounded: route templates rather than raw paths, model names from configuration.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "precedent_http_requests_total",
    "HTTP requests handled.",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "precedent_http_request_duration_seconds",
    "HTTP request latency.",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
RETRIEVAL_LATENCY = Histogram(
    "precedent_retrieval_duration_seconds",
    "Latency of each retrieval stage.",
    ["stage"],
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)
LLM_TOKENS = Counter(
    "precedent_llm_tokens_total",
    "Tokens consumed by model calls.",
    ["operation", "model", "kind"],
)
LLM_REQUESTS = Counter(
    "precedent_llm_requests_total",
    "Model calls by outcome.",
    ["operation", "model", "outcome"],
)
CACHE_EVENTS = Counter(
    "precedent_cache_events_total",
    "Cache lookups by cache and result.",
    ["cache", "result"],
)
INGESTION_JOBS = Counter(
    "precedent_ingestion_jobs_total",
    "Ingestion jobs by final status.",
    ["status"],
)
INGESTION_CHUNKS = Counter(
    "precedent_ingestion_chunks_total",
    "Chunks written by the ingestion pipeline.",
)
FLAGGED_CHUNKS = Counter(
    "precedent_flagged_chunks_total",
    "Chunks quarantined by the prompt-injection guard.",
)
ANSWERS = Counter(
    "precedent_answers_total",
    "Answers returned, by groundedness.",
    ["grounded", "cached"],
)
RATE_LIMITED = Counter(
    "precedent_rate_limited_total",
    "Requests rejected by the rate limiter.",
)
BUILD_INFO = Gauge(
    "precedent_build_info",
    "Build information.",
    ["version", "provider"],
)
