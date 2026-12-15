# Flower Shop Network API coverage and useful next steps

Reviewed November 22, 2026 against the shop-provided **FSN JSON API Documentation, last updated April 5, 2023** (13 pages). This is the available contract, not a claim that FSN has published no newer functions. FSN's public [POS integration page](https://florist.flowershopnetwork.com/pos-systems/) directs developers to request its API development kit. Confirm additions with FSN before implementing undocumented calls.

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
| `RelayOrder.apiGetOrder` | A known sent/received order's details, status, completion date, fill value, charge/payout, currency, split, products and optional product metadata | Used for order verification/status recovery and hourly outbound status refresh, with delivered notifications and Orders list status. The order detail now includes a refreshable FSN reference panel for known inbound, archived FSN-Web/FSN-In, and sent outbound references. Provider status, completion date, alternate consumer phone, filling-florist contact, split and provider amounts are retained separately from the saved POS ticket. Problem/cancelled states and amount differences show review notices. |
| `RelayOrder.apiAcceptOrder` | Accept queued order with accepting person's name | Implemented approval and audit trail. |
| `RelayOrder.apiRefuseOrder` | Refuse queued order with person's name and reason | Implemented provider refusal and rejection history. This is not a documented cancellation method for an already accepted or sent order. |
| `RelayOrder.apiSendOrder` | Send order with optional receiving florist; omit it for provider routing | Automatic dispatch after full payment or a confirmed House Account charge/send, automatic or selected-florist routing, provider amount, duplicate-send protection and verification of uncertain results. |
| `RelayOrder.apiConfirmDelivery` | Delivery confirmation with optional recipient/signature text, date/time range, internal comment, sending-florist comment and email flag | Current synchronization submits order ID, delivery date/time and `send_email=0`. Delivery confirmation is intentionally unchanged at the shop’s request; no extra recipient names, notes or emails are sent. Photos and signature images have no documented upload parameter. |
| `MyfsnProduct.apiLoadProductData` | Website product name, description, image URL, arrangement recipe and up to three prices | Incoming `fsnProductData` is retained and displayed in inbox/order references. Order refresh can fill missing metadata through exact product-ID lookup. Recipes preserve line breaks; photos are cached locally when viewed. Website prices never replace the agreed price. |

## Wire-Out checkout and payment

Enter and price the products, complete the recipient details, then select a florist or auto-route through FSN. The standard Take Order form and the register's embedded Wire-Out screen use the same checkout.

| Payment type | Send requirement | Result |
| --- | --- | --- |
| Cash, Credit, Check | Record full payment | Automatically queues the relay; partial or missing payment waits. Selecting a tender alone does not record payment or charge a card. |
| House Account | Accept the popup showing the customer, exact account charge and send authorization | Automatically queues the relay immediately after the charge is saved; no customer payment or second send action is required. The account remains due. |
| House Account — Cancel | Decline the popup | Returns to the editable checkout with the customer, items and routing preserved. No order or account charge is saved and nothing is sent. |

The durable dispatcher checks the queue every two seconds. Provider response time and any routing/configuration error can delay completion; the ticket distinguishes queued, sending, sent and verification-required states. Reopening the ticket does not send it again. Cash, credit and check cannot bypass the payment requirement through the manual send endpoint.

Normal House Account tickets do not display a full-payment waiting message or a separate send-before-payment action. An older unconfirmed House Account ticket shows **House Account send confirmation required**; use **Correct payment type**, keep House Account selected and confirm the account charge/send. Confirmation is never inferred from a past account payment. An edit that changes the billed account or amount requires fresh authorization. Historical backups retain their dispatch hold.

### An FSN response needs verification

An unconfirmed response does not prove that FSN rejected the order. Check the provider's order history or contact FSN before retrying. If FSN received it, enter the verified FSN order number to link the matching original submission. If FSN confirms it did not receive the order, an authorized staff member can record the verification and choose **Pause and correct routing**. The POS keeps the order paused while staff correct the florist, routing, recipient address or phone; it will not automatically resend. Review the relay and explicitly send it when the details are correct. A paused order can still be linked to the original FSN order if it is found later, even after routing edits. House Account charges remain due and do not need a customer payment merely to send. No change to the POS can verify a missing provider order without checking FSN.

## FSN reference enrichment

Open a linked POS order and use **Refresh FSN details**. New incoming orders retain product metadata and alternate phone numbers automatically. Older orders require an unambiguous saved numeric FSN reference; the selected FSN environment must match. The API does not provide an API-wide order-history search.

The reference shows provider status and completion date, filling-florist contact/phone, alternate customer phone, fill value, expected payout, provider charge and split. Product ID, description, recipe and up to three website prices appear beside the arrangement photo. The shop's FSN Website Preferences map **Standard → Price 1**, **Premium → Price 2**, and **Deluxe → Price 3**; the POS displays those names alongside the price numbers. Unsupported/custom products explicitly show missing data. Product lookup requires an exact ID; the POS does not guess by name or scale recipe quantities by price tier.

The first saved designer reference is preserved. Later refreshes fill blank product fields, and signal changed product references without replacing a known recipe/photo. Latest provider amounts appear alongside the original expected payout in the Wire Service ledger. Refresh never changes orders, prices, invoices, payments, account balances, settlement receipts, delivery status, or acceptance/refusal decisions. Provider `Cancelled`/`Problem` states require staff review.

Photos use an authenticated same-origin endpoint, with HTTPS downloads restricted to the documented `cdn.atwilltech.com` image host; redirects and arbitrary URLs are not followed. Only verified PNG/JPEG/WebP images up to 4 MiB and 12 million pixels are cached. Pending orders can display the photo before acceptance; that view checks the active FSN environment, selling permission and location and does not accept the order. Photos already reviewed are retained with the accepted ticket. Missing or unsupported photos leave the recipe visible. Once loaded, photos and reference metadata are included in **Business and staff records** backups and remain viewable without an FSN connection. A photo that was never loaded cannot be recovered offline.

For FSN website orders, tickets retain the product name, an explicitly supplied selected option, and the separate floral recipe. They no longer copy the marketing description into the option field. Standard, Premium and Deluxe are recognized only when explicitly supplied as the option text; the POS does not infer a purchased option from matching reference prices. The pending review includes the supplied items, delivery, tax, discount and FSN order total before the accept action. Custom wire-in design instructions remain available.

No extra delivery-confirmation information is sent. The existing delivery-confirmation synchronization remains unchanged. The new enrichment uses only order/product lookup operations, never delivery, email, send, acceptance or refusal calls.

## Items to confirm with FSN

- A newer specification and development fixtures for delivery eligibility, pagination (if any), date/capacity constraints and international florist lookup.
- Whether `RelayOrder.apiGetDeliveryConfirmation` is supported and its exact schema. Its name is allowlisted locally, but the supplied 2023 PDF does not describe it and the POS does not call it. Do not present it as an implemented or verified capability.
- Any supported post-acceptance cancellation/change/message workflow, full order-history search, preferred/blocked updates, settlement export, webhook/push subscriptions or proof-image uploads. None is defined in this supplied contract.

Canadian web orders can include uncaptured payment-card data in provider responses. Continue discarding raw card/CVV fields and retaining only the existing external-payment-required indicator; do not include provider payloads in logs, tickets or new reference panels.

## Directory validation

Automated fixtures cover more than 100 florist results, invalid/duplicate IDs, blocked flags, US/Canadian address parameters, combined relay amount, stale asynchronous results, address/amount invalidation, saved-selection rechecks, and sending to a florist past the old cutoff. These are contract-based tests; no real provider order was sent or customer email triggered. A development-environment test with FSN is still needed to verify actual network coverage for representative recipient addresses.

## Enrichment validation

Fixtures cover incoming recipe/phone/split retention, rejection of sensitive/unknown payload fields, preservation of original financial rows and designer recipes during refresh, exact-ID fallback, legacy references, environment and location/role boundaries, authenticated image caching, allowed host/type/size checks, and records backup/restore. Browser review uses fictional records and a stubbed provider. No live FSN customer order is changed by these checks; live product availability remains dependent on FSN supplying the documented optional metadata.
