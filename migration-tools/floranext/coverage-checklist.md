# Floranext migration coverage and handoff

The reported one-year King William rehearsal at commit 75c48c2 preserved 5,733 historical orders, including four duplicate number groups. The next printed number was 1000052461. All 35 supplied account controls matched, with $13,875.54 due and zero reported balance exceptions. The rehearsal used opening balances. These figures describe that capture only. Never reuse them as another run's expected counts.

## Read the report

Use the [operational commands](operational-importer-contract.md). Save the verification JSON outside Git. It contains private identifiers. A successful exit means the checks passed for the supplied scope. Compare against independent Floranext totals to detect pages, records or modules absent from the inputs.

| Area | Check before handoff |
| --- | --- |
| Source boundaries | Record shop, locations, timezone, cutoff, filters, export time, page counts and disabled or archived records. Include outstanding commitments outside the history window. Record the last completed source identity per area. |
| Customers | Compare individual and company accounts, attention, contacts, billing and shipping addresses, sender versus recipient, notes, exemptions and consent. Verify lookup and editing. Preserve unsupported contacts or preferences separately. |
| Orders | Compare source IDs, statuses and duplicate groups. Check printed number, original dates, pickup times, recipient phones, multiline cards, instructions, venue, employee, wire identifiers, items, quantities, taxes and totals on representative tickets. Investigate missing items and dates. |
| Receipts | Compare sales, partials, checks, refunds, voids, reversals and credits by date, tender and source identity. Check duplicate occurrences and unmatched or fallback allocations. A canceled order alone cannot establish a refund. Keep historical activity non-posting. |
| House accounts | Compare every invoice remainder, fee, credit, due, net and aging at one cutoff. Report supplied controls separately from assumed zeros. Confirm settlements independently. If only opening totals exist, disclose the loss of invoice aging. Run independent frozen-copy reconciliation. |
| Catalog and website | Compare priced, unpriced, disabled and unlimited-stock products, variants, photos, categories, multiple memberships, add-ons, pages, maps, footer, SEO and redirects. Review the private preview and assigned theme. A catalog grid by itself cannot recreate a website. |
| Future work | Compare future deliveries, pickups, wire commitments, events, proposals, sections, images, deposits, gift liabilities and recurring orders. Assign an owner to each unsupported obligation. |
| Operations | Review locations, hours, closures, delivery areas, taxes, custom tenders, staff attribution and settings. Configure credentials separately. Keep outgoing jobs disabled during rehearsal. |
| Recovery and release | Reapply unchanged inputs and confirm stable counts and balances. Test restore on an isolated copy. Refresh changes at cutoff. Verify next-number allocation, archive access and outstanding work. Obtain release authority before activation or publication. |

For every area record source count, imported count, private archive count, exclusions, exceptions and supporting evidence. Mark absent, inaccessible and out-of-scope areas distinctly. The discovery worksheets cover additional shop-specific modules.

## Interpret exceptions

- Use the entity ID to distinguish repeated printed numbers. Verification checks the archive and both allocation counters. Preserve all legitimate duplicates.
- Review the transaction reference, candidate IDs and chosen order in payment exceptions. Match source evidence before accepting an allocation. An unmatched row can be retained in the sales report without a linked payment. Include missing orders and rerun when appropriate.
- Confirm every assumed settlement and every outstanding amount. A matching aggregate can hide an incorrect allocation. Keep unresolved balance differences open.
- Review missing optional inputs against the agreed scope. A POS-only shop can omit a website. Where a module is required, supply the normalized files described in [field mappings](field-mappings.md) or document the remaining work.
- Close source-confirmed historical discrepancies without involving staff when they have no effect on balances, required reporting or open commitments. Record the reason and evidence.

Return separate results for capture, operational import, financial reconciliation and publication. Include backup location, restore result, outstanding exceptions, unsupported fields and next checkpoint.
