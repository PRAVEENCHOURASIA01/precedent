---
title: "Runbook: edge-proxy TLS certificate rotation"
services: [edge-proxy, cert-manager]
tags: [tls, certificates]
---

# Edge proxy: TLS certificate rotation

Certificates for `*.api.example.internal` are issued by cert-manager and served by the
`edge-proxy` (Envoy) fleet. They are valid for 90 days and renew automatically 30 days before
expiry.

## Check expiry

```bash
echo | openssl s_client -connect api.example.internal:443 -servername api.example.internal 2>/dev/null \
  | openssl x509 -noout -enddate
kubectl -n edge get certificate edge-api-tls -o jsonpath='{.status.notAfter}'
```

The `cert_expiry_days` alert fires at 14 days remaining and pages at 3 days.

## Manual renewal

1. Trigger renewal: `cmctl renew -n edge edge-api-tls`.
2. Watch the CertificateRequest: `kubectl -n edge get certificaterequest -w`.
3. If the ACME HTTP-01 challenge fails, check that the `acme-solver` route is not blocked by
   the WAF allow-list; this was the root cause of the November 2024 expiry incident.
4. Restart is not required: Envoy picks up the new secret through SDS within one minute.
   Verify with the `openssl` command above.

## Emergency fallback

If renewal is impossible, upload the break-glass certificate from the vault path
`secret/edge/break-glass-tls` with `kubectl -n edge create secret tls edge-api-tls --cert ... --key ...`.
The break-glass certificate is valid for one year and must be replaced afterwards.
