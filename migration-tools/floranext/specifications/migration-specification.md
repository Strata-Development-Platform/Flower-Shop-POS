# Floranext migration audit and specification

Prepared for Strata Development Platform and Flower Shop POS  
November 20, 2026 · America/New_York · Specification version 1.1

## 1 Purpose and decision

**Primary migration goal: minimal manual verification, with exact account-balance parity.** The migration performs complete automated validation and asks staff to review exceptions only. It must not require customers to inspect each historical invoice or payment. At the agreed cutoff, every migrated account must match Floranext exactly in its currency's minor units, including separately reconciled amounts due, late fees and unapplied credits. Matching the overall receivables total alone is insufficient. There is no approval override for an unmatched or unverified account balance.

Default to importing authoritative current balances and preserving older transactions as non-posting history. Reconstruct detailed historical financial effects only where identity and allocations are complete and the reconstruction passes automatically. Missing historical check numbers or payment dates must not force manual review of an otherwise source-backed, exactly matched opening balance.

Offer new customers a migration that preserves their business history and commitments, including information that Flower Shop POS does not yet use. Use a structured operational import together with a searchable historical archive and an original-file archive. Every in-scope source area must have a recorded disposition; unsupported fields must never disappear silently.

This audit covers the accessible Floranext desktop modules, sampled live records, relevant official documentation, current product source, and retained migration findings. It is a feature and data-coverage audit with an implementation specification. It is not a complete export of Garden Gate, a per-record reconciliation of all Floranext history, or a certification of features in every subscription/version. No customer import, source edit, financial posting, code change, repository commit or deployment was performed.

The product baseline is **Strata-Development-Platform/Flower-Shop-POS**, default branch main at **629767f3a1c3368a7241fd5f49529a05feb1aee5**. Garden Gate uses product source. Older internal-repository migration commands are historical references and must not be presented as working commands in the current product.

### Priorities for the migration service

1. Import and reconcile every source account balance automatically, with zero monetary tolerance.
2. Minimize customer effort through saved mappings, deterministic matching, batch validation and one migration-level review.
3. Preserve complete available history and unsupported fields without requiring a customer to certify every historical detail.
4. Show a short exception queue only for genuine identity conflicts, balance differences, missing authoritative balance coverage or commitments requiring a decision.

The 71-area inventory is an automated discovery and coverage checklist for the migration system and implementation team. It is not a 71-step manual onboarding form for each florist. Optional historical-detail gaps are reported without reopening already passed balance checks.

### Principal findings

1. Customer exports alone are insufficient. Live profiles expose notes, tax/resale fields, automatic discounts, marketing subscription state/date, billing preferences, address-book sections and shopping carts. A field's existence on the profile does not establish that its export includes it.
2. Financial history exists at several grains: order totals, captured-payment summaries, report transactions, receipts, receipt allocations, balances and provider settlements. Treating all of them as payments creates duplicates and incorrect ledgers.
3. Catalogs include far more than SKU/name/price: quantity, wholesale cost, enable state, multiple categories, channels, upgrade tiers, image areas, rich descriptions and recipe/custom-option sections were visible. The current catalog API exposes only fn_id, sku, name, price, cost and category.
4. The current gift-card creation path initializes balance equal to amount. Migrating a partially redeemed card requires a dedicated balance import, not ordinary issuance. The inspected Floranext gift-card grid was empty; nonempty migration and history remain to be verified.
5. Source schedules distinguish recurring rules from upcoming orders. The current product advances monthly by 30 days, quarterly by 91 and yearly by 365. These cannot be assumed equivalent to a calendar-based source rule. The inspected tenant had no schedules to verify a detailed rule export.
6. Proposals contain operational and commercial history beyond their header: sections/items, dates, instructions, charges, images, production recipes, contractual documents, deposits and payment schedules. One inspected proposal had a deposit claim in notes while its structured payment section showed none. This is an exception requiring evidence, not an instruction to create a payment.
7. Website content, campaigns, permissions to contact customers, reminders, coupons, media and configuration all need preservation choices. A customer moving only the POS may want to keep Floranext hosting their website.
8. The current clean product tree contains specific payment, receivable and tax utilities, but no `src/sync_floranext.py`. A supported general customer migration workflow must be implemented and tested rather than copied from Garden Gate's old internal runbook.

### Preservation outcomes

| Outcome | Customer experience | Required handling |
| --- | --- | --- |
| Operational | Staff use the record in ordinary POS work | Map verified semantics; reconcile balances; honor tenant/location permissions |
| Searchable history | Staff can find and view information the POS does not operate on | Structured read-only records, related-record links, clearly labeled source and date |
| Original archive | Customer retains original documents, exports and eligible assets | Local durable bytes, checksums, readable formats and an index |
| Reconnect | Customer reestablishes a service or credential | Preserve nonsecret references; use normal account authorization |
| Excluded by customer | An optional data class is omitted deliberately | Written scope, counts/coverage when known, reason and consequence |
| Unavailable or unresolved | Source access or identity is insufficient | Visible exception, affected range/record, attempted supported route and next action |

Preservation and operational use are separate acceptance decisions. Original files alone do not make a gift card usable at checkout. Operational import alone does not preserve signed originals or source report definitions.

## 2 Evidence and limits

### Evidence labels

| Label | Meaning | Does not establish |
| --- | --- | --- |
| L | Live source view, field or grid was inspected | Every record, export completeness or universal tenant availability |
| M | Live menu entry was observed | Nested fields, enabled plan entitlement or exportability |
| D | Official Floranext documentation describes the feature | Availability in this shop or a complete exit export |
| H | Retained project capture/reconciliation evidence was read | A fresh current source balance or a working product importer |
| V | Candidate information to check during customer discovery | That Floranext stores or exposes the proposed fields |

Target labels describe the reviewed code: **Existing** means a corresponding model/workflow exists; **Partial** means coverage or semantics need an adapter/extension; **Preservation** means design a structured archive unless an equivalent is verified; **Reconnect** means new service setup; **External** means a separate source. Existing target support does not mean a Floranext importer exists or has passed tests. Priority P0 affects day-one money, fulfillment or commitments; P1 preserves useful working history/configuration; P2 is optional enrichment. Conditional P0 applies when that customer uses the feature.

### Live coverage

Inspected all expanded module menus: Orders, Proposal, Website, Products, Marketing, Reports and Settings, together with Deliveries and Take Order navigation. Inspected a customer list and one customer's Customer View, Account Information, Marketing and House Account tabs; the Addresses, Orders and Shopping cart tabs were observed but their contents were not inspected. Reviewed one complete existing house-account statement, empty recurring-order and gift-card grids, a product list and one standard product detail, a proposal list and one wedding detail, the delivery queue, and Sales Tax Report data/filter controls. Proposal list count was 61 active and zero archived; only one list page and one proposal were inspected. Counts are tenant observations, not package completeness claims.

The source Sales Tax Report exposed order/delivery date basis, taxable/exempt filtering, separate House Account Payments/Charges, payment-type filtering and Website/POS/Weddings-Events product filtering. It also exposed cash-disbursement, unapplied-credit, fee, gift-card and markup totals. A report's column called Order Date can describe a different business date for payment activity; retain original labels and identify the underlying event.

No source exports were downloaded during this audit. General order/product exports, complete media retrieval, loyalty records, historical route detail, gift-card redemption history, signed-contract exports, campaign audiences and SMS suppression exports remain unverified. A menu-only area has a discovery task, not a promise of full recovery. All deliverable examples and templates contain no real customer records, check numbers, live session links or credentials.

## 3 Complete data inventory

The companion **Floranext-Data-Inventory-2026-11-20.csv** is the detailed register. It includes source locations, field groups, extraction routes, target destinations and critical rules. **Floranext-Field-Discovery-2026-11-20.csv** expands these groups for field-by-field discovery. Its fields are requirements to check; an area evidence label must not be mistaken for verification of every proposed nested field.

| ID | Data area | Source evidence | Target coverage | Priority |
| --- | --- | --- | --- | --- |
| CUS01 | Customer identity and contact | L | Existing | P0 |
| CUS02 | Customer notes and personal fields | L | Partial | P1 |
| CUS03 | Tax exemption and resale identity | L | Partial | P0 |
| CUS04 | Customer automatic discount | L | Partial | P0 |
| CUS05 | Email subscription evidence | L | Preservation | P0 |
| CUS06 | House account preferences | L | Partial | P0 |
| CUS07 | Address book and saved recipients | L/D | Partial | P0 |
| CUS08 | Customer purchase statistics | L/D | Preservation | P2 |
| CUS09 | Customer shopping carts | L | Preservation | P2 |
| CUS10 | Loyalty points and program rules | D | Preservation | P0 if used |
| ORD01 | Order index identity and scope | H/L | Existing | P0 |
| ORD02 | Historical sender and recipient snapshots | H | Existing | P0 |
| ORD03 | Line items options and voids | H/L | Partial | P0 |
| ORD04 | Order totals and tax provenance | H/L | Partial | P0 |
| ORD05 | Fulfillment schedule and status | L/H | Partial | P0 |
| ORD06 | Card messages and acknowledgments | H/D | Existing | P0 |
| ORD07 | Notes status changes and print history | H | Partial | P1 |
| ORD08 | Drafts cancelled and refunded orders | H/V | Partial | P0 |
| FIN01 | Native receipts and tender metadata | L/H | Partial | P0 |
| FIN02 | Payment to invoice allocations | L/H | Partial | P0 |
| FIN03 | Open balances and aging | L/H | Existing | P0 |
| FIN04 | Late fee detail and policy | L/H/M | Partial | P0 |
| FIN05 | Credits refunds adjustments write-offs | H/L | Partial | P0 |
| FIN06 | Daily sales tax and category reports | L/M/D | Partial | P1 |
| FIN07 | Cash disbursements and register controls | L/V | Preservation | P0 if used |
| FIN08 | Wire orders and network settlements | L/M/H | Partial | P0 if used |
| FIN09 | Florist vendor and subscription billing | H/V | Preservation | P2 |
| FIN10 | Stored card and processor references | M/V | Reconnect | P0 if used |
| GFT01 | Gift card balances and identity | L/D | Partial | P0 if used |
| GFT02 | Gift card issuance and redemption history | D/V | Preservation | P0 if used |
| CAT01 | Basic product catalog and disabled items | L | Existing | P0 |
| CAT02 | Descriptions images and ownership | L | Partial | P1 |
| CAT03 | Product upgrades and custom options | L | Preservation | P0 if used |
| CAT04 | Website categories and merchandising | L/M | Partial | P1 |
| CAT05 | Stock quantities and tracking settings | L/D | Preservation | P0 if stock-managed |
| CAT06 | Product recipes and supply components | L/D | Preservation | P1 |
| CAT07 | Holiday pricing and availability controls | D/V | Preservation | P0 if active |
| REC01 | Standing-order schedules | L/D | Partial | P0 if used |
| REC02 | Upcoming and processed occurrences | L/D | Partial | P0 if used |
| REC03 | Website subscription packages and terms | M/D | Preservation | P0 if sold |
| PRO01 | Wedding and event proposal identity | L | Existing | P0 for active events |
| PRO02 | Sections items charges and totals | L | Partial | P0 for active events |
| PRO03 | Multiple locations and event schedule | L/D | Partial | P0 for active events |
| PRO04 | Recipes estimates shopping lists | D | Preservation | P1 |
| PRO05 | Inspiration photos and galleries | L/M/D | Partial | P1 |
| PRO06 | Payments deposits refunds and schedules | L/D | Partial | P0 for active events |
| PRO07 | Contract terms signatures and versions | D/V | Partial | P0 for active events |
| DEL01 | Delivery queue and status vocabulary | L | Existing | P0 |
| DEL02 | Routes drivers stops and mileage | M/D/L | Partial | P1 |
| DEL03 | Photos signatures and delivery evidence | D/V | Partial | P0 for disputed/open deliveries |
| DEL04 | Delivery pricing territories and calendars | M/D | Partial | P0 |
| MKT01 | Campaign content and history | M | Partial | P1 |
| MKT02 | SMS contacts consent and suppression | D/V | Preservation | P0 if used |
| MKT03 | Occasion reminders and send state | M/D/H | Partial | P1 |
| MKT04 | Discount and coupon rules | M | Preservation | P0 if outstanding offers |
| MKT05 | Feedback reviews and reply permission | M/D | Partial | P1 |
| MKT06 | Purchase and occasion marketing reports | M/D | Preservation | P2 |
| WEB01 | Pages links FAQ and delivery content | M | Partial | P1 |
| WEB02 | Banners menus widgets footer and theme | M | Preservation | P2 |
| WEB03 | Images galleries and reusable media | M/L | Partial | P1 |
| WEB04 | SEO redirects blog and local pages | D/V | Preservation | P1 for website move |
| WEB05 | Analytics social and business connections | M/D | Reconnect | P2 |
| WEB06 | Contact messages and popup settings | M | Preservation | P1 |
| CFG01 | Shop information hours and branding | M | Existing/Partial | P0 |
| CFG02 | Tax rates fees tips and payment labels | M/L | Partial | P0 |
| CFG03 | Staff designers drivers and reports | M/D | Partial | P1 |
| CFG04 | Shortcuts messages products and venues | M/H | Partial | P1 |
| CFG05 | Email templates and print layouts | M/D | Partial | P1 |
| CFG06 | Security login and integration configuration | M | Reconnect | P0 |
| EXT01 | Timeclock payroll and personnel files | D/V | External | P1 if requested |
| EXT02 | Accounting supplier and processor records | V | External | P1 if requested |

### Items to protect even when not used by our POS

Customer notes and relationship history; tax/resale evidence; discount agreements; communication preferences and suppressions; loyalty balances and rules; historical carts; product photos/descriptions/upgrades/recipes; stock and availability snapshots; complete proposal recipes, inspiration, terms and accepted originals; reminder history; campaign content and delivery statistics where available; coupons and usage; private feedback/reply permission; website pages/SEO/redirects; route/mileage history; original receipts and reports; shop-specific shortcuts and configuration. Store unresolved fields under their source names with provenance so a later feature can adopt them.

Financial liabilities and future commitments cannot be quietly relegated to an archive. If usable gift cards, active loyalty promises, prepaid subscriptions or an event deposit cannot be represented, the owner needs a tested manual handoff or a feature/import extension before that module is declared ready.

## 4 Customer onboarding and collection

### Scope questionnaire

Record the shop's Floranext version, plan/add-ons, administrator permissions, locations, oldest required date, business timezone/currency and access end date. Ask which of POS, website, event manager, delivery routing, loyalty, subscriptions, integrated cards, wire services, email/SMS and external accounting they use. Ask about active events, undelivered orders, unpaid invoices, gift cards, credits, outstanding promotions and customer-specific agreements. Do not initialize a new shop with Garden Gate IDs, dates, rates, balances or custom tender labels.

Offer scope choices: move POS while keeping website; move POS and preserve website assets; move POS plus website replacement; archive history only; staged migration. For each optional domain record operational import, searchable preservation, original-file preservation, external handoff or explicit exclusion. Unknown scope remains open, not silently excluded. Explain fees/access or unsupported areas using the actual findings for that customer.

### Acquisition order

1. **Request supported exports first.** Ask for a customer export, full orders with items/history, native payment and allocation events, full house-account summary/detail/credits/fees, gift-card and loyalty ledgers, products/options/stock/media, active and archived proposals with payment/contract/recipe data, schedules and upcoming occurrences, delivery history, marketing consent/suppression, campaigns, content and relevant settings.
2. **Use built-in exports.** Customer CSV and Inventory Manager CSV/Excel are documented. Marketing Report spreadsheet export is documented. Verify headers, filters, row limits, pagination and hidden/excluded statuses on actual files. Export availability for one area says nothing about full-account backup availability.
3. **Supplement supported detail views.** An authorized operator can use ordinary read-only UI pages or existing generated documents for missing fields. Do not make a crawler or probe undocumented/private endpoints. A vendor-authorized API can be used only after its scope, schema, pagination and access are confirmed. The POS's FSN API integration is not a Floranext data-export API.
4. **Record inaccessible areas immediately.** Distinguish no data, no permission, no plan entitlement, no export, unavailable history and not yet inspected. An empty grid in Garden Gate does not establish the same for a new customer.
5. **Normalize offline.** Keep original exports unchanged; perform parsing, matching, deduplication and reconciliation on local copies. Manual transcriptions need a source file/record/page reference and review. Optical extraction remains unverified until checked.

Do not change source order states, mark deliveries complete, issue refunds, send statements, process standing orders or activate scheduled marketing while collecting. Some print controls can update printed status; prefer existing documents or verify the action's effect first. Stop an affected retrieval path on access restrictions and record the gap. Do not circumvent controls.

### Vendor export request draft

“We authorize a data export for our shop and locations through an agreed cutoff. Please provide the source identifiers and relationships for customers and address books; complete orders/items/options/history; receipts and payment-to-invoice allocations; open balances, credits and late fees; gift-card and loyalty balances/history; products, variants, stock, recipes and owned media; proposals, event dates/locations, deposits, scheduled payments, signed originals and recipes; subscriptions and outstanding occurrences; deliveries/routes/proof; marketing preferences, suppressions and campaigns; website content and relevant nonsecret configuration. Please specify unsupported datasets, date limits, status filters, deleted/archive handling, formats and any excluded assets. Do not include full card data, authentication secrets or reusable payment tokens.”

This is a draft for the customer to use; no request was sent. Do not make contractual/legal export guarantees. Confirm actual available formats and access period before cancellation.

## 5 Proposed migration package contract

Use a vendor-neutral envelope with a Floranext adapter. Everything in this section is a **proposed interface**, not a working importer command. Preserve both original field names/values and typed normalized fields. JSON Lines is the canonical normalized format; include readable CSV for flat reviews and original PDF/image/document bytes where available. Use UTF-8 and a versioned schema. Reject ambiguous CSV headers or malformed rows explicitly.

### Package layout

| Path | Contents |
| --- | --- |
| manifest.json | Schema version, tenant/source scope, cutoff, date bases, extraction coverage, file hashes and product source revision |
| raw/ | Unmodified native exports with safe filenames and original headers |
| normalized/entities/*.jsonl | Customers, addresses, orders/items, events, liabilities, products, schedules, proposals and all preserved domains |
| normalized/relationships.jsonl | Typed source-to-source relationships and evidence-backed target crosswalks |
| assets/ | Owned or otherwise authorized media and original documents, indexed by ID/hash |
| evidence/index.jsonl | File/row/page references, provenance, operator verification and date precision |
| review/coverage.csv | Every scoped domain/range and completeness status |
| review/exceptions.csv | Unavailable fields, unresolved mappings, monetary differences and next actions |
| review/reconciliation.json | Record counts, financial controls, per-account/per-card/per-event results |
| review/preview.json | Proposed insert/link/preserve/hold actions with target revision and validation results |
| handoff/ | Open-order, upcoming-event, recurring-occurrence and manual-liability handoff lists |

Never use downloaded session URLs as the archive index. Keep a nonsecret route description such as “Reports > House Account > View Payments” and separate native entity identifiers.

### Migration verification policy

The package must declare `accounting_mode: source_balance_snapshot` by default, `manual_review: exceptions_only`, `balance_tolerance_minor_units: 0`, `require_complete_account_set: true`, `allow_balance_override: false` and `history_posting: informational_only`. Per-account mode changes require an explicit action and passing controls. Policy declarations do not prove validation ran: record actual gate status, reconciliation output and source evidence separately.

### Manifest fields

| Field | Contract |
| --- | --- |
| schema_version | Semantic version of this package format, initially 1.0.0 |
| migration_id / capture_id | Generated internal UUIDs; explicitly not native source IDs |
| source_system / source_instance_key | floranext and a stable nonsecret tenant-instance identifier |
| tenant_id / source_locations / target_locations | Explicit ownership scope and reviewed location mapping |
| business_timezone / currency | IANA timezone and ISO currency; currency mandatory for every financial event |
| source_version / plan / features | Observed details; unknown where not established |
| captured_at / cutoff_at | RFC3339 timestamps; cutoff agreed per migration, never inherited from this report |
| coverage_start / date_basis / filters | Per-file ranges, inclusive/exclusive boundary semantics and original filter labels |
| files | Relative path, byte length, SHA-256, format, source report, row count and capture reference |
| coverage | Per-domain required/not-used/excluded state, source total if known, captured distinct count, missing/partial rows and evidence |
| control_totals | Currency/basis/type/location and exact-cents totals, with source-reference IDs |
| target_revision / adapter_version | Reviewed target commit and importer mapping version |
| exceptions / approvals | IDs of review records and exact accepted scope; avoid secrets/personally sensitive data in general logs |

### Canonical record envelope

Every record has `schema_version`, `record_kind`, `tenant_id`, `source_system`, `source_instance_key`, `source_location_id` if known, `source_entity_type`, `source_entity_id` when exposed, `capture_id`, `captured_at`, `source_modified_at` with its precision, `original_fields`, `normalized_fields`, `field_provenance`, `unmapped_fields`, `evidence_ids` and `content_sha256`. Missing native IDs are null. A generated `capture_record_id` and derived fingerprint must be labeled as such and must not impersonate a source transaction ID.

Every field requiring interpretation carries `state` (observed, derived, unknown, not_applicable or withheld), original value, normalized value, evidence reference and transformation rule/version. Use a separate unverified state for OCR/manual extraction pending review. Do not equate empty, missing, explicit zero, false and unavailable. A source null cannot erase a later native POS correction during an incremental rerun.

### Types and normalization

| Type | Rule |
| --- | --- |
| Identifiers | Strings across boundaries; retain leading zeros, case and full suffixes. Source order entity ID, displayed invoice reference, house-account profile ID, customer ID and receipt ID have distinct namespaces |
| Money | Canonical signed integer minor units plus currency and original text; parse decimal strings with Decimal, never binary-float matching. Adapters to existing REAL columns must verify exact cent round-trips |
| Quantity/cost precision | Decimal strings with declared units/scale; do not round stem quantities or unit costs to money precision prematurely |
| Date/time | Preserve original text, timezone if known and precision (date, minute, second, unknown). Date-only remains date-only; unknown timezone does not become UTC by assumption |
| Phone/postal/address | Retain original text and country; normalized search keys are secondary. Address correction/geocoding must not overwrite historical source text |
| Text and HTML | Preserve Unicode/line breaks; keep original rich content in restricted storage and sanitize a display copy. Disable remote tracking/scripts in historical HTML |
| Status/enumeration | Store source code plus label; map explicitly with unmapped-value exception. Do not deduce settlement from “closed” alone |
| Boolean/permission | Tri-state true/false/unknown; preserve channel and scope for communications. No default opt-in |
| Assets | Durable relative reference, MIME, byte length, digest, source association, retrieval status and ownership/license disposition |

Original “raw” means business data after documented secret redaction. Do not retain prohibited payment/authentication material merely to preserve file purity. Keep a redaction log recording field class and reason without storing the removed value.

## 6 Relationships and financial correctness

### Identity crosswalk

Use a unique source key `(tenant_id, source_instance_key, source_entity_type, source_entity_id)` where native IDs exist. Source location is retained as an attribute unless ID uniqueness is proven location-scoped; encode that scope in the entity type/key when required. Do not use a product SKU alone as a cross-tenant key. A receipt without native ID needs an evidence-bound capture key, not an assumed globally stable ID.

Retain source-to-source relationships even if target entities are not yet operational. A source customer can have many addresses, orders, recipients and accounts; shared phones/emails do not prove identity. Never convert a house-account profile ID into a customer ID because both are integers. Match source customer/order IDs first; uncertain identity is held for explicit review. Approved merges have a reversible mapping history, never destructive source deletion.

Preserve separate source/current snapshots for customer and catalog fields. Preserve order-specific sender and recipient snapshots regardless of later customer address changes. Separate selling/fulfillment locations and external wire florist identity where actually available. Do not invent one just because the target supports it.

### Proposed financial entities

| Entity | Grain and required distinctions |
| --- | --- |
| invoice_charge | One invoice or explicitly identified revision, with source total and tax provenance |
| receipt | One actual collection event; date, currency, gross amount, payer, source method and reference |
| tender | One method component of a receipt; supports split cash/card/check and exact check text |
| allocation | One application of a receipt/credit to an invoice, fee or proposal; never a second receipt |
| credit | Account-level or document-specific credit with its own status and application history |
| refund | An actual return of funds with source evidence and link to original tender where exposed |
| adjustment | Write-off, waiver, cancellation, correction or other noncash event with explicit kind |
| balance_snapshot | Independently captured as-of balance, not a receipt or a new invoice |
| provider_settlement | Wire/processor payout, deductions and references; separate from customer receipts |
| gift_card_event | Issuance/redemption/adjustment/void plus card balance snapshots |
| loyalty_event | Earn/redeem/expire/adjust plus points balance and rule snapshot |

These entities are proposed migration/archive representations. Do not insert all of them into current `payments` or `invoice_collections`. Build the mapping after identifying which existing target record already represents each financial effect.

Use one chosen accounting basis for each account's operational opening position. **Snapshot mode is the default.** Import the authoritative Floranext account balance at the agreed cutoff; preserve historical orders, receipts and allocations as informational history that does not post new money. This avoids making the customer's current balance depend on a perfect reconstruction of years of historical activity.

Prefer source-backed open-invoice remaining amounts when they are complete and sum exactly to the independently obtained account control, with credits and late fees treated explicitly. This keeps invoice-level statements, aging and collections useful. If full invoice allocation is unavailable, import one clearly labeled, source-backed account opening position and retain historical invoices as non-collectible history. The POS must support collecting and displaying that opening position before the account is operationally ready. Do not invent individual invoice balances, aging dates, receipt dates or allocations.

Select either itemized open receivables or an account opening position for the same source debt. Do not post a whole account opening balance alongside already posted open invoices. Carry source credits and outstanding fees exactly once, with their types preserved. A source total that already includes fees must not have those fees added again.

**Detailed-history mode is optional.** Use it only when receipt identity, event coverage and allocations are sufficiently complete for deterministic automated reconstruction and the resulting balances match the source controls exactly. It is not a prerequisite for ordinary onboarding. A later upgrade from snapshot to detailed history must explicitly retire/reconcile the opening position in one reviewed change.

The mode, evidence, cutoff and posting-versus-history classification are explicit per account. No unexplained residual, invented payment, write-off or generic balancing adjustment may be created to force parity. A supported opening position directly represents a source balance; it is not a plug calculated from conflicting incomplete history.

### Automated account-balance gate

For every account in the source scope, the system must establish a unique identity mapping and a complete source balance control at the same cutoff as the target opening position. Compare gross amounts due and unapplied credits separately, plus net balance and late-fee components where separately exposed. Source definitions must be normalized consistently so fee-inclusive totals are not compared with fee-exclusive totals.

All comparisons use integer minor units with **tolerance zero**. Source and target account sets must match after explicit identity mapping, including zero-balance and credit-balance accounts. A positive-balance-only report cannot prove that omitted accounts are settled. Missing accounts, unknown currency, duplicate mappings, incomplete pages, stale cutoffs or missing balance controls fail the gate; absence must not become zero by default.

Produce a reconciliation row for every account: source IDs, target ID, cutoff, currency, balance source/evidence, source and target due, credit and net balance, differences, opening-position mode and automatic status. Also check account counts, total due, total credits and net totals. Offset differences across accounts must never pass.

Run the same check in staging and again after live apply against the imported baseline. If the target has post-cutover native activity, compare its current balance to the validated opening balance plus separately identified subsequent debits, credits and collections. Do not compare a changed live balance directly to an old source snapshot or erase later activity to make it match. A source delta replaces/reconciles the same opening position exactly once.

An account passes automatically only when identity, source coverage, cutoff and all applicable amount controls pass. No staff record-by-record confirmation is required for passing accounts. An account mismatch remains blocked until the underlying mapping/data or actual source control is corrected and the automatic comparison passes again. Staff approval, a manual handoff or a matching grand total cannot waive the balance gate.

### Required controls

- Verify invoice remaining per invoice, account totals per account and aggregate receivables separately. Compare credits and fees separately even if net totals match. Include settled accounts whose prior imported debts must close.
- Count receipt money once; sum its allocations separately. Verify `receipt amount = invoice applications + fee/proposal applications + unapplied remainder`, with explicit treatment of refunds/reversals and currency. Do not infer allocation from a coincidental sum.
- Compare sales by order/charge date, collections by actual receipt date, refunds by refund date and delivery volume by fulfillment date. Preserve definitions and filters for each control.
- Distinguish gift-card sale/issuance, gift-card redemption and merchandise sale. Preserve the original amount and current balance independently. Imported balances must not generate fresh sale revenue or issuance notifications.
- Preserve actual paid-on dates, check numbers as text and custom method meaning. “Online” captured summary text is not proof of card tender or payment date. Do not use order/delivery date as a fallback paid date.
- Keep positive payments, negative payment rows, write-offs, credits, canceled tickets and refunds in separate review classes. An invoice refund total or cancellation label is not sufficient evidence of cash returned.
- Keep note-only deposit claims as unverified claims linked to source text. Confirm original receipts or an owner-reviewed adjustment before affecting the event balance.
- Do not net currencies. Use minor units appropriate to the declared currency. No unexplained cent discrepancy is an automated pass.

## 7 Target gaps and required product work

Static source review establishes models and behavior at the pinned revision. It does not certify UI behavior, backup coverage or data completeness in a deployed shop.

| Work item | Finding | Required implementation |
| --- | --- | --- |
| Reusable onboarding importer | Historical internal sync script is absent from clean product tree | Vendor adapter, versioned package validation, preview and admin reviewed apply; fresh-tenant initialization and multi-location crosswalk |
| Historical data archive | Existing raw/report/reference tables cover selected areas | Generic typed source records, relationship/asset index, per-field provenance and preserved unknown fields; searchable customer/order/proposal views |
| Customer profile extensions | Current base customer schema lacks the observed notes/discount/tax and marketing evidence set | Explicit profile fields or typed extensions plus usable customer view; separate contact preferences and suppression |
| Native receipt and allocation model | Existing order payments and imported activity have different semantics | Non-posting source receipt/allocation evidence linked to existing financial effects; dedicated reviewed reconciliation for money changes |
| Gift-card migration | Create sets balance=amount; simple card table lacks full event history | Import face value and remaining independently; source event ledger, code collision handling, liability parity, zero/void handling and nonempty restore test |
| Recurrence fidelity | Fixed-day monthly/quarterly/yearly generation | Calendar rules, end dates, skipped/processed occurrences, recipient/order template and a preview of future dates; activation after review |
| Catalog and stock | API carries six basic fields; base schema also has subtype | Variants/options, images/descriptions, availability, distinct tax/reporting/website categories, stock snapshot and opening movements |
| Proposals | Basic headers, sections/items, payments, contracts and image support exist | Import multi-location timelines, recipes/varieties/costs, schedules/refunds and original accepted documents without rewriting quotes |
| Promotions loyalty reminders | Some source event/reminder fields and campaign history tables exist | Preserve program/rule snapshots, consent and send states; activate only equivalent supported workflows |
| Website preservation | Basic CMS/gallery structures exist | Page metadata/navigation/redirect mapping, theme/config archive and eligible asset retrieval; separate website rebuild/cutover |
| Backup and restore | Existing backup schema enumerates optional data | Add every new archive/mapping/evidence table and original asset; validate nonempty restore and existing backup compatibility |

Do not treat an empty optional table as proof a migration path supports nonempty records. In particular, the earlier recovery work encountered an empty legacy gift-card schema; that compatibility case does not establish successful restore of customers' actual gift-card liabilities.

### Proposed persistence

Add `migration_runs`, `migration_files`, `migration_source_records`, `migration_entity_links`, `migration_relationships`, `migration_assets`, `migration_exceptions`, `migration_reconciliations`, `migration_actions` and a field-provenance representation. All carry tenant/source scope, provenance and batch identity. Use immutable capture versions, scoped uniqueness and audit history; current mappings point to reviewed versions. Add typed operational extensions where needed rather than hiding usable liabilities in arbitrary JSON.

The historical viewer must search source order number, customer/contact, recipient, SKU, proposal title, event date and document type subject to permissions. Each result opens its record and related entities. Show “Imported from Floranext,” captured/as-of dates, completeness status and original-versus-current values. Preserve custom/unmapped fields in an expandable labeled section. Use existing customer/order/proposal navigation when linked. Allow export of original and normalized data. Archived fields must remain available when a feature is disabled.

## 8 Migration workflow and cutover

### Operator flow

1. Select customer/business and locations; choose scope and source features.
2. Upload authorized exports and documents; show recognized formats and missing required datasets.
3. Validate field types, report basis, source identity and coverage. Show human-readable counts and gaps.
4. Review source-to-target mappings, similar customers, custom tenders, statuses, assets and unsupported fields.
5. Preview actions grouped as Import for use, Preserve as history, Reconnect, Exclude, or Needs review. Show balances before/after and operational commitments.
6. Import into an isolated staging tenant and run all identity, coverage, balance and side-effect checks automatically. Route only failed or ambiguous cases to staff; preserve noncritical historical gaps as informational notices. All account-balance exceptions must be resolved and rerun successfully.
7. Present a single migration summary showing automatically matched accounts, exact balance controls, open commitments and remaining nonfinancial decisions. Use automated regression fixtures for routine historical cases; customer record-by-record review is not a standard step. Restore a backup and validate it automatically.
8. Agree cutoff, final source capture, overlap ownership and order-number strategy. Apply only the reviewed package to the correct tenant.
9. Verify live displays and operating controls. Enable individual integrations/schedules only after review. Deliver the archive, handoff lists and coverage certificate.

### Exception-only verification

Validation is exhaustive; manual review is selective. Automatically accept rows with unambiguous source identifiers, compatible schema and successful controls. Reuse reviewed mappings for unchanged formats and custom payment labels. Never ask the customer to reapprove unchanged accounts or verify missing historical metadata that does not affect the authoritative opening position.

The review screen shows actionable exceptions first, grouped by cause, with source evidence and a proposed correction when deterministic. Exact matches remain in a downloadable reconciliation report. A single migration-level approval covers passing records and selected resolved exceptions; no per-account approval or historical-receipt signing is required. Unknown or changed mappings do not become automatic matches merely to reduce the queue.

Track automatically passed account count, exception account count, exception reason, balance differences and customer review time. Report the automatic-pass percentage only over a known complete account set. Do not promise a specific percentage before source discovery. The design target is zero manual record review for clean migrations.

### Safe preview and apply

Proposed states: discovered, captured, normalized, validated, staged, reviewed, applied, verified, or held. Preview must not send emails/SMS, print, relay wire orders, capture/refund cards, generate fees, run recurring orders, change inventory or mark deliveries. Production apply must be a dedicated migration operation, not ordinary checkout/issue-card endpoints with side effects.

Bind reviewed apply to tenant, administrator, target version, package digest and current affected data. Use stable per-source keys for retries and immutable source versions. An identical package must be a no-op. An edited source record must create a reviewed new version, not duplicate an order or override newer POS activity. When no source native ID exists, capture-overlap deduplication needs evidence and a manual ambiguity path; do not use amount/date/name as unique identity.

Use bounded transactional batches with checkpoint/resume. Each batch must record inserts/links/holds and applied target IDs. Validate again inside the transaction; stale preview, role loss, duplicate identity, backup failure or write conflict aborts the batch. Create a fresh validated backup before live apply. This audit provides no live apply authorization for a future customer's production data.

Rollback must reverse only migration-owned additions/mappings that can safely be reversed, with dependency checks. Preserve post-cutover sales, payments, edits and deliveries. Do not restore an old whole database over active operations as a routine rollback. A full disaster restore requires a separate plan that accounts for later transactions.

### Cutover controls

- Capture the full baseline, then new and modified records through the agreed timestamp. Changed old invoices, refunds, credit activity and proposals must be considered; filtering only new order numbers loses later edits.
- If reliable modified timestamps are unavailable, use overlapping reports/full relevant snapshots and an operator change log. Record the residual uncertainty and reconcile all P0 balances/commitments.
- Define exactly which system owns new orders, new payments, recurring occurrences and inbound wire/web orders during overlap. Record cutoff in local and UTC time with timezone. Pause or redirect the appropriate source workflows only as part of the authorized cutover.
- Preserve original full order references in a source namespace. If continuing numbers, initialize above both source and existing target issued numbers and test collision handling. Alternatively use an explicitly approved new sequence with original references visible/searchable.
- Review every open delivery/pickup, active event, unpaid balance, credit, card liability and due subscription occurrence. Confirm reminders, fee jobs and outbound notifications start from the agreed boundary rather than replaying history.
- Keep Floranext access until scope, coverage, archive retrieval, restoration and live parity are accepted. Do not promise a cancellation date based only on an export download.

## 9 Acceptance tests and release gates

The importer is not implemented by this document. The following tests are requirements for delivery, not claims of passing executions. Use fictional fixtures in source control; customer source records and backups stay private.

| ID | Test | Required outcome |
| --- | --- | --- |
| A01 | Same native ID in two tenants/instances; same name/email for two customers | No cross-tenant collision or automatic merge; separate source namespaces |
| A02 | Customer ID differs from house-account profile ID; guest with missing email | Correct explicit crosswalk; guest remains findable; no fake registered account |
| A03 | SKU/check/code with leading zeros; Unicode and multiline card text | Exact text survives import, search/export and appropriate print views |
| A04 | Missing tax versus confirmed zero; historical rate differs from current | Preserve unknown/zero and original tax; no silent recomputation |
| A05 | One check covers three invoices; split tender; several receipts aggregate on one invoice | Money counted once; explicit allocation/tender links and actual paid dates |
| A06 | Same date/amount/check reused; duplicated report rows; native receipt ID absent | Ambiguities held; no fingerprint asserted as a native ID; no false deduplication |
| A07 | Partial payment, account-level credit, write-off, waived fee, canceled ticket, actual refund | Correct typed history and remaining amounts; no fabricated cash return |
| A08 | Source report charge/payment basis and order/delivery date filters differ | Separate controls with matched definitions; mismatch cannot be marked reconciled |
| A09 | Opening snapshot plus full historical events | Informational history does not add balance/revenue; changing modes reconciles opening position |
| A10 | Gift card face value 100, remaining 35; zero card; void card; duplicate code | Correct remaining and status, no fresh issuance; collision held; liability parity |
| A11 | Loyalty expired/negative/adjusted balance; rule conversion unavailable | Preserve original points/rules; no unauthorized cash/store-credit conversion |
| A12 | Monthly Jan 31, leap day yearly, quarter end, skips, end date, processed upcoming order | Calendar/exception semantics preserved or activation held; no duplicate occurrence |
| A13 | Multi-location proposal, custom charges, note-only deposit, paid deposit and refund | Quote/contract and schedules preserved; no payment synthesized from notes |
| A14 | Product variants, price increments, disabled item, multiple categories and stock | Semantics/availability survive; stock not reset by history import; unsupported fields visible |
| A15 | Unsubscribed/unknown email, SMS opt-out, future campaign and reminder send state | Suppression preserved; import causes zero outbound sends or replay |
| A16 | Missing file, expired image URL, licensed asset, malicious HTML/CSV formula/path | Missing/rights status explicit; safe display/export; no path traversal or active content |
| A17 | Missing pagination, permissions, month/status, known total or source row | Coverage remains partial; unknown source denominator cannot produce a percentage-complete claim |
| A18 | Identical rerun, interrupted batch, changed source, concurrent native POS update | Retry is idempotent; resume safe; conflict is held; newer POS activity preserved |
| A19 | Source closed vs delivered vs financially settled statuses | Independent fulfillment/payment state; no status-based assumptions |
| A20 | Per-account/card/proposal differences offset in aggregate | Per-entity mismatch blocks affected module even if grand total matches |
| A21 | New archive tables/assets plus nonempty cards restored to another machine | Counts/hashes/relationships/balances match; archive view works without Floranext access |
| A22 | Staff at wrong location; restricted notes, signatures and check details | Permission enforcement on views, search, attachments and export |
| A23 | Apply/rollback after new POS collection and delivery | Later activity preserved and audited; no blanket database replacement |
| A24 | New/incremental order after cutoff, old changed invoice, incoming wire retransmission | Ownership boundary respected; no duplicate fulfillment/payment/network relay |
| A25 | Thousands of clean accounts with unique IDs, complete controls and exact balance matches | Automatic pass for every qualifying account; no individual customer approvals or historical invoice review |
| A26 | Two accounts differ by opposite one-cent amounts while overall total matches | Both fail; no rounding tolerance, offsetting or approval override |
| A27 | Historical payments have missing dates/checks/allocations but complete source opening controls exist | Snapshot balances pass when exact; history remains informative with gaps; no forced receipt reconstruction |
| A28 | Source has positive, zero and credit accounts; one account/page omitted | Complete account-set comparison fails; omitted account is not assumed zero |
| A29 | Source-backed account opening position or complete itemized balances; historical invoices also present | Each debt/credit/fee counted once; historical invoices do not become duplicate collectible debt |
| A30 | Target receives a native payment after cutoff, then parity check or source-delta rerun | Opening baseline reconciles independently; later native activity survives; source delta applied exactly once |
| A31 | Reviewer accepts an unresolved balance exception or attempts a generic balancing adjustment | Completion remains blocked; only corrected source-backed data and passing reconciliation can resolve it |
| A32 | Repeated unchanged capture and previously reviewed mappings | Automatic reuse/no-op; no repeated customer verification; changed/ambiguous mappings alone are held |

### Go-live gates

All mandatory domains have a disposition; the complete source account set is mapped; every migrated account passes the automated zero-tolerance balance gate at the agreed cutoff, with due, credits and applicable fee components reconciled separately; all account-balance exceptions are resolved. This balance requirement cannot be waived through owner acceptance or a manual handoff. Other P0 operational commitments must be actionable through supported workflows or an explicit reviewed handoff. There must be no duplicate financial effects or unplanned external side effects; history/source IDs remain searchable; backup restore, permissions and tenant isolation checks pass. Optional nonfinancial historical gaps can be accepted once with their practical consequences. Routine passing records require no individual customer verification.

Use readiness by module: Ready for operational use; Preserved as history; Ready with manual handoff; or Blocked. Any account with an unmatched or unverified balance is Blocked. A successful parse, zero runtime errors or matching overall sales total is insufficient for “full migration complete.” Missing optional historical tender metadata alone must not block an independently verified matching opening balance.

## 10 Implementation sequence

| Release | Scope | Exit condition |
| --- | --- | --- |
| 1 Automated balances and preservation foundation | Source account controls and identity mapping, snapshot opening positions, zero-tolerance reconciliation, non-posting history, package/coverage validator, exception-only review and complete backup | Clean accounts pass automatically; every migrated account exactly matches; missing historical receipt detail does not require reconstruction; unsupported fields remain readable |
| 2 Core operational onboarding | Customers/addresses, catalog basics, full available order history, open fulfillment, itemized source receivables where complete, and safe preview/apply/resume/rollback | Clean and existing tenant dry runs; complete automated account parity; minimal customer review; no duplicate debt or money effects |
| 3 Customer commitments | Usable gift cards, loyalty handling, exact recurrence, proposals/deposits/schedules/contracts and stock | Liability and future-date parity; nonempty restore; no duplicate collection/generation |
| 4 Marketing website and configuration | Consent/suppression, campaign/reminder preservation, rich catalog/media, website content/redirect mapping, staff/configuration handoffs | Customer-reviewed coverage and reconnect plan; no automatic reactivation |
| 5 Supported migration service | Guided onboarding, format/version fixtures, customer acceptance packet, monitoring and recovery procedures | Repeatable migrations across more than one real customer and source feature combination |

If a new customer's P0 module falls in a later release, deliver that extension or a reviewed manual handoff before switching them. Release order is not permission to leave active liabilities inaccessible.

## 11 Customer acceptance packet

Provide a summary with actual source instance/location, cutoff, package revision and target revision; source totals versus captured/linked/preserved/held counts; the complete automatically generated per-account balance comparison with zero tolerance; automatic-pass and exception counts; financial controls by card/event; complete upcoming-work handoff; file/asset inventory; excluded/unavailable information and reasons; reconnect instructions; restore verification; and readiness by module. Include a portable machine-readable package and readable history access. The customer can retrieve their records without an active Floranext account.

Capture acceptance of specific scope and gaps. Use factual language: “1,200 of 1,200 source customer IDs captured; 18 missing phone values retained as unknown” or “source denominator unavailable; completeness unverified.” These figures are illustrative only. Do not say “100 percent migrated” for rows whose original source count or field coverage is unknown.

## 12 Remaining verification register

Before offering a guaranteed full-service migration, resolve the following on at least one tenant that actually uses each feature:

- General order/product export existence, headers, row/status limits, source stable IDs and changed-record coverage.
- Customer export coverage of notes, tax/resale/discount/marketing/address-book fields and reliable complete supplementation.
- Native receipt IDs, explicit partial/multi-invoice allocations, account-level credits, write-offs and card/processor reference access.
- Nonempty gift cards and redemption adjustments; loyalty balances, rules and expiry records.
- Nonempty standing/subscription rules, end dates, package commitments and future/processed occurrences.
- Both legacy and advanced proposal variants: full recipes, locations, payment schedules, refunds and signed originals.
- Complete owned-media retrieval, gallery/product/proposal associations, rights and stable historical document availability.
- Route history, estimates/units, failed attempts and proof attachments; signature availability remains unverified.
- Campaign content/audiences/status, channel-specific opt-outs, suppressions, reminders and coupon usage.
- Website metadata/redirects, nonsecret configuration and any separately hosted accounting, timeclock, payroll or payment records.

Use the supplied discovery register per customer. A zero/empty sample in this audit closes none of the nonempty migration tests.

## 13 Sources

Public documentation supports feature discovery, not export guarantees. Live session-bearing URLs and personal records are intentionally omitted. Product source references are pinned to the revision reviewed above. The evidence CSV provides a reusable source index.

- **S01 — Live Floranext inspection**: Authorized Garden Gate desktop session. Module menus, customer profile tabs, complete existing account statement, recurring-order grids, gift-card grid, product list/detail, proposal list/detail, delivery queue, Sales Tax Report/filter controls. No exports or source mutations.
- **S02 — Current product source**: https://github.com/Strata-Development-Platform/Flower-Shop-POS/tree/629767f3a1c3368a7241fd5f49529a05feb1aee5. Reviewed src/schema*.sql, src/import_payment_activity.py, src/import_receivable_balances.py, src/init_clean.py, app/db_schema.py, app/main.py, app/imported_payments.py, app/backup_schema.py, docs/features.md; tree enumerated. Static review, not runtime certification.
- **S03 — Current payment recovery plan**: Garden-Gate-Remaining-Payment-History-Plan-2026-11-20.md. Separate archive summaries, report activity and source receipts; actual paid dates and check numbers; complete pagination and identity guards.
- **S04 — Existing capture specification**: Floranext-to-Flower-Shop-POS-Capture-Spec.md. Field/source baseline and prior reconciliation cases; internal sync command is not available in current clean product tree.
- **S05 — Prior archive and repair plans**: Floranext-Order-History-Archive-Plan.md; Garden-Gate-Payment-Repair-Review-2026-11-20.md; Floranext-to-Flower-Shop-POS-Master-Prompt.md. Historical project evidence; dated account counts and cutoffs must not be reused as universal customer migration controls.
- **S06 — Customers**: https://support.floranext.com/kb/article/55-customers/. Customer CSV export and profile/recipient/discount workflow.
- **S07 — Managing Inventory**: https://support.floranext.com/kb/article/90-managing-inventory/. Stock tracking and inventory CSV/Excel export.
- **S08 — Gift Cards**: https://support.floranext.com/kb/article/44-gift-cards/. Gift card sale, card record and redemption are separate steps.
- **S09 — Standing Orders**: https://support.floranext.com/kb/article/34-subscription-standing-order-process/. Schedule and generated orders; processing includes delivery/message/payment review.
- **S10 — Subscription Flowers**: https://floranext.happyfox.com/kb/article/87-subscription-flowers/. Website packages, pricing, frequency/duration and terms.
- **S11 — Creating a Proposal**: https://support.floranext.com/kb/article/110-creating-a-proposal/. Multiple locations/dates, item photos, components/varieties, inspiration and markup.
- **S12 — Proposal documents**: https://support.floranext.com/kb/article/112-email-and-printing-proposals/. Proposal and receipt prints; shopping lists and worksheets contain production detail.
- **S13 — Proposal payments**: https://support.floranext.com/kb/article/111-payments-refunds/. Payments, scheduled payments and refunds.
- **S14 — Mileage Report**: https://floranext.happyfox.com/kb/article/299-mileage-report/. Route, driver, stop and mileage report; distance is calculated from routing, not proof of actual driving.
- **S15 — Customer Reviews**: https://support.floranext.com/kb/article/43-customer-reviews/. Private feedback, reviewed status, reply preference and attached photo references.
- **S16 — Occasion Reminders**: https://support.floranext.com/kb/article/46-occasion-reminders/. Annual order-related reminders and configurable lead time.
- **S17 — Marketing Report**: https://support.floranext.com/kb/article/47-marketing-report/. Exported sender/product/recipient/occasion purchase report.
- **S18 — Delivery Charges**: https://support.floranext.com/kb/article/12-delivery-charges/. ZIP/postal, distance and region-based delivery pricing.
- **S19 — POS Settings**: https://support.floranext.com/kb/article/18-pos-settings/. Order settings, timing preferences and designer/driver staff configuration.
- **S20 — Vendor website feature inventory**: https://floranext.com/theme-demos-landing/. Documents optional website areas such as pricing controls, SMS, SEO, blog and analytics; availability is plan-specific.
- **S21 — Time tracking FAQ**: https://support.floranext.com/kb/article/170-how-can-i-track-my-employees-time/. Published FAQ says Floranext does not offer native timeclock/payroll; verify tenant additions and external sources.
- **S22 — Desktop and iPad features**: https://support.floranext.com/kb/article/120-what-features-are-available-in-the-app/. Documents optional loyalty points and desktop-only workflows; loyalty is not observed in this tenant.
- **S23 — Sales report guide**: https://support.floranext.com/kb/article/40-daily-sales-reports-sales-reports-and-sales-report-summary/. Daily, ranged and summary reports; capture each report basis and filters.
