---
title: "Postmortem: checkout outage caused by connection pool exhaustion"
services: [checkout-api, payments-gateway, pgbouncer]
severity: SEV1
occurred_at: 2024-03-12T14:00:00Z
tags: [database, deploy]
attributes:
  incident_id: INC-2041
  duration_minutes: "47"
---

# Postmortem: checkout outage on 12 March 2024

## Summary

For 47 minutes, 38% of checkout attempts failed with HTTP 503. The payments gateway exhausted
its database connection pool after release 4.18.0 started holding a database connection open
while calling the fraud-scoring service.

## Impact

About 12,400 failed checkouts; an estimated 2,100 customers abandoned their carts.

## Root cause

Release 4.18.0 moved the fraud-scoring call inside the payment transaction. Fraud scoring has a
p99 latency of 2.5 seconds, so each request held a pooled connection for the duration of the
call. Under peak traffic every connection in the pool was busy and new requests timed out with
`QueuePool limit of size 20 overflow 10 reached`.

## Resolution

The on-call engineer rolled back `payments-gateway` to 4.17.2 at 14:39 UTC. The pool drained
within four minutes and the error rate returned to baseline at 14:47.

## What went well

- The pool-exhaustion runbook identified pgbouncer waiting clients within ten minutes.

## What went wrong

- The load test for 4.18.0 used a fraud-scoring stub with 20 ms latency.
- The rollback was delayed by 15 minutes while the team investigated the database itself.

## Action items

- Move external calls out of database transactions; add a lint rule that flags network calls
  inside `session.begin()` blocks (owner: payments team).
- Make the fraud-scoring stub in load tests replay production latency.
- Alert on `pgbouncer_pools_cl_waiting > 0` for two minutes.
