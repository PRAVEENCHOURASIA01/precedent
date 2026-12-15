---
title: "Postmortem: stale balances from ledger replication lag"
services: [ledger-db, ledger-api, reporting]
severity: SEV2
occurred_at: 2024-07-03T09:10:00Z
tags: [postgres, replication]
attributes:
  incident_id: INC-2088
---

# Postmortem: stale balances on 3 July 2024

## Summary

Customers saw balances up to 20 minutes out of date for 1 hour 35 minutes because the ledger
read replica fell behind the primary.

## Root cause

A one-off data correction ran a single `UPDATE` over 48 million ledger rows on the primary
during business hours. It generated 60 GB of WAL in under an hour, more than the replica's disk
could replay. Replication lag peaked at 1,240 seconds.

## Resolution

The on-call engineer set `ledger.read_from_replica=false` to serve balances from the primary,
which removed customer impact immediately. Because lag was still growing, the replica was
rebuilt from a fresh base backup with `pg_basebackup`, which took 70 minutes. Reads were moved
back to the replica afterwards.

## Action items

- Data corrections must run in batches of at most 50,000 rows with a pause between batches.
- Page when replication lag exceeds 60 seconds, not 300.
- Add read-your-writes routing in `ledger-api` for balance endpoints.
