---
title: "Postmortem: public API outage from an expired TLS certificate"
services: [edge-proxy, cert-manager]
severity: SEV1
occurred_at: 2024-11-21T02:00:00Z
tags: [tls, certificates]
attributes:
  incident_id: INC-2119
---

# Postmortem: expired TLS certificate on 21 November 2024

## Summary

All public API traffic failed TLS handshakes for 52 minutes because the certificate for
`*.api.example.internal` expired.

## Root cause

Automatic renewal had been failing silently for 30 days. A WAF allow-list change on
22 October blocked the ACME HTTP-01 challenge path `/.well-known/acme-challenge/`, so
cert-manager could not complete validation. The expiry alert was routed to a channel that had
been archived.

## Resolution

The on-call engineer uploaded the break-glass certificate from the vault at 02:41 UTC, which
restored traffic. The WAF rule was corrected the next morning and cert-manager renewed the
certificate on its next attempt.

## Action items

- Route `cert_expiry_days` alerts to the paging service, not to a chat channel.
- Add a synthetic check that requests the ACME challenge path through the WAF.
- Alert when a cert-manager `Certificate` has `Ready=False` for more than 24 hours.
