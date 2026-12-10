# Operational boundaries

- Use a disposable offline POS copy and the matching POS dependencies. The importer has synthetic coverage. Repeat a representative real-shop rehearsal before release.
- Acquisition and normalization are separate. A grid alone cannot supply all detail, images, event sections or website content. Prepare the files in [field mappings](field-mappings.md). Reconcile source IDs and counts independently. Unsupported fields need a recorded disposition and private preservation.
- This importer targets the two-decimal POS schema. Use a single shop and consistent dates, currency and timezone per run. Provide complete account controls at the cutoff. Changes to historical payments, existing proposal children, local edits and key conflicts can require manual reconciliation. Missing rows never authorize deleting unrelated shop data.
- Existing installations and earlier experimental imports lack the new ownership receipts. Start from a clean initialized staging database or resolve mappings separately. The importer stops on conflicting IDs. It does not automatically merge customers or adopt existing website drafts.
- Without exact invoice detail the explicit opening option preserves current totals but loses invoice aging. A retired opening row can remain at zero for traceability. Inspect statements and historical sales reports before release.
- Supply a complete private website draft to transfer pages, sizes, categories, images and redirects. Remote URLs alone do not import photos. Verify navigation, redirects and preview on the actual assigned theme. Never publish automatically.
- Confirm open commitments, subscriptions, gifts, unsupported contract fields, attachments, tax corrections and external integrations separately. The operational verifier cannot prove that the supplied export included everything.

## Evidence and fallbacks

The original one-year rehearsal demonstrated parity for the supplied account totals and preservation of duplicated historical numbers. It did not establish the historical invoice distribution or completeness of optional modules. See the [coverage checklist](coverage-checklist.md). Keep the private exception report with the run. Verify any first-candidate payment, omitted account, repeated report row or generated SKU that could change an operational result. Document harmless historical differences once the source confirms them.
