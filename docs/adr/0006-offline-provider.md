# 6. A deterministic offline provider

* Status: Accepted
* Date: 2026-12-16

## Context

Requiring an OpenAI API key to run the quick start, the test suite or the evaluation harness
would make the project harder to try, make CI depend on a paid external service and make
evaluation results non-reproducible.

## Decision

Providers sit behind two ports, `EmbeddingProvider` and `AnswerGenerator`. Besides the OpenAI
implementation there is an `offline` provider:

* Embeddings: feature-hashed unigram + bigram vectors (Rust), 1536-dimensional, L2-normalised.
* Answers: extractive. The most query-relevant sentences of the top sources are quoted with
  citations.

`PRECEDENT_LLM_PROVIDER=offline` is the default in `.env.example`; production configuration
validation refuses to start with it unless `PRECEDENT_ALLOW_OFFLINE_IN_PRODUCTION=true`.

## Consequences

The whole stack, the tests and the CI evaluation run without network access. Offline answers are
less fluent than GPT's, but every sentence is a verbatim quote, so they are always grounded. The
evaluation numbers in CI measure the retrieval pipeline and the citation machinery; GPT answer
quality is evaluated by running the same harness with the OpenAI provider.
