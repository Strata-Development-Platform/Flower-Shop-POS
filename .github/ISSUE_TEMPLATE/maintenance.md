---
name: POS issue or maintenance incident
about: Record a reproducible issue, a safe resolution and verification
title: "[POS] "
---

Use only sanitized information. Keep real shop identities, customer or staff data, transactions, credentials, private designs, internal paths and raw logs out of this issue. See the project guide in `docs/issues-and-resolutions.md`.

## Observation and impact

- Status, owner, scope and priority
- Time with zone, affected build, last known good and environment
- Expected and actual behavior, frequency and harmless reproduction
- Redacted evidence and any related issue

## Containment and diagnosis

- Paused operations, workaround and recovery readiness
- Confirmed cause and supporting evidence, or outstanding questions

## Resolution

- Steps, PR, affected releases and first-upgrade requirements
- Rollback trigger and procedure

## Verification and handoff

- [ ] Reproduced safely and checked the fix and a failure case
- [ ] Verified neighboring workflows and relevant totals
- [ ] Linked a regression test or manual check and updated the runbook
- [ ] Recorded release and target verification separately
- [ ] Reconciled outstanding activity and resumed paused jobs

Record remaining risks, next owner, review date and closure evidence. Mark inapplicable checks with the reason.
