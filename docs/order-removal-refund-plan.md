# Order removal, refunds and House Account reversals

Status: implementation specification. The product implements guided removal for verified native orders with original-tender refunds, explicit House Account reversals and restored redeemed store credit. Imported/provider-paid evidence, cross-branch payments, write-offs and unresolved linked late fees remain blocked for Accounting review. Processor refunds are completed externally and recorded with references; no automatic processor refund calls are included.

Reviewed against product main `6acbad7a8acfcbed95aae6e09eecfd0f2ffc99be` on November 24, 2026.

## Goal

Choosing Delete order must explain exactly which refund or account reversal will be recorded, the original payment method, the money to return and the resulting customer balance. One guided workflow should replace the current separate refund-then-delete steps. Account balances must reconcile without staff performing manual ledger corrections.

The customer-facing result is that the order leaves normal work queues. Posted tickets, original charges, payments, refunds, delivery evidence and audit history remain accessible to authorized users. A deletion action must never fabricate proof that cash or card money was returned.

## Current behavior and gaps

The existing Delete order confirmation only says that recorded payments and refunds stay in Accounting. The server blocks deletion when recorded financial activity has not been fully refunded. Refunds are entered separately by payment or invoice collection. A fully refunded order is marked removed and retained for Accounting; a ticket with no recorded financial activity can be physically deleted.

Existing checkout refunds already link to the original payment, use integer cents and protect retries with request keys. House Account collections have their own refund adjustments and proportional fee/tax calculations. Unpaid account charges and returning actual money are different ledger operations.

Implementation references:

- `app/main.py`: `delete_order`, `save_order_refund`, `has_recorded_financial_activity`, `status_change_error` and order-detail capabilities.
- `app/order_refunds.py`: `refundable`, `refundable_collections`, `record`, `record_collection`, `can_cancel` and retained-removal records.
- `app/static/app.js`: Delete order handler and `issueOrderRefund` dialog.
- `app/receivables.py`: invoice balances, collections, refunds, write-offs and verified historical evidence.
- `app/location_api.py`: collection refunds, store-credit restoration and dated tender activity.
- `app/store_credit.py`, `app/payment_type_report.py`, `app/financials.py`, `app/late_fees.py`: credit balances, tender reporting, canceled-ticket reporting and linked late fees.
- `tests/test_financial_order_safety.py`, `tests/test_recorded_activity.py`, `tests/test_store_credit.py`, `tests/test_bulk_order_status.py`: existing financial-safety coverage to extend.

Important integration gaps:

1. There is no combined server-calculated removal/refund preview or commit operation.
2. Receivables currently classify every non-refund invoice adjustment as a write-off. An order reversal needs an explicit type and reader changes; adding a new adjustment label alone would misclassify it.
3. Order-level collection refunds and Accounting collection refunds use different paths. Accounting explicitly restores store credit used as tender; the new shared workflow must apply that restoration consistently.
4. Canceled historical tickets are intentionally excluded from invoice and refund totals. New reversal events must reconcile with that exclusion exactly once while real tender payments/refunds remain reportable.

## Recommended first-release rules

| Situation | Entries and handling | Confirmation must show |
| --- | --- | --- |
| Draft with no posted charge or tender | Remove draft; retain a minimal deletion audit and reserved-number history. No refund. | No payment received. No refund will be recorded. |
| Posted unpaid order | Retain ticket and record an explicit order/charge reversal. No money-return entry. | Amount canceled, method/category and resulting amount due. |
| Unpaid House Account order | Reverse its charge, reducing the verified amount due by that order's outstanding balance. | House Account credit/reversal, customer and balance before/after. |
| Fully paid cash order | Reverse the order and refund each remaining original cash payment after confirming cash returned. | Cash to return, prior refunds and register impact. |
| Fully paid credit-card order | Reverse the order and refund remaining original card payments after verified processor/manual-terminal confirmation. | Card amount, original payment reference, external refund reference and completion state. |
| Partially paid order, including House Account | Reverse the order charge; refund money still retained against original tenders; clear unpaid remainder once. | Each money refund, amount due cleared and customer balance before/after. |
| Split tenders | Refund each original payment separately, capped by its remaining refundable amount. | One row per original payment and refund total. |
| Prior partial/full refund | Refund only the remaining eligible amount. Existing refunds are linked and retained. | Already refunded, remaining refund and any amount due cleared. |
| Store credit used as tender | Restore that amount to the same customer's store-credit balance once; cash/card components follow original tenders. | Store credit restored separately from money returned and receivables. |
| Check/custom payment type | Preserve the actual method and check/reference number. Require explicit completion evidence; unresolved or unsupported returns block completion. | Method-specific action and required reference. |
| Imported or uncertain payment evidence | Route to Accounting verification before a deletion plan can be committed. | Specific unknown/conflicting amounts and a link to the review record. |

House Account is a billing method, not evidence that money was received. Label its entry **House Account credit — order reversal**. Label actual money returns **Refund — Cash**, **Refund — Credit card**, or the exact original tender. Do not create a cash/card refund for an unpaid account charge.

The default is return money to its original payment method. Converting retained cash/card money into store credit is a separate future option requiring explicit customer/admin choice and an exact credit preview; it must not happen automatically on deletion. Restoring previously spent store credit is part of the first release.

Use authoritative payment/collection records rather than the ticket's printed payment-type label. If a House Account order was subsequently paid with cash, that payment's refund is Cash. Honor custom payment types and historical method references even if a type is now disabled. Do not infer Credit card from an ambiguous legacy label such as Credit without verified tender mapping.

## Guided admin confirmation

Keep **Delete order…** as the entry point. Open an accessible dialog titled **Delete order and record refunds**. An unpaid/draft variant should use **Delete order and reverse charge** or **Delete draft** as appropriate.

The dialog contains:

1. Ticket number, customer, fulfillment date and original total.
2. A server-calculated table: original payment, amount received, prior refunds, remaining refund, fees/tax included, completion requirement and reference. Show an explicit No refund required row when appropriate.
3. Order charge/reversal amount and unpaid amount cleared, separately from tender refunds. Show account balance and store-credit balance before/after as separate figures.
4. A required reason, such as duplicate entry, customer cancellation or entry error, with a free-text explanation.
5. The relevant completion acknowledgement: cash returned, card refund completed/reference, check/custom return confirmed, or account charge reversal only. Do not ask staff to confirm that money was returned for an unpaid charge.
6. Text explaining: the order is removed from active orders; the ticket, original payments and new ledger entries remain in Accounting. The dialog must disclose linked late fees, FSN restrictions and any blockers before the action button.
7. **Keep order** as the safe dismissal action; **Confirm refunds and delete order** for paid orders or **Reverse charge and delete order** for unpaid posted orders. Escape dismisses without posting anything, and focus returns to the entry point.

Example wording for a partially paid House Account order:

> Delete order 1042? This will record a $40.00 Cash refund, reverse the $100.00 order charge and clear the $60.00 still due. This order's amount due will become $0.00. The original ticket and payment history will remain in Accounting.

Show any other account invoices in the balance summary without changing them. After completion, show a durable receipt with the removal ID, each ledger entry, method, amount, refund reference and links to the retained ticket/customer ledger. Printing/emailing the receipt is optional and follows existing communication permissions.

## Amount and balance rules

Calculate all amounts in integer cents, never browser floating-point arithmetic. The server owns the preview and final calculation. A full-order removal reverses the original billed components, including recorded discounts, sales tax, delivery, customer-facing wire/card fees and tips, and returns remaining eligible collected amounts. Use recorded tax/fee amounts; do not recalculate using today's settings. Keep invoice-billed fees distinct from collection-added fees to avoid refunding them twice.

For a given original tender, the remaining refundable amount is the verified amount received less all completed refunds already linked to it. Split calculations by original payment/collection. Allocate rounding deterministically; the final refund must exhaust the exact remaining cents, including eligible collection fees and their recorded tax. Retaining part of a sale or fee requires a separate partial-refund/adjustment workflow; full removal must not silently leave retained revenue.

For simple examples below, $100 is the complete billed amount, with no additional collection fees, write-offs or prior refunds:

| Original state | New events | Final result |
| --- | --- | --- |
| House Account: $100 due, $0 received | Reverse $100 charge; no money refund | $0 due; $0 cash/card refund; no store credit created |
| House Account: $100 billed, $40 cash received, $60 due | Reverse $100 charge; refund $40 Cash | $0 due; $40 money returned |
| House Account: $100 billed, $100 card received | Reverse $100 charge; refund $100 Credit card | $0 due; $100 money returned |
| Cash $60 + card $40 paid | Reverse $100 sale; refund $60 Cash and $40 Credit card | $0 retained; two original-tender refund links |
| Cash $100 received; $25 already refunded | Reverse $100 sale; refund remaining $75 Cash | $100 lifetime refund; no duplicate $25 entry |
| $30 store credit + $70 Cash used | Reverse $100 charge; restore $30 store credit; refund $70 Cash | $0 due; store-credit balance rises $30; $70 money returned |

Do not both remove an invoice from the balance calculation and subtract its full reversal again. A retained canceled ticket plus explicit reversal events must produce one authoritative net result in every report. House Account refunds reverse collections and may reopen a balance in isolation; the combined charge reversal must prevent that from leaving a deleted invoice due. Store-credit restoration must not also create a second receivables credit.

For existing write-offs, adjustments, overpayments, customer merges, credit applications and edited balances, the preview must trace their provenance. Preserve unrelated customer credit and other invoices. Reverse only the selected order's net effect and linked allocations. Block ambiguous cases with a named Accounting task rather than assuming a balance or manufacturing a refund. Changes after preview require a new preview.

Late fees linked solely to the removed order need explicit previewed reversals and refund handling for any fees already paid. Do not remove account-wide or unrelated late fees automatically. If fee attribution cannot be proved, block completion with a specific fee-review link. The canceled order must not accrue new late fees.

## Recording and processor behavior

Cash and offline card/check handling requires an explicit acknowledgement of actual return. Recording a ledger entry is not a processor refund. With today's offline/manual workflow, card staff complete the refund on the terminal/processor first, then record the reference and completion in the POS. The UI must not claim that clicking Delete sends card money back.

Refunded money can exist even if later deletion completion is interrupted. Record each completed money return durably and idempotently, link it to the removal workflow, and resume with the remaining actions. Never roll back a real external refund or ask staff to issue it again because a later POS step failed.

Future integrated processors should use an outbox and per-payment idempotency keys, with pending/succeeded/failed/unknown outcomes. Do not call an external processor while holding a database write transaction. An uncertain timeout remains pending/needs reconciliation and blocks another refund attempt until queried. The order stays visible as **Removal pending** until all required refunds and reversals are complete; the success message must never imply completion early.

Paid orders already completely refunded can be removed after reviewing the existing refund references; no new money-return rows are posted. Refunds completed outside the POS must be matched to an original payment and recorded once with evidence, not automatically sent again.

## Proposed server contract and persistence

Use one shared domain service for order-detail refunds, Accounting collection refunds and order removal. Keep existing standalone refund functions available. The delete entry point orchestrates that same service so money, store credit and reports follow identical rules.

Suggested endpoints, subject to implementation naming:

- `POST /api/order/{eid}/removal/preview`: read-only calculation; returns order/customer identifiers, revision digest, original tender IDs/methods, remaining refundable cents, fee/tax breakdown, reversal lines, balance/credit before/after, external completion requirements, blockers and allowed actions. It must not post any ledger rows.
- `POST /api/order/{eid}/removal`: confirms the exact preview with a request key, reason, revision digest, administrator authorization and original-payment refund evidence. Returns completed or pending state plus durable entry IDs. Reuse the request key across network retries.
- `GET /api/order/{eid}/removal/{request_id}`: resume/status/receipt without creating additional work.

Retire mutation through the old `DELETE /api/order/{eid}` confirmation-only contract for posted orders. Either route it through the same service with a valid preview or reject it with instructions to preview. Direct API clients, status changes and bulk tools must not bypass financial checks.

Recommended persistence additions:

| Record | Required information |
| --- | --- |
| Removal workflow | Order, stable ticket reference, request key, digest, state, reason, requested/approved staff IDs, location/register, timestamps and final receipt |
| Charge reversal | Original order/charge/component references, explicit reversal kind, amount/tax/fee breakdown, workflow ID and posted timestamp |
| Tender return link | Original payment or collection ID, existing refund row ID, original method, principal/fee/tax cents, evidence/reference, completion state and workflow ID |
| Store-credit restoration | Original consumption link, customer/canonical account identity, restored cents, unique source key and workflow ID |
| Retained removal marker | Workflow link, removed timestamp and administrator; original posted data retained |

Reuse `checkout_refunds` and collection-linked refund records where they accurately represent money returned. Introduce a distinct order-reversal record/type rather than reusing `write_off` or a free-text credit memo note. Audit all readers of invoice adjustments before introducing additional kinds. Add schema migrations and reference/uniqueness constraints; enforce one finalized removal per order and one posting per refund/restoration key.

Final local posting uses a database transaction to revalidate permissions/session, account identity, invoice version, tender/collection/refund totals, credit applications, fee state and FSN state, then atomically save remaining ledger events, removal marker, audit and order version. A changed preview returns a conflict showing revised amounts. Concurrent collections, refunds, account merges and repeated clicks must never double-post or over-refund. Persist external money-return confirmations independently as described above so failed finalization can be safely resumed.

Deletion remains administrator-only. Staff may request the workflow and obtain scoped admin approval using the existing credential pattern without changing their session role. Require the proper selling location and register for tender activity; do not silently reroute a refund to the current terminal if the original collection belongs to another branch. Cross-location/mixed-branch refunds require an explicit reviewed workflow; block them in the first release when not supported.

Retained posted orders cannot be reopened by a status dropdown, reused for new payments, edited financially or restored without a new, explicit compensating workflow. Creating a replacement order is safer than undoing completed refunds.

## Reports, history and external orders

- Original payments remain on their original business dates. Refunds and reversals post on their actual shop-local business dates; do not rewrite closed prior periods.
- Tender closeouts, cash-drawer expected totals and payment-type reports subtract actual money returned once, using original tender. House Account charge reversals and restored store credit have separate non-cash categories.
- Sales reports show original sales and reversal activity on their respective dates, with recorded tax/component reversal details. Every view must agree on net sales, retained money and amount due. Existing canceled-ticket exclusion must not suppress or duplicate the new reversal activity.
- Customer history, account ledger/statements, House Accounts Due, refunds/cancellations, Accounting, global search and retained-ticket views expose the workflow and linked entries. Standard active-order lists hide finalized removals. Pending removals remain discoverable and cannot be collected or dispatched automatically.
- Invalidations must refresh invoice/account totals, cached House Accounts Due, statements, search, daily summaries and print views after each completed posting.
- For submitted or uncertain FSN/Wire-Out orders, preserve the current provider-resolution restriction. POS removal must not claim that FSN canceled the relay or returned provider charges. Resolve the provider's cancellation/charges before finalization, and include verified retained/refunded provider amounts in any required review. Do not add delivery confirmations or automatic provider actions to this feature.
- Do not replay or reclassify historical canceled tickets, fabricate old refund events, or change existing imported balances during rollout. Historical corrections remain evidence-based Accounting work.

## Implementation sequence

1. Add financial scenario fixtures and expected account/tender/report invariants. Inventory every reader of cancellation state, removal markers, invoice adjustments and store credit.
2. Implement the shared calculation service and read-only preview. Add explicit reversal types and report support, with fixtures proving no double exclusion. Use verified native orders first; ambiguous imports remain blocked.
3. Add durable removal requests, retry protections, shared refund/credit posting and atomic finalization. Reuse existing manual/offline refund recording; integrated processor automation is separate work.
4. Replace the browser confirmation with the guided dialog, server amounts, scoped admin approval, pending/resume feedback and linked receipt. Keep it usable in the fullscreen register with a bounded scrollable dialog and dismissible keyboard.
5. Connect all affected reports/cache invalidation; verify rollout on seeded demo data with no live refunds. Release only after the scenario matrix reconciles across ticket, customer ledger, receivables and payment-type closeout.

## Acceptance checks

- Preview/cancel/Escape never writes an order, refund, reversal, credit or provider request.
- All scenario-table results match in the retained ticket, customer ledger, House Accounts Due, statements, payment-method report and daily closeout.
- Split tenders and partial/prior refunds return only the exact unrefunded cents to each original tender; a fully refunded order produces zero additional money refund.
- A partially paid House Account removal clears its invoice due, returns retained money once and leaves other invoices/credits unchanged. An unpaid removal creates no cash/card refund.
- Store-credit tender is restored once, including mixed payments and retries; previously issued overpayment credit is preserved and not issued again.
- Recorded original fee/tax cents, disabled/custom methods and check references survive. Changing today's tax/card-fee setting does not change the previewed historical reversal.
- Concurrent payment/refund/merge, stale previews, repeated clicks, browser refresh and lost responses cannot duplicate or exceed amounts. Exact retries return the original result; changed payloads under the same key are rejected.
- External/manual refunds remain discoverable after failed finalization. Pending/failed/unknown outcomes never appear as completed; resuming does not repeat completed returns.
- Unauthorized/admin-expired/wrong-branch requests are rejected server-side. Direct DELETE, bulk status edits and canceled-state changes cannot bypass the service.
- Imported conflicts, unverified balances, linked late fees, write-offs and unresolved FSN sends give specific blockers; failed attempts leave balances and posted order state unchanged.
- Original tickets, financial rows and audit evidence remain available after removal. Past-period payment history and unrelated customer data are unchanged.
- Upgrade leaves existing canceled/imported records unchanged. Clean installs, schema migration, backup/restore and the existing financial safety/report tests remain compatible.

## Scope for the first implementation

Recommended defaults are full-order reversal, refunds to original verified tenders, restoration of store credit already spent, administrator approval and retention of posted history. No default conversion to store credit, automatic refund-method substitution, silent retained fees, bulk refunds or automatic FSN/processor refund calls. Those can be designed separately if needed. This document proposes the workflow; it does not authorize a real deletion, refund or accounting adjustment.
