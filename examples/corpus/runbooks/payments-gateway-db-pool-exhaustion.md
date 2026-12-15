---
title: "Runbook: payments-gateway database connection pool exhaustion"
services: [payments-gateway, checkout-api, pgbouncer]
tags: [database, postgres, connection-pool]
severity: SEV2
---

# Payments gateway: database connection pool exhaustion

## Symptoms

- Checkout requests fail with HTTP 503 and the `checkout-api` error rate rises above 5%.
- `payments-gateway` logs show errors like:

```text
2024-03-12T14:02:11Z ERROR pool: connection refused to 10.0.3.17:6432 after 3012ms
2024-03-12T14:02:11Z ERROR sqlalchemy.exc.TimeoutError: QueuePool limit of size 20 overflow 10 reached, connection timed out, timeout 30.00
```

- The `pgbouncer_pools_cl_waiting` metric is above zero for more than two minutes.

## Diagnosis

1. Open the *Payments / Database* dashboard and compare `pool_active` with `pool_size`.
2. Check pgbouncer: `SHOW POOLS;` on the admin console. Many `cl_waiting` clients with all
   `sv_active` servers busy means the pool is saturated.
3. Look for long-running transactions on the primary:
   `SELECT pid, now() - xact_start AS age, query FROM pg_stat_activity ORDER BY age DESC LIMIT 10;`
4. Check whether a deploy happened in the last hour; a new release that holds connections
   during network calls is the most common cause.

## Mitigation

1. If a recent deploy correlates, roll back `payments-gateway` with
   `kubectl -n payments rollout undo deploy/payments-gateway`.
2. Terminate idle-in-transaction sessions older than five minutes:
   `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE state = 'idle in transaction' AND now() - state_change > interval '5 minutes';`
3. As a temporary measure, raise `default_pool_size` in pgbouncer from 40 to 60 and reload
   with `RELOAD;`. Do not exceed 80: the primary's `max_connections` is 200.
4. Scale `checkout-api` down to 6 replicas to reduce concurrent demand until the pool recovers.

## Escalation

Page the database on-call (`#db-oncall`) if the pool has not recovered fifteen minutes after
mitigation, or if the primary's CPU stays above 85%.
