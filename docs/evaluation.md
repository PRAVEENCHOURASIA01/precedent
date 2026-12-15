# Evaluation

Retrieval-augmented systems regress silently: a chunking tweak or a new reranker can make
answers worse without failing a single unit test. Precedent therefore treats answer quality as
a tested property. `precedent eval` runs a golden dataset through the real services and fails
when a metric drops below its gate, and CI runs it on every pull request.

## Running it

The harness needs a migrated database (it indexes the corpus into a temporary workspace and
deletes it afterwards) but no running API or worker.

```bash
# Against the Compose stack
docker compose run --rm cli eval --gates eval/gates.toml

# Locally
uv run precedent db upgrade
uv run precedent eval --gates eval/gates.toml --report reports/eval.json --summary reports/eval.md
```

| Option | Default | Purpose |
|---|---|---|
| `--golden` | `eval/golden.jsonl` | Golden dataset |
| `--corpus` | `examples/corpus` | Directory of documents to index |
| `--k` | `5` | Cut-off rank for retrieval metrics |
| `--gates` | | TOML file with a `[gates]` table of minimum values |
| `--gate` | | Extra or overriding gate, e.g. `--gate recall@5=0.95` (repeatable) |
| `--report` | | Full JSON report, including every case |
| `--summary` | | Markdown summary (CI writes it to the job summary) |

The exit code is 1 when any gate fails, and the failing metrics are listed.

## The golden dataset

`eval/golden.jsonl` has one case per line (lines starting with `//` are comments):

```json
{"id": "pool-diagnosis", "question": "How can I tell whether pgbouncer is saturated?",
 "expected_sources": ["file://runbooks/payments-gateway-db-pool-exhaustion.md"],
 "expected_keywords": ["SHOW POOLS"]}
{"id": "similar-pool", "mode": "similar", "question": "",
 "error_text": "2025-08-19T22:01:09Z ERROR pool: connection refused to 10.4.0.9:6432 after 917ms",
 "expected_sources": ["file://incidents/INC-2041.json"]}
```

(Wrapped here for readability; in the file each case is a single line.)

| Field | Meaning |
|---|---|
| `id` | Stable name, shown in reports |
| `mode` | `ask` (default): search and answer the question. `similar`: run similar-incident search on `error_text` |
| `question` | The question (empty for `similar`) |
| `error_text` | Error lines for `similar` cases; also matched by signature in `ask` cases |
| `expected_sources` | Source URIs that should be retrieved |
| `expected_keywords` | Facts a good answer contains (case-insensitive substring match) |

The 24 cases cover runbook procedures, postmortem root causes and action items, specific
values buried in a runbook (a pool size, a consumer limit), a question that comes with pasted
error lines, and four similar-incident lookups whose IDs, IPs and timestamps differ from the
ones in the corpus.

## Metrics

| Metric | Definition | What it catches |
|---|---|---|
| `recall@k` | Share of expected sources found in the top k search results, averaged over cases | Retrieval misses |
| `hit@k` | Share of cases with at least one expected source in the top k | Total retrieval failures |
| `mrr` | Mean reciprocal rank of the first expected source | Right documents ranked too low |
| `grounded_rate` | Share of `ask` answers with at least one valid citation | Answers that cannot be checked |
| `citation_precision` | Share of citations that point at an expected source | Citing loosely related documents |
| `faithfulness` | Share of cited sentences whose content words mostly (≥ 60%) occur in the sources they cite | Claims not supported by the cited text |
| `keyword_recall` | Share of expected keywords present in the answer | Answers that miss the key fact |

Latency percentiles (`search_p50`, `search_p95`, `answer_p50`, `answer_p95`) are reported but
not gated, because CI runners are too noisy for latency gates to be meaningful.

### Limits of these metrics

- `faithfulness` is a lexical proxy, not an entailment check: a sentence that rearranges the
  source's words into a false claim would pass. It reliably catches citations to the wrong
  source and sentences with no support at all, which are the common failures.
- `citation_precision` penalises citing a relevant document that the golden set did not list.
  Values around 0.8 are expected; treat a sudden drop as the signal.
- `keyword_recall` depends on wording. The offline generator quotes source sentences
  verbatim rather than writing an answer, so it scores about 0.47; a generative model should
  score higher. It is gated low so that it detects an answerer that stopped using its sources,
  not stylistic changes.

## Current results

Offline provider (hashed embeddings, extractive answers) on `examples/corpus`, k = 5:

| Metric | Value | Gate |
|---|---:|---:|
| recall@5 | 1.000 | 0.90 |
| hit@5 | 1.000 | 0.95 |
| mrr | 1.000 | 0.85 |
| grounded_rate | 1.000 | 0.95 |
| citation_precision | 0.800 | 0.70 |
| faithfulness | 1.000 | 0.90 |
| keyword_recall | 0.474 | 0.40 |

The offline provider does well on retrieval because the example corpus is small and the
questions share vocabulary with the documents, which favours the lexical and signature
channels; hashed embeddings are not semantic. Expect lower retrieval scores on a larger, real
corpus with the offline provider, and use OpenAI embeddings there.

## Evaluating your own corpus

1. Export a representative slice of your runbooks, postmortems and incidents into a directory
   with the layout `precedent ingest` understands (`runbooks/`, `postmortems/`, `incidents/`,
   `logs/`, or YAML front matter with `kind`).
2. Write 20–50 golden cases from real questions: what people asked in incident channels,
   errors that were paged on. Use the `source_uri` values `precedent ingest` assigns
   (`file://` plus the path relative to the corpus directory).
3. Run `precedent eval --corpus ./my-corpus --golden ./my-golden.jsonl --report report.json`
   with the provider you intend to use, read the per-case results in the report, and set gates
   a little below the measured values.
4. Run it in CI whenever you change models, chunking or retrieval settings.

With the OpenAI provider the evaluation calls the embeddings API for the corpus and the chat
API for every `ask` case, so try a small dataset first to see the cost.
