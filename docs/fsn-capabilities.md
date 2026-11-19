# Flower Shop Network API coverage and useful next steps

Reviewed November 19, 2026 against the shop-provided **FSN JSON API Documentation, last updated April 5, 2023** (13 pages). This is the available contract, not a claim that FSN has published no newer functions. FSN's public [POS integration page](https://florist.flowershopnetwork.com/pos-systems/) directs developers to request its API development kit. Confirm additions with FSN before implementing undocumented calls.

## Florist delivery-area lookup

`RelayUtil.apiSearchFlorists` accepts city, two-letter state/province, ZIP/postal area and optional `orderAmount`. FSN recommends supplying city, state and ZIP together. US ZIP+4 is reduced to five digits; Canadian postal codes use their first three characters. The amount excludes florists whose minimum exceeds it.

The contract returns one `searchResult` array, with no documented page, cursor or total. The POS now processes the entire response within the existing transport size limit, deduplicates IDs conservatively, preserves preferred/blocked flags, and omits blocked florists from Wire-Out choices. It does not restrict results to florists physically located in the recipient's city or ZIP: a shop elsewhere may serve that area.

The Wire-Out amount is **product total after discounts + delivery + tax**. The shop's wire fee, tips and credit fee are retained locally. Both checkout lookup and saved-order routing use this same amount. Changed recipient address or relay amount invalidates a prior choice. Saved routing selections require a fresh lookup when edited. Before sending, the server repeats the provider lookup for the selected florist and current amount.

FSN does not document a street-address, radius, delivery-date, real-time capacity or delivery-area polygon filter for this call. Therefore the UI describes matches as FSN delivery-area results rather than promising guaranteed street-level delivery. International florist lookup is not documented; the send function separately supports international routing. Do not invent request fields, local-radius exclusions or pagination parameters.

## Documented functions and current POS coverage

| Function | What FSN exposes | Current POS coverage / opportunity |
| --- | --- | --- |
| `API/ForeignSystem.apiGetPosToken` | Exchange shop credentials for a persistent token | Implemented in Wire Service settings; tokens persist in the shop database, separately per environment. Credentials are not needed on every request. |
| `API/Token.apiCheck` | Check token validity | Implemented connection test. A future health panel could expose the last successful check and actionable failures without showing the token. |
| `RelayUtil.apiSearchFlorists` | Potential filling florists, contacts, locations, preferred/blocked flags and minimum-order filtering | Implemented directory and Wire-Out selection; full results retained. Preferred and blocked flags are read-only in this contract. |
| `RelayOrder.apiReceiveOrders` | Orders waiting for acceptance/refusal, including resend and contact messages | Implemented polling, persistent alerts and inbox review. Resend/contact messages already appear in review. This is an incoming queue, not a complete historical export. |
| `RelayOrder.apiGetOrder` | A known sent/received order's details, status, completion date, fill value, charge/payout, currency, split, products and optional product metadata | Used for order verification/status recovery and hourly outbound status refresh, with delivered notifications and Orders list status. Useful expansion: a refreshable provider detail panel and status/problem queue for all known FSN references, with clear differences from the POS record. |
| `RelayOrder.apiAcceptOrder` | Accept queued order with accepting person's name | Implemented approval and audit trail. |
| `RelayOrder.apiRefuseOrder` | Refuse queued order with person's name and reason | Implemented provider refusal and rejection history. This is not a documented cancellation method for an already accepted or sent order. |
| `RelayOrder.apiSendOrder` | Send order with optional receiving florist; omit it for provider routing | Implemented automatic dispatch after full payment, automatic or selected-florist routing, provider amount, duplicate-send protection and verification of uncertain results. |
| `RelayOrder.apiConfirmDelivery` | Delivery confirmation with optional recipient/signature text, date/time range, internal comment, sending-florist comment and email flag | Current synchronization submits order ID, delivery date/time and `send_email=0`. Useful expansion: staff-reviewed recipient name and separate internal/sending-florist notes, with an explicit email choice. Photos and signature images have no documented upload parameter. |
| `MyfsnProduct.apiLoadProductData` | Website product name, description, image URL, arrangement recipe and up to three prices | Allowed by the transport but no dedicated lookup/UI. Incoming `fsnProductData` is currently not retained in the sanitized item projection. Highest-value expansion: designer reference panel showing recipe and photo, preserving the order's actual agreed price. |

## Recommended sequence (planning only)

1. **Designer product references.** Retain only documented product ID/name/recipe/image/prices from incoming `fsnProductData`; use product lookup when the ID is known and embedded data is absent. Show image and recipe beside order items. Cache safe metadata, validate image URLs and avoid server-side arbitrary URL fetches. Never overwrite charged prices with current catalog prices.
2. **FSN order health and status.** Refresh known references, surface provider `Problem`/`Cancelled` states and completion dates, and retain a change trail. Provider cancellation must not automatically issue a customer refund or overwrite a staff-edited POS ticket. The existing local order history is not an API-wide FSN history search.
3. **Richer delivery confirmations.** Review recipient name, actual time and two distinct comment fields before submission. Explain that the internal comment is not sent to the sending florist. Keep notification email opt-in and retries idempotent. Preserve actual photos/signatures as POS proof; the documented API accepts signature text, not image uploads.
4. **Settlement review.** Extend existing separate FSN ledgers with `orderSplit` and current provider charge/payout details. Compare recorded expected amounts with statements or manually entered settlements. The supplied contract has no settlement-statement download or payout-transaction endpoint; order details alone do not establish that money was received.

## Items to confirm with FSN

- A newer specification and development fixtures for delivery eligibility, pagination (if any), date/capacity constraints and international florist lookup.
- Whether `RelayOrder.apiGetDeliveryConfirmation` is supported and its exact schema. Its name is allowlisted locally, but the supplied 2023 PDF does not describe it and the POS does not call it. Do not present it as an implemented or verified capability.
- Any supported post-acceptance cancellation/change/message workflow, full order-history search, preferred/blocked updates, settlement export, webhook/push subscriptions or proof-image uploads. None is defined in this supplied contract.

Canadian web orders can include uncaptured payment-card data in provider responses. Continue discarding raw card/CVV fields and retaining only the existing external-payment-required indicator; do not include provider payloads in logs, tickets or new reference panels.

## Validation for this change

Automated fixtures cover more than 100 florist results, invalid/duplicate IDs, blocked flags, US/Canadian address parameters, combined relay amount, stale asynchronous results, address/amount invalidation, saved-selection rechecks, and sending to a florist past the old cutoff. These are contract-based tests; no real provider order was sent or customer email triggered. A development-environment test with FSN is still needed to verify actual network coverage for representative recipient addresses.
