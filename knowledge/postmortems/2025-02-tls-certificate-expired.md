---
title: Payment provider calls failed after the outbound TLS CA bundle expired
project: billing
service: api
category: config
tags: [tls, certificate, expired, ssl, CERTIFICATE_VERIFY_FAILED, ca-bundle, external-dependency]
---

# Payment provider calls failed after the outbound TLS CA bundle expired

## Symptoms
- api logs: `ssl.SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify
  failed: certificate has expired` on every call to the payment provider.
- `HighErrorRate` on `POST /checkout` only; all internal dependencies healthy.

## Root cause
The api image pinned an old base image whose CA bundle contained an intermediate certificate
that had expired. The payment provider's chain still validated against the newer root, but the
stale bundle in the container could not build a valid path.

## Resolution
- Rebuilt the image on an updated base (`ca-certificates` refreshed) and redeployed.
- Added a weekly job that checks certificate expiry of every external endpoint (30-day warning).

## Lessons
- Errors only on calls to one external host + `CERTIFICATE_VERIFY_FAILED` = trust store or
  certificate problem, not an outage of our service. A restart does not help.
