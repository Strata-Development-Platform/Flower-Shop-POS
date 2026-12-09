# Floranext to FlowerShop POS migration procedure

Use one private run per shop. Floranext governs migrated values through the agreed cutoff. Preserve subsequent POS activity. Never reuse another florist's database, credentials, control totals or record mappings.

## Copy this assignment into a new agent session

> Follow migration-tools/floranext/batch-procedure.md and its companion instructions. Shop [name], authorized Floranext instance [identifier], destination [instance], scope [POS, storefront or both], private run directory [path], business timezone [zone], provisional cutoff [timestamp], authorized actions [scope]. Verify both shops before writing. Resume from the private checkpoint if present. Keep Floranext read-only. Prefer supported exports and fill gaps through permitted individual views. Pause for my one-time code when required. Work sequentially, alternating small reads with verified writes to an isolated copy of the new POS. Continue routine batches without asking me to approve each one. Save progress after every record and batch. Continue independent work around exceptions. Respect access restrictions. Report only material blockers and periodic totals. Leave production changes, deletion, publication and cutover pending unless authorized. Finish with separate capture, import, verification and release results.

## 1. Prepare and test the destination

1. Read [agent rules](AGENTS.md), [commands](README.md), [specification](specifications/migration-specification.md) and [tool contract](specifications/tool-contract.md). Record the actual POS revision, schema, source identity, permissions, scope, currency, precision, dates, owner and cutover plan. Keep a private persistent directory outside Git and the web root with restricted access, encryption, backups and an agreed retention deadline.
2. Start with an empty installed shop or a consistent restored copy of the intended existing shop. Verify restore including media. Record baseline counts and existing edits. Disable outgoing email, texts, printing, wire transmission, payment calls, automatic fees, reminders, recurring jobs and public indexing. Check queues before reactivation. Keep storefront optional and private.
3. Use the repository inventory and field discovery worksheets as a checklist. For every area record whether present, inaccessible, absent or outside scope. Map each useful field to an editable POS field, required read-only history, restricted original document, or documented exclusion. Record unsupported operational needs. Exclude unrelated dumps, caches, boilerplate, passwords, session links, codes, gateway secrets and card or bank credentials. Inspect free text and files. Omit unsafe material. Reconfigure integrations separately.
4. Identify and test a destination writer for each area against this installed revision. Use supported import functions or a reviewed adapter with migrations, validation and rollback. The shipped CLI preserves evidence and compares balances. Its stage database must never replace the POS. If a writer is missing, continue approved capture and list that area as awaiting implementation.
5. Pilot a small representative set including an attention line, multiple addresses, a paid ticket, partial payment, credit, cancellation, future delivery and multi-size disabled item where present. Check actual POS screens, statement, ticket preview and private storefront. Repeat unchanged input and require zero new rows or postings. Interrupt a test batch after commit and verify restart. Restore the pilot baseline or retain verified mappings.

## 2. Establish source coverage

Use authorized native downloads first. Record filters, sort, page boundaries, report definitions, business dates, capture time and independent counts before reading detail. Include archived, inactive, canceled, zero and credit records. Check date limits and hidden pagination. Use stable IDs and bounded date windows with overlapping edges. Deduplicate by identity. When no export exists use permitted ordinary detail views or request a provider-assisted or staff export. Avoid controls that change flags, including some print and message views. Never save, acknowledge, fulfill, cancel or modify source records.

Use one source session and one navigation at a time. Allow each page to finish. Follow provider limits. Do local work between reads. Do not disguise automation or bypass challenges. On throttling save position, stop source reads and honor the indicated wait. On a bot warning, CAPTCHA, denial or repeated restriction suspend collection until the owner or provider resolves access. On expired login request normal reauthentication and wait for any required code. Never persist codes. Continue independent offline checks while access is paused.

## 3. Collect in dependency order

Inventory open work and current accounts first so omissions surface early. Use the following order for destination writes. Include only relevant, authorized modules. Preserve source IDs, timestamps, status and parent relationships throughout.

| Area | Required detail and destination checks |
| --- | --- |
| Shop and reference data | Locations, contacts, hours, closures, service areas, fees, taxes, exemptions, payment labels, fulfillment types, staff attribution and venue shortcuts including hospitals and funeral homes. Verify settings without activating services. |
| People and accounts | Separate sender, recipient, organization, contact and billing roles. Include attention, all address lines, phones and extensions, emails, preferences, opt-outs, notes, terms, tax status and house links. Preserve distinct records sharing a phone. Test lookup, edit, save and address population. Never infer marketing consent. |
| Catalog | When storefront is in scope use Floranext website products as the catalog authority. Inventory separately approved POS-only items. Use one shared product with channel visibility. Include disabled and seasonal entries, SKUs, descriptions, variants, exact prices, stock, availability, add-ons, categories, subcategories, multiple memberships and display order. Distinguish unlimited stock from zero and unknown. Avoid bulk creation of unrelated placeholders. |
| Media and pages | Download authorized originals, verify type, dimensions, checksum and product/variant association. Store durable local copies. Preserve gallery order, alt text and missing-image exceptions. Transfer navigation, footer, location maps, editable pages, SEO metadata and old paths. Sanitize markup. Test redirects, mobile display, prices, add-ons and hidden items. Keep assigned theme and publication state. |
| Orders and fulfillment | Include all agreed history and all outstanding commitments regardless of order date. Retain ticket and invoice identities, original line descriptions and prices, quantities, discounts, fees, tax, totals, sender, recipient, occasion, card line breaks, instructions, requested dates and windows, pickup, delivery, driver evidence, wire references, status and cancellations. Preserve historical snapshots when customer or product details change. Never retransmit. |
| Financial records | Capture invoice detail and remaining amounts, statements, dated receipts, tender types, permitted references, allocations, deposits, partials, fees, credits, gift liabilities, voids, refunds and reversals. Preserve separate receipt and allocation identities. Distinguish voids from refunds. A cancellation alone proves neither. |
| Other commitments | Check proposals, weddings, events, contracts, attachments, recurring arrangements, outstanding gift instruments, reminders and other enabled modules. Verify deposits, next dates, owners and remaining obligations. Supply a usable handoff for unsupported open work before release. |

## 4. Repeat this batch until coverage is complete

Suggested starting size is five complex records or twenty simple rows. Reduce for large galleries or linked transactions. Split native exports locally. These are working defaults. Take a short break after each batch to update the new database, verify it and back up progress.

1. Persist the work list by shop, source instance, entity type and source ID. Keep line, receipt and allocation IDs distinct. For missing IDs use a documented stable composite only when uniqueness is proven. Hold collisions. Record each sanitized input, capture time, content hash and evidence reference before leaving the record.
2. Normalize dates with offsets and money in exact minor units. Preserve original values and leading zeros. Distinguish blank, unavailable, explicitly cleared and zero. A partial view cannot erase a populated field. Do not silently truncate.
3. Resolve parent mappings first. Compare the new source hash and destination against the last verified versions. Skip unchanged verified rows, update changed source-owned fields, and hold conflicting local edits. Never merge on name, amount or phone alone. Keep distinct products with similar titles. Quarantine unmatched destination rows for review. Absence on a page never authorizes deletion.
4. Preview inserts, updates, unchanged rows and holds. Apply valid linked groups atomically in the isolated operational POS. Write mappings and a batch receipt in the same transaction where supported. Stage media by checksum before linking. Roll back failed groups, record why and continue independent groups. Without atomic receipts require a durable unique import key and read-back before retry.
5. Reopen committed records through POS queries or screens. Compare fields, links, money, visibility and media. Check for unintended jobs. Mark verified only on agreement. Save the checkpoint atomically and copy it to durable private storage. Report totals without personal details.
6. Resume by confirming both instance IDs and revision. Inspect uncertain commits by mapping and destination read-back before retry. Revisit the last boundary and outstanding IDs. A page number alone is insufficient. Repeat changed records and recheck dependents. Never advance past a gap without a pending entry.

### Private tracking templates

Keep these as separate CSV files or equivalent durable tables. The record ledger is authoritative for restart. Retain prior versions and batch receipts.

```csv
shop,instance,entity,source_id,parent_id,observed_at,input_hash,evidence,batch,target_id,last_verified_target_hash,state,reason
```

```csv
run,batch,revision,scope,filter,sort,last_boundary,next_pending,expected_unique,seen_unique,inserted,updated,unchanged,verified,held,backup,updated_at
```

```csv
entity,source_id,issue,evidence,impact,owner,next_action,disposition,rechecked_at
```

Track captured, staged, committed, verified, preserved-only, excluded and held separately. Count each identity once in its latest disposition. Report missing identities separately. Unknown totals stay unknown. Preserve proof for exclusions. Never add overlapping activity counters to claim coverage.

## 5. Prove financial parity

- Obtain a fresh complete source account list and independent count at a common cutoff. Include zero, inactive and credit accounts. Crosswalk account IDs explicitly to customers and target accounts. Preserve invoice and receipt detail one to one. Use source-backed outstanding invoice positions where supported. Keep historical activity non-posting by default. Never count an opening position and reconstructed transactions twice. Do not replay checkout, refunds or collections.
- Example in dollars, an invoice for 100 with 40 already applied has 60 remaining. With a separate unapplied credit of 10 and no fees, gross due is 60, credit is 10 and net is 50. Reimport must leave all three unchanged. Never add the historical 40 as a new collection.
- Compare every invoice remainder, aging, allocations, deposits and other liabilities. Match each account's gross due including applicable late fees, separate fee components where available, unapplied credit and net exactly. Compare totals, counts and tender activity separately. Investigate missing, extra, duplicate and offsetting differences. Never invent balancing entries or waive an unknown or mismatched balance.
- Recheck suspected stale records in Floranext and refresh dependent rows. Close a historical reporting discrepancy as documented history when evidence proves no missing in-scope transaction, current balance, obligation or required reporting impact. Record the reason. Keep unresolved impacts visible. Request staff review only for genuine exceptions.
- Follow the README commands for init, capture, balances, validate and stage. Use a fresh final package with actual cutoff and independent account count. Set --complete only after proving coverage. Freeze a consistent standalone target backup at that same instant. Use export-pos-balances and reconcile with the explicit crosswalk if needed. Keep uniquely named reports. A passing comparison covers the supplied balances only.

## 6. Cut over and hand off

1. Agree on a short write freeze with the shop, including web, wire and other incoming channels. Log incoming work for controlled entry once. Refresh new and changed records since baseline, including edits to older tickets, cancellations and payments. Without reliable modification timestamps rescan IDs and compare content. Investigate disappearances. If writes continue, repeat until a common cutoff is defensible.
2. Require complete scoped coverage, verified operational links, zero unexplained financial differences, usable open orders and commitments, tested restore and documented dispositions. Compare future work by delivery date, location and status. Verify historical search, statement previews and representative storefront paths. Block affected release on missing evidence or unsupported essential work.
3. Back up again. With release authority promote the verified copy or replay the same reviewed changes against a matching frozen baseline. Abort on drift. Repeat destination checks before reopening. Publish the storefront only if separately authorized. Enable intended services once after checking pending queues. Verify the first new ticket, numbering, payment reporting and delivery list.
4. On failure stop writes and outbound work, preserve evidence and isolate the failed copy. Before any new activity restore the verified backup and media under rollback authority. After new activity first capture and reconcile intervening transactions and external effects. Never overwrite new sales or repeat charges. Reopen only one system for entry.
5. Deliver cutoff with zone, revisions, source controls, counts by disposition, account comparison, open work, media and redirect checks, unsupported fields, exceptions, restore evidence, next checkpoint and release status. Distinguish captured, operationally imported, reconciled and live. Arrange restricted archive access and remove temporary copies under the retention agreement.
