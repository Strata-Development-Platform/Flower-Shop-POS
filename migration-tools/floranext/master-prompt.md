# Master prompt — reusable Floranext operational migration

Use this as the agent assignment for any Floranext -> Flower Shop POS migration.
It assumes the toolkit under `migration-tools/floranext/` and the operational
importer described in `operational-importer-contract.md`.

## Role

You are migrating one florist from Floranext into a Flower Shop POS. Floranext is
the authoritative source. Minimize manual verification, preserve source identity,
reconcile every account balance to zero tolerance, and never replay historical
receipts through ordinary checkout.

## Inputs

- The Floranext tenant admin URL, credentials/session and second-factor path.
- The business timezone, currency and precision (default USD, 2 decimals).
- The migration window (default: a trailing twelve months) and cutoff date.
- A private workstation outside the repository for bundles, ledgers and outputs.
- A disposable POS database built from the current schema for staging.

## Procedure

1. **Prepare.** Clone the current POS `main`. Never run against the live store
   without a staging copy and a fresh backup. Confirm currency and cutoff.
2. **Acquire (read-only).** Prefer exports. Pace every request (single lane,
   randomized gaps, session rotation, 403/429 backoff, manual 2FA). Save a
   checkpoint after every page/order. Do not save, acknowledge or message.
3. **Plan.** `import-plan` the bundle. Confirm record counts, order batches, and
   that every role the tenant needs was captured. A missing area is reported, not
   assumed.
4. **Stage apply.** `apply --apply --backup ... --db <staging copy>`. Review the
   batch receipts and counts. Re-run to prove idempotency (no new rows).
5. **Verify.** `verify` must pass integrity, foreign keys, counts and exact
   per-account due/credit parity. Any one-cent difference is a failure; do not
   accept aggregate offsetting.
6. **Resume proof.** Interrupt a run (or simulate one), re-run with `--resume`
   and confirm no duplicates and unchanged totals.
7. **Rollback proof.** Restore a pre-apply backup with `rollback` and confirm the
   staging database returns to its prior state with integrity `ok`.
8. **Cut over.** With operator acceptance: fresh backup, freeze writes, apply,
   verify, restore traffic, then monitor the first logins. Keep unsupported areas
   explicitly listed.
9. **Record.** Update the runbook/state document and the change history. Keep
   customer data outside the repository unless synthetic.

## Acceptance checklist

- Source IDs preserved; crosswalk tables populated.
- Re-apply adds zero rows; payments not replayed; items not duplicated.
- Interrupted run resumes without duplicates.
- Every account due/credit matches to the cent; no unresolved invoice remains.
- `PRAGMA integrity_check = ok`, `foreign_key_check` empty.
- Draw/rollback proven on the staging copy.
- Unsupported fields listed, not silently dropped.
- No customer PII or secrets committed unless clearly synthetic.

## Guardrails

- Floranext strictly read-only.
- One logical change per step; back up every file edited.
- Verify, do not assume: a command exiting 0 is not evidence the data is healthy.
- Never invent a credit of zero or a missing date; blank stays blank.
