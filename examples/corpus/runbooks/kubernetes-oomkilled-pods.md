---
title: "Runbook: OOMKilled pods"
services: [search-indexer, kubernetes]
tags: [kubernetes, memory]
---

# OOMKilled pods

## Symptoms

- Pods restart repeatedly; `kubectl describe pod` shows `Last State: Terminated, Reason: OOMKilled, Exit Code: 137`.
- The `KubePodCrashLooping` alert fires.

## Diagnosis

1. Compare the container's memory limit with its working set:
   `kubectl top pod -n search` and the *Container memory* dashboard.
2. For `search-indexer`, check the batch size: indexing batches larger than 5,000 documents
   hold the whole batch in memory.
3. Check for a memory leak by comparing the memory curve across restarts: a sawtooth that
   climbs steadily between restarts indicates a leak rather than an undersized limit.

## Mitigation

1. Lower `INDEXER_BATCH_SIZE` to 1,000 and restart the deployment.
2. If the working set legitimately grew, raise the memory limit by at most 50% and open a
   ticket to right-size it.
3. Never remove the memory limit: an unbounded pod can starve its node and evict neighbours.
