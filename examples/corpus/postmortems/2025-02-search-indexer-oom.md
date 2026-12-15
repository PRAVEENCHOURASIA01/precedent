---
title: "Postmortem: search results stale after indexer OOM loop"
services: [search-indexer]
severity: SEV3
occurred_at: 2025-02-14T18:30:00Z
tags: [kubernetes, memory]
attributes:
  incident_id: INC-2152
---

# Postmortem: search-indexer crash loop on 14 February 2025

## Summary

Product search returned results up to six hours old because `search-indexer` pods were
repeatedly OOMKilled and never finished a batch.

## Root cause

A catalogue import created 40,000 product variants at once. The indexer loads an entire batch
into memory, and with `INDEXER_BATCH_SIZE=10000` the working set reached 3.8 GiB against a
2 GiB limit. Each pod was killed with exit code 137, restarted and retried the same batch.

## Resolution

The batch size was lowered to 1,000 and the deployment restarted. The backlog cleared in 40
minutes. The memory limit was left unchanged.

## Action items

- Stream batches instead of materialising them.
- Alert on `KubePodCrashLooping` for `search-indexer` during business hours.
