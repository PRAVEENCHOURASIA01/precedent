---
title: "Runbook: notification-worker Kafka consumer lag"
services: [notification-worker, kafka]
tags: [kafka, queues]
---

# Notification worker: Kafka consumer lag

## Symptoms

- Push notifications and e-mails arrive minutes late.
- `kafka_consumergroup_lag{group="notification-worker"}` above 50,000 messages.
- Worker logs show `ERROR commit failed: CommitFailedError: the group has already rebalanced`.

## Diagnosis

1. Check consumer group state:
   `kafka-consumer-groups --bootstrap-server kafka:9092 --describe --group notification-worker`.
2. Frequent rebalances mean consumers exceed `max.poll.interval.ms` (300 s). The usual trigger
   is a slow downstream provider: the e-mail provider's p99 latency above 10 seconds.
3. Check partition skew: one partition with most of the lag indicates a hot key.

## Mitigation

1. Reduce `max.poll.records` from 500 to 100 so each poll finishes within the interval, then
   restart the workers with `kubectl -n notify rollout restart deploy/notification-worker`.
2. Scale the deployment up to the number of partitions (24); more consumers than partitions
   do not help.
3. If the e-mail provider is degraded, enable the feature flag `notify.email.circuit_breaker`
   to buffer e-mails in the retry topic and keep push notifications flowing.

## Recovery check

Lag should fall by at least 5,000 messages per minute. If it does not, escalate to the
messaging platform team.
