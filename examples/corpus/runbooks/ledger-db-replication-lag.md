---
title: "Runbook: ledger database replication lag"
services: [ledger-db, ledger-api, reporting]
tags: [postgres, replication]
severity: SEV2
---

# Ledger database: replication lag

## Symptoms

- `pg_replication_lag_seconds` for `ledger-db-replica-1` above 30 seconds.
- Balance reads served from the replica are stale; customers report missing transactions.
- `ledger-api` logs `WARN replica lag exceeds threshold, routing reads to primary`.

## Diagnosis

1. Confirm lag on the primary: `SELECT client_addr, replay_lag FROM pg_stat_replication;`
2. Check replica disk I/O. Lag caused by I/O saturation shows `await` above 50 ms in `iostat`.
3. Check for a large batch job. The nightly `reporting` export and manual `VACUUM FULL` are the
   two known causes of WAL bursts.
4. Check WAL generation rate on the dashboard; more than 1 GB per minute indicates a bulk write.

## Mitigation

1. Pause the `reporting` export: `kubectl -n reporting scale cronjob/ledger-export --replicas=0`
   (or suspend the CronJob).
2. Force `ledger-api` to read from the primary by setting the feature flag
   `ledger.read_from_replica=false`. The primary can absorb read traffic for about an hour.
3. If lag keeps growing past 10 minutes, rebuild the replica from a fresh base backup with
   `pg_basebackup`; do not promote a lagging replica.
4. After recovery, re-enable `ledger.read_from_replica` and resume the export outside business
   hours.

## Prevention

The export job must use `COPY` from a snapshot on the replica rather than large `UPDATE`
statements on the primary.
