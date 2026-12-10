# Reusable migration assignment

Migrate [shop] from authorized Floranext instance [source] into isolated FlowerShop POS copy [path]. Use private workspace [path], scope [scope], timezone [zone], currency [currency], cutoff [timestamp] and authorized actions [actions].

Read AGENTS.md, batch-procedure.md, operational-importer-contract.md, field-mappings.md limitations.md and coverage-checklist.md in migration-tools/floranext. Inspect the installed schema. Verify both shop identities. Use Floranext as the source of truth through cutoff. Protect later POS edits.

Prefer authorized exports. Fill gaps through permitted read-only detail views, one at a time. Wait for manual two-factor authentication. Respect throttling and suspend source access on challenges or denial. Never change Floranext. Use pauses to normalize, import and verify small batches. Keep durable private evidence and progress. Continue independent work around exceptions without routine approvals.

Use the documented CLI with the same tenant, instance and cutoff. Prepare complete invoice remainders and independently counted account controls. Preserve original balances, credits and late fees exactly. Use opening balances only when original invoice positions are unavailable and the shop accepts the aging limitation. Test a retry and restore on disposable copies. Never replay payments or trigger communications, printing or wire transmission.

For website migrations prepare the complete draft, local photos, sizes, categories, add-ons and old paths. Keep publication off. Include proposal details, deposits, open work and future commitments. Report any unsupported information.

Run operational verification, then independent frozen-copy reconciliation. Report counts, exceptions, evidence of recovery, financial parity, coverage gaps and release readiness separately. Stop before destructive changes, production cutover or publication unless authorized.

Save a fresh private verification JSON report. Preserve duplicate historical numbers and verify the next local number. Distinguish source-confirmed zero balances from omissions. Review fallback allocations, unmatched payments, repeated rows, generated SKUs and optional coverage. Resolve exceptions automatically from source evidence where possible. Close harmless historical discrepancies with a reason. Escalate unresolved financial or fulfillment differences. Keep order IDs, customer details and private reports out of Git.
