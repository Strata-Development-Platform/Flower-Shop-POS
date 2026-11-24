# Stripe payments: terminal and monthly statement implementation specification

Status: planning only. No Stripe credentials, readers, payment links, live charges or processor refunds are enabled by this change.

Reviewed against the product source and Stripe documentation on November 24, 2026. Provider details must be rechecked when implementing; pin a supported stable API/SDK version rather than copying a preview version from an example.

## Intended result

An administrator can enable Stripe for the shop, independently turn on payments at assigned card readers and payments from emailed monthly House Account statements, and test both before enabling live transactions. Staff use the existing Register, Take Order and House accounts due flows. Customers pay on a Stripe-hosted page. Successful payments update the existing customer ledger automatically, with a receipt and an auditable processor reference.

Every supported physical payment terminal must also let staff enter an amount and collect a payment directly on the reader for a paper or externally managed order, without opening this POS or creating a POS order first. This is an explicit first-release hardware requirement, not a later payment-only screen in the browser. Reader-originated payments must remain visible and reconcilable without being invented as POS sales or customer account collections.

The primary acceptance condition is matching balances with minimal manual verification: one successful processor payment creates one local payment receipt, with allocations that explain every cent. Neither a browser confirmation nor a terminal animation is proof of payment. Routine transactions reconcile automatically; uncertain results go to a visible recovery queue rather than prompting another charge.

## Recommended first-release decisions

| Area | Proposed default |
| --- | --- |
| Ownership | One installation/business uses its own Stripe merchant account. Funds belong to that shop; Strata does not receive or redistribute customer payments. All branches initially share that merchant and currency. |
| Account connection | Direct merchant credentials held by the backend, with a guided admin setup. Design a provider-account adapter so Stripe Connect can be added later without changing the ledger contract. |
| Terminal integration | Server-driven Stripe Terminal for POS orders, plus on-reader standalone amount entry on every supported device. Require both capabilities for the actual merchant/country/configuration. |
| Orders outside the POS | Staff enters the amount on the physical reader. Sync a standalone/external payment receipt; no POS order, customer lookup or browser session is required to take payment. |
| Emailed payment links | A revocable POS account-payment URL opens a current-balance review, then creates a short-lived Stripe Checkout Session in payment mode. |
| Card entry | Stripe reader or Stripe-hosted Checkout only; the POS does not collect card numbers or security codes. |
| Account payments | Default to paying the current verified amount due. Admin can allow partial payments; allocate oldest eligible charges first with deterministic tie-breaking. |
| Extra customer card fee | Off for integrated Stripe payments initially. Do not inherit the existing manual credit-card fee automatically. |
| Currency/country | One configured supported currency per merchant; use integer minor units and currency-aware display. Validate reader/country compatibility. |
| Disabled installation | Existing cash/check/House Account/manual external-card workflows continue. Manual recording is explicitly labeled and never presents itself as a Stripe charge. |

This is a proposed product design. Stripe supports the server-driven reader architecture and Checkout Sessions; choosing those APIs here is an architectural recommendation, not an existing POS capability. See sources [S1–S6].

## Current source and required integration points

| Existing code | Current behavior and planned change |
| --- | --- |
| `app/payment_types.py` | Stable `credit_card` reporting identity, currently recorded from an external terminal. Retain the tender key; add processor/channel/account identifiers rather than creating incompatible tender types. |
| `app/main.py`, `app/retail_register.py`, `app/static/app.js`, `app/static/retail-register.js` | Order quotes, checkout replay keys and manual credit confirmation. Add a separate Stripe attempt tied to a frozen quote and recoverable pending sale. |
| `app/location_api.py: register_collections()` | Account and invoice collection quotes, oldest-first allocations, receipts and replay protection. Extract shared domain services that can post a verified processor result without a signed-in browser. |
| `app/receivables.py`, `app/financials.py` | Authoritative account balances and financial evidence. Reuse these calculations and preserve exception classifications. |
| `app/statement_email.py` | Single/bulk statement preview, recipient checks, unpaid-invoice attachment option, content digest and email request keys. Extend this workflow with optional payment links; preserve its preview/confirmation protections. |
| `app/account_documents.py`, `app/print_documents.py` | Statement PDFs, account ledgers, paid invoice evidence and email documents. Add a clickable payment URL to statement email and PDF, with an optional QR code. |
| `app/network_access.py` | `invoice_payment_links_allowed()` requires HTTPS policy and HTTPS scheme. Use it for issuing and accepting public links; also require a configured publicly reachable canonical origin. |
| `app/order_removal.py`, `app/order_refunds.py` | Guided removal and original-tender reversal. Add a Stripe adapter that waits for confirmed processor refunds before completing the financial reversal. |
| `app/wire_out.py` | Dispatch follows verified payment or explicit House Account approval. Stripe completion feeds the existing payment authorization; never send twice. |
| `app/backup_restore.py`, `src/clean_release_files.txt` | Add new business records to backup/schema handling and explicitly package new source. Exclude processor secrets; restored installations must start in recovery/disabled mode. |

Two accounting gaps must be resolved before enabling online account payments. The current account quote subtracts unallocated standalone late fees from its collectible invoice balance; a statement's displayed balance therefore cannot simply become a Stripe charge. Build a shared, verified allocation path for invoice balances and eligible standalone late-fee charges. Unknown/imported exceptions must block payment for the affected scope with a clear reason. Also separate collection posting from fulfillment checks: a captured payment cannot disappear because FSN routing validation subsequently fails. Post verified funds durably, then hold the unrelated fulfillment action for correction.

Do not send the existing staff-authenticated collection HTTP endpoint a fabricated user session from a webhook. The shared service must accept a restricted, audited processor principal and validated merchant/location/target context.

## Administrator setup and controls

Add **Administration → Payments → Stripe** with a setup checklist:

1. Choose test or live environment; identify the merchant, country, settlement currency and shop contact/statement descriptor settings. Keep test/live identifiers and credentials separate.
2. Configure backend credentials through a masked, write-only control backed by protected server storage. Display connection health and merchant identity, never return the secret in settings JSON, backups, logs, browser code or demo data. Only request keys actually used by this server-driven design. Validate permissions using read-only checks.
3. Configure the canonical public HTTPS origin and webhook endpoint. Verify signing-secret configuration, worker health and a complete test payment lifecycle. Test payments use isolated practice targets; a test processor result must never settle a real receivable. A local HTTP-only installation cannot activate integrated payments under this release's policy. Temporary development tunnels are test-only.
4. For terminals, create/select Stripe Terminal Locations, register supported readers and map them to POS branches/registers. Qualify and enable standalone mode on every deployed reader; test direct amount entry without the POS. Distinguish a **card reader** from the existing Windows **printer connector**. Reader registration belongs to the merchant and the correct environment; a reader is leased to one active POS attempt at a time, with a validated handoff to standalone use.
5. Enable **Accept payments on card readers** and/or **Include payment links with statements** independently. Set whether staff may omit a link, whether partial account payments are allowed, link lifetime and the online collection location/register policy.
6. Show an explicit **Enable live payments** action after test-mode checks pass. Switching mode or merchant requires revalidation; never migrate live pending payments into a test account.

Disabling Stripe stops new payment initiation and new statement links. Keep signed webhook ingestion, reconciliation and authorized original-payment refund/recovery available for existing transactions. Revoking credentials is a separate operation that explains which unresolved attempts would become unverifiable. Preserve merchant versions needed to resolve historical transactions after account changes.

Distinguish **Disable payments initiated by this POS** from **Disable standalone reader payments**. A POS flag does not necessarily stop Stripe's on-device application. To stop all reader payments, verify the applicable Stripe device/location configuration change as well, without disabling receipt of outstanding transaction results. Record the effective device state and do not claim an unverified remote shutdown succeeded.

Permission model: administrators manage configuration/readers; existing `sell`/`collect` roles initiate permitted payments in their branch; authorized refund/admin roles issue refunds; accounting roles review exceptions. Customer link holders can pay only their link's scoped account/statement charges. All activation, reader reassignment, manual overrides and refunds are audited.

## Terminal payment flow

1. Staff enters an order or selects a House Account collection. The existing authoritative pricing/allocation service calculates amount, tax, any approved fee and a revision fingerprint. Tips, if supported in this release, are entered before the frozen quote; disable reader-side amount changes until their accounting behavior is implemented.
2. **Credit → Pay on Stripe reader** shows the assigned reader and exact amount. Create a durable payment attempt, frozen item/contact data or saved invoice references, idempotency key and reader lease before an external API call. For a new sale, preserve a pending order/reservation excluded from completed sales and production; it must survive closing the browser.
3. The backend creates/reuses the matching PaymentIntent and asks the reader to process it. Use the current supported `card_present` parameters for the pinned API version. Network calls happen outside database write transactions. Do not create another intent merely because of a decline or timeout [S2].
4. Show **Waiting for card**, **Processing**, **Paid**, **Declined**, **Canceled** or **Checking payment status**. Disable duplicate completion and keep the touchscreen layout and dismissible keyboard constraints. The reader's busy/offline/error state includes a useful next step.
5. A shared server finalizer retrieves and verifies the successful captured payment, matches merchant/environment/currency/amount/target and posts through the ledger adapter exactly once. Webhooks and backend status retrieval may invoke the same finalizer. Reader-action success alone is insufficient.
6. After local posting, update the order/account balance, offer normal receipt/paid invoice options and release the reader. A verified new order may enter the normal FSN dispatch workflow. Closing the browser does not interrupt finalization.

Cancel sends a provider cancellation where supported and checks the resulting intent. If payment wins a race with cancellation, show Paid and provide the normal refund workflow; never mark it canceled locally while retaining captured funds. An unknown result remains recoverable and blocks a fresh attempt for that scope until queried. A confirmed failed/canceled attempt can be retried safely. Staff can choose an external manual terminal only after Stripe is confirmed not to have collected the same payment.

Supported-reader guidance must come from the merchant's current Stripe country catalog and standalone eligibility. Stripe currently documents standalone mode as Public Preview on S700/S710 and Verifone V660p [S10]. These are candidates for qualification, not a promise of access in every account/country. Earlier server-driven examples such as WisePOS E or T600 are not qualified for this product merely because they accept POS-driven payments. Do not recommend or approve any model until both required workflows are demonstrated. Arbitrary existing card terminals, Bluetooth/mobile readers, browser-based Tap to Pay and offline collection are not promised [S1, S7].

## Direct reader payments for orders outside the POS

The required operator experience is **enter amount on reader → customer presents card → reader shows the verified result and offers a receipt**. It must work with the POS browser closed and the POS server temporarily unavailable, provided the reader can reach Stripe. Opening a POS payment-only screen does not satisfy this requirement.

Stripe's native standalone mode is the preferred first implementation candidate. It accepts entered amounts and can retain an optional internal note on the PaymentIntent as `x_terminal_standalone_note`. Configure it through the reader's Stripe location/settings; receipt and refund options depend on the verified device setup [S10]. Revalidate preview access, model, country, firmware and enabled configuration before procurement. If native standalone mode is unavailable, do not silently substitute POS-driven amount entry: a separately specified on-device application or another qualified device would be required.

1. Staff enters the amount already determined by the paper ticket/external system and, when available, adds its reference as a note. The amount is the intended total to collect. The POS does not guess included sales tax, delivery or tip components. A missing note must not prevent collecting payment unless the reader itself supports an explicitly configured shop policy requiring it.
2. Stripe processes the payment independently of our browser. A successful payment has an immutable provider identity. Staff uses the reader's receipt option; later POS synchronization does not automatically send a duplicate receipt. Refund controls on the reader require a shop-approved PIN/access policy; record an unknown operator honestly rather than attributing the action to the last logged-in POS user.
3. A verified webhook or recovery scan discovers payments from qualified readers in the configured merchant/environment. Add an idempotent standalone payment record containing amount/currency, provider capture time, reader/location when supplied, note/reference, available card summary, refund/dispute state and source evidence. These records may arrive without a preexisting local attempt or order ID; that is an expected path, not a missing-order failure.
4. List them in **Payments → Stripe activity → External/paper orders** and in a separate external-payment subtotal for processor reconciliation. By default they do not create an invoice, change a House Account balance, issue store credit, calculate tax, or trigger production/delivery/FSN. A payment receipt is not a reconstructed order. The paper/external system retains the sale details until deliberately entered here.
5. When the order is later entered, staff can choose **Apply an existing reader payment** instead of charging again. Suggest candidates using external references, amount, time and reader, but require review of a unique provider payment. Do not auto-link by customer name, email, note or amount alone. Atomically claim only its remaining unallocated captured amount and retain the original collection date. No second capture or duplicate gross collection is created; invoice sales/tax arise from the actual entered order, and the receipt allocation explains its paid balance. Support reviewed partial allocation/refunds without losing residual funds.
6. Refunds made on the reader or in Stripe must synchronize even if the transaction has no POS order. Use the original provider refund identity and avoid a second refund or fictitious order deletion. After a payment is allocated, synchronize its refund with those allocations under the same accounting rules as other integrated payments.

Treat source discovery as a defined adapter contract. During qualification, inspect actual native standalone events and retrieved objects to prove which fields establish the reader, merchant and origin. An optional free-text note is not sufficient proof. If origin or reader attribution is unavailable, retain captured funds in a clearly labeled external-origin review queue; do not silently allocate to a customer or label an unrelated Dashboard charge as a reader payment. Limit automatic ingestion to the approved merchant/device scope and recover missed events with paginated scans after outages.

A POS reader lease controls our requests, not Stripe's built-in standalone UI. Validate safe switching and takeover behavior on the physical device: check provider status before starting a POS payment, handle busy/read-in-progress states, and never interpret a POS interruption as proof the standalone payment failed. If a safe transition cannot be determined automatically, require an explicit reader-idle handoff before sending a POS payment. Device qualification must demonstrate that a payment already collected in either mode cannot be followed by a mistaken duplicate charge in the other.

The ordinary external receipt is automatically reconciled to its Stripe capture; it does not require staff to manufacture an invoice or repeatedly verify it. Staff review is needed only to allocate it later or resolve genuinely missing/ambiguous evidence. Retain external receipt/allocation history in business backups and reconcile missed captures/refunds after recovery.

## Monthly statement payment flow

Monthly statements remain one-time account collections, not Stripe subscriptions. Keep the existing manual statement send workflow; automatic monthly scheduling is a separate optional feature, not implicit authorization to email customers on a new schedule.

1. In the existing statement email preview, an enabled shop sees **Include secure payment link** and the existing **Include unpaid invoices** option. Preview each recipient, statement amount/date, eligibility and link expiration. Preserve ambiguous/shared-email review. No payment link is issued to an unverified or mismatched account.
2. Create a persistent statement/payment-request record and random opaque token before preview. Reuse the same request/token for the confirmed send so random generation does not break the existing content digest. Generate the token once using cryptographic randomness, store its lookup verifier as a hash, and exclude it from logs. Any token/message material needed to reproduce the prepared email must be encrypted in expiring preparation storage with a protected server key, not copied into general business backups. Balance/recipient/options changes require a new reviewed revision; send retries reuse the prepared message and link.
3. Email includes a clear **Pay account balance securely** button; the attached statement includes the same clickable URL and optional QR. Printed statement totals remain the dated snapshot. Avoid one new Stripe invoice per original invoice: this would duplicate the POS receivable.
4. The POS link opens a mobile-friendly, branded page with minimal account identification, the statement amount/date, any payments since then, the current eligible amount due, optional partial amount and an exact total to pay. It explains that the emailed statement is a snapshot. Do not reveal recipient addresses, flower messages or full ledger history through a bearer link.
5. Initial default scope is the unpaid charges included in that statement, so opening an old email cannot silently collect later purchases. Show the lower current amount for those charges and label it **Remaining from this statement**. A future **Pay entire current account balance** choice must be explicit and separately quoted. Do not increase the amount beyond the stated scope without customer review.
6. On **Continue to secure payment**, revalidate token, merchant, scope and quote against the current ledger, then create/reuse a bounded-life Checkout Session server-side. The email URL remains usable for its configured lifetime even though individual Checkout Sessions expire. Bind the session and its PaymentIntent to one local attempt. Disable promotion codes, editable quantities, automatic tax, adaptive currency conversion and unplanned payment methods so Stripe cannot change the POS balance or charge sales tax again.
7. Customer enters card details on Stripe, including any required authentication. Return page shows server-verified **Paid**, **Processing** or **Not completed**, and does not claim payment from a redirect parameter. Verified events finalize the collection even if the customer never returns [S3].
8. Apply the payment to the eligible charges with the normal deterministic policy, send/offer a payment receipt and paid invoice copies through existing preferences, and refresh House accounts due. Preserve the principal, processor/customer fees and tax as distinct amounts. Statements and later reminders reflect the posted receipt.

A link's GET request must not create a charge or Checkout Session: email scanners and previews may follow it. Use an explicit POST/confirmation action, rate limiting, strict target binding and same-origin request protection. Tokens are unguessable, revocable, time-limited and not sequential account identifiers; use no-store pages, a no-referrer policy and no third-party tracking on these routes. Full statements or paid invoice downloads need a separately scoped access policy.

Honor recipient and balance digest checks without repeatedly minting links during a bulk preview. Each account gets its own request. Isolate failures per account and preserve normal send/skipped outcomes. If a link cannot be prepared, show a preview error; do not silently send a broken payment button. Administrators can explicitly send a statement without a link.

## Posting, balances and reconciliation

These invariants apply to terminal, online and subsequent processor refunds:

- The POS ledger is the source for what a customer owes; Stripe is the source for captured processor funds. A completed collection is not a new sale. Never add the original invoice tax again when collecting an account payment.
- For each verified capture, `captured minor units = invoice/late-fee principal allocations + customer fee + fee tax + unapplied customer funds`. Store processor costs separately; Stripe's net bank payout is not the customer payment amount.
- For standalone payments, include `external-order funds not yet allocated` as a distinct component of that equation. This is expected external payment activity, not an automatic customer credit or a known House Account payment. Moving it into a reviewed invoice allocation changes the attribution, not the original gross capture total.
- A single Stripe payment can allocate across several invoices. Store one parent processor receipt with linked allocation rows, not several independent copies of the full payment. Preserve existing invoice collection reporting and original invoice sales dates.
- Uniqueness includes merchant, environment and provider object ID. The local durable uniqueness constraints remain authoritative beyond Stripe's idempotency retention window [S5]. Deduplicate event IDs as well as PaymentIntent/charge IDs so two different event types cannot post twice.
- Freeze scope/revisions while preparing payment, recheck immediately before initiating, and expire/cancel superseded attempts where possible. Locks and provider expiry cannot eliminate every race with cash payments or another reader. If funds were already captured after the balance changed, record the full receipt once, allocate only valid remaining amounts and preserve the excess as unapplied customer funds for resolution. Do not discard the capture, fabricate an invoice, allocate beyond the debt or silently treat it as approved store credit.
- New online payments cannot intentionally exceed the eligible balance. Reuse the existing explicit store-credit approval for a staff-initiated overpayment if that is supported later; an anonymous link does not grant that approval. Already available store credit is displayed separately and is not silently redeemed.
- Unknown/flagged imported balances, unsupported standalone charges, canceled/removal-pending tickets, ambiguous customer merges and mixed merchant/currency scopes must be resolved or excluded before payment initiation. A failure discovered after capture enters recovery with the receipt retained.
- Separate received-at time, provider capture time, local posting time and payout date. Reports use their established business-timezone/date policies. Delayed delivery of a webhook must not count the receipt twice or place it in today's collection report solely because it was received today.
- An online receipt has an explicitly configured online register/location and restricted system actor. Preserve each invoice's selling branch. Mixed-branch statements sharing a merchant require an accounting-approved allocation/reporting policy; block them until implemented rather than attributing all sales to one branch.
- Customer merges must preserve historical processor references and redirect future uninitiated requests only through a reviewed identity mapping. Revoke/reissue requests when identity/ownership is ambiguous; never move money based on matching email alone.

Add an admin **Payments → Stripe activity** view with captured amount, local posted amount, allocated/unapplied amount, customer/order, channel/reader, pending age, refunds, processor references and reconciliation outcome. Normal matched transactions need no approval. Exceptions provide **Check Stripe status**, **Retry local posting** and a reviewed refund/allocation resolution; no generic “mark paid” shortcut for an unknown processor result.

Reconcile unfinished attempts on startup and periodically, and compare successful provider transactions to local receipts with an overlap window and pagination. Recover captures made during downtime; detect externally issued refunds and disputes. Report gross captures, principal, customer fees/tax, refunds, processing fees and net payout separately. Do not import unrelated Dashboard charges as POS sales or match them only by amount/email.

## Webhooks and durable state

Recommended local tables (names provisional):

| Record | Required evidence |
| --- | --- |
| `processor_accounts` | Merchant/environment/currency, enabled channels, credential reference/version, health and activation history. |
| `processor_readers` | Provider reader/location, branch/register mapping, environment, health and active-attempt lease. |
| `processor_payment_attempts` | Immutable target/scope, customer, amount components, quote/revisions, request key, channel, reader, provider IDs, state, expected/received amounts and timestamps. |
| `statement_payment_requests` | Prepared email request/revision, statement date and charge scope, token hash, expiration, recipient binding, revocation and optional partial-payment policy. |
| `processor_events` | Unique provider event ID per account/environment, verified type/object, processing state, attempts and redacted diagnostic evidence. |
| `processor_receipts` and allocation links | Unique capture identity, captured amount/currency/time, native payment/collection references, fees and unapplied funds. |
| Standalone/external receipt details | Verified reader origin, optional external ticket note, original capture/refund references, unallocated external amount and reviewed links to orders entered later. A local pre-charge attempt may be absent. |
| `processor_refund_attempts` | Original capture, reviewed refundable amount/allocations, idempotency key, provider refund ID and terminal outcome. |
| Durable work queue | Provider-call intents, reconciliation, ledger posting and receipt-email delivery, with leases and bounded retry backoff. |

Use distinct provider states (`awaiting_customer`, `processing`, `succeeded`, `failed`, `canceled`, `unknown`) and local posting states (`not_posted`, `posting`, `posted`, `needs_review`). A provider success plus failed local write is **payment received, posting pending**, not a declined payment. Drafting a payment request/quote does not post a ledger payment.

Webhook endpoints verify signatures over the original raw request body, enforce the expected merchant/environment and record an accepted event durably before acknowledging it. Process events through the shared idempotent finalizer, outside the HTTP request where appropriate. Expect duplicates, delayed delivery and out-of-order events; retrieve current authoritative object state instead of regressing a successful payment to failed based on an old event. Return a failure if durable acceptance itself fails [S4].

Planned events include successful/failed/canceled PaymentIntents, Checkout completion/expiry, reader action outcomes, refunds and disputes. Confirm exact names and payload shape against the pinned version during implementation. Checkout completion is not sufficient for an unsettled payment method; v1 restricts enabled methods to the supported card flows. Receipt-email failures retry independently and never retry a charge.

Production activation requires a public HTTPS webhook and a running recovery worker. A future hosted webhook relay for private LAN installations needs a separate design; a printer connector is not such a relay. No live keys or signing secrets are included in backups or sample packages. Restored copies quarantine initiation and reconcile known provider references before enabling dispatch; restoring an old database must never replay a charge/refund or silently lose newer captures.

## Fees, refunds, disputes and existing workflows

**Fees:** the current configurable card fee and `tax_credit_card_fee` behavior must not be blindly applied to integrated payments. Enable a future customer-fee policy only after validating supported card types, provider/network rules, jurisdiction, disclosure and tax handling for the shop. Debit/prepaid treatment and discovering card funding after selection require an explicit design; do not charge an unvalidated fee first and correct it later. Until then, integrated Stripe quotes collect principal only and show the shop that Stripe processing costs are separate expenses. Where a future approved fee is taxable, respect the administrator's existing tax toggle and retain the exact quoted fee/tax; do not recalculate already billed sales tax.

**Refunds:** admin-approved guided removal/refund uses the original Stripe payment reference and amount remaining refundable. Send idempotently, track pending/failed/unknown outcomes and apply original-allocation principal/fee reversals exactly once when the processor refund succeeds. Refund creation can remain pending; it is not proof money has been returned [S6]. Do not let integrated payments use the manual “refund completed externally” path to bypass provider verification. Old manual/external-card payments keep their existing reference-based workflow. Partial account refunds must reopen the correct original charges without changing their sales tax or creating duplicate debt. If the invoice is also being reversed, coordinate both entries so it is not reopened twice.

**Disputes and external activity:** record processor adjustments separately and flag impacted receipts. Do not silently create a new invoice or reopen customer debt solely because a dispute event arrives. Provide an explicit accounting policy and outcome trail; avoid double reversing a payment that was already refunded. Stripe processing fees, payout adjustments and dispute fees do not reduce the customer's original principal payment.

**House Account and FSN:** charging an order to House Account is still a receivable, not a Stripe payment. The existing explicit Wire-Out House Account send popup remains independent. A later Stripe account collection never sends that wire order again. A successful Stripe-funded new Wire-Out sends only through the normal durable payment/dispatch path, and an uncertain card transaction cannot authorize dispatch.

**Receipts:** preserve shop invoice numbers, payment dates, channel, card brand/last four where appropriate and Stripe reference. Never store PAN/CVC/track data. Offer the existing paid-on invoice and account payment receipt workflows. Choose which system sends each receipt category so Stripe and POS do not send unintended duplicate emails.

## Proposed API and implementation boundaries

These are proposed routes, not endpoints provided by this planning PR:

| Boundary | Proposed operations |
| --- | --- |
| Admin configuration | `GET/PUT /api/payments/stripe/settings`, connection validation, reader discovery/registration/mapping, test/live activation and health. |
| Staff payment | `POST /api/processor-payments` from an authoritative order/account quote; `GET /api/processor-payments/{attempt_id}`; POST cancel/recover. |
| Statements | Extend existing `/api/receivables/email/preview` and `/send` with reviewed request records and `include_payment_link`. |
| Customer payment | `GET /pay/account/{token}`; POST quote and Checkout Session creation; scoped status/return page. |
| Provider events | `POST /api/payments/stripe/webhook`, signature-authenticated and exempt only from staff-session CSRF. |
| Refund/recovery | Extend guided refund APIs with provider attempts, and add admin reconciliation query/retry operations. |

Suggested modules: `payment_processing.py` for provider-independent attempt/finalization contracts, `stripe_payments.py` for API access, `payment_ledger.py` for shared local posting, `statement_payment_links.py` for link scope, and `payment_reconciliation.py` for workers. Keep Stripe network calls out of pricing functions, templates and SQLite transactions. Transactional outbox work plus unique receipt/ledger references must close the gap between external success and local commit.

## Delivery sequence and acceptance gates

1. **Ledger foundation and test configuration:** extract shared collection services, support verified standalone late-fee allocation, add attempt/event/receipt schemas, protected credential settings and durable recovery. Demonstrate no change to existing manual tender balances. No live activation yet.
2. **Statement payments in test mode:** prepared request/token lifecycle, preview/email/PDF integration, customer page, Checkout, signatures and idempotent allocation. Include full/partial payments, changed balances and multi-invoice receipts.
3. **Terminal in test mode:** simulated reader plus supported physical hardware, POS/register mapping, pending sale recovery and reader cancellation/concurrency. Cover order checkout, House Account collections and direct on-reader payments for external orders. Validate every deployed reader's standalone eligibility and configuration, including safe switching and offline-POS recovery.
4. **Refund/reconciliation and operational readiness:** original-payment refund adapter, externally issued refund/dispute detection, restart/restore recovery and gross-to-net reports. Customer funds must remain traceable during every failure scenario.
5. **Admin-controlled production pilot:** enable only the shop-approved merchant/readers and intended statement recipients after a reviewed small live payment/refund test and matching Stripe/POS balances. No real charge, email, purchase of hardware or activation is authorized by this document alone.

Required acceptance scenarios:

- Duplicate clicks, webhooks of different types, repeated email sends, multiple tabs and overlapping workers create one charge and one receipt.
- A timeout after Stripe success, database write failure, restart and delayed webhook recover without a second charge or repeated FSN dispatch.
- Paid, canceled, expired and revoked links behave clearly. Email-scanner GET requests cannot initiate payment; altered tokens/IDs, wrong merchant/environment, forged signatures and tampered amounts are rejected.
- A $100 payment allocated $60/$40 reduces only those charges by $100. Processor costs do not leave a false customer balance; refunds restore/reverse original allocations exactly once.
- Verified late fees can be collected correctly; an unexplained imported balance does not produce a deceptively payable total.
- A concurrent $40 cash payment while a $100 online payment completes preserves the full processor receipt and resolves any excess without negative invoice balances or silent store credit.
- A statement with new later purchases defaults to its original scope; a partially paid old statement offers only its remaining eligible amount. Multiple months cannot duplicate collections for the same debt.
- A failed or busy reader does not fall back to an unverified manual payment. Cancel-versus-success and lost-browser-return races show the final authoritative result.
- Refund pending/failure/out-of-order events do not claim completed refunds or finalize removal early. Disputes do not automatically duplicate customer debt.
- Test mode never changes live account balances. Disable, key rotation, customer merge, branch restrictions and restore behavior preserve historical reconciliation.
- Receipts and paid invoices have the correct amount/date; daily collections, statements, House accounts due and gross/refund/net processor reports reconcile.
- All Register functions, reader selection and account payment dialogs respect the existing touchscreen/single-screen layout constraints.
- Every approved physical reader takes an entered-amount payment for a paper order with no POS order and no browser session. A POS outage does not prevent this while the reader has Stripe connectivity; later synchronization creates one external receipt and no invented sale or account credit.
- A standalone capture, on-reader refund, duplicate webhook and recovery scan reconcile once. Optional/missing notes, unknown staff identity and uncertain reader attribution never cause fabricated order/customer mappings.
- Entering the external order later and applying the original payment charges nothing again, preserves its collection date and does not double-count processor receipts. Partial allocation/refund leaves the exact remainder traceable.
- POS-driven and standalone attempts on the same reader cannot cause unnoticed takeover, mistaken failed-payment claims or duplicate collection. POS-only disable and device standalone-disable report their distinct effective states accurately.

## Documented choices to revisit before implementation

Proceed with the defaults above unless product requirements change: direct shop account, smart readers qualified for both POS-driven and direct on-reader payments, current eligible statement scope, optional partial payments, no integrated customer surcharge and no new monthly email scheduler. Direct amount entry on every physical reader without opening the POS is a confirmed requirement. Before a production pilot, record the actual merchant country/currency, public URL, reader model/count, standalone preview eligibility/configuration, branch collection policy and receipt email preference. Stripe Connect onboarding, distinct merchants per branch, ACH, saved cards/autopay, mobile SDK readers, Tap to Pay and offline collection are separate later phases.

## Primary sources

- [S1: Stripe Terminal server-driven integration and its limitations](https://docs.stripe.com/terminal/payments/setup-integration?terminal-sdk-platform=server-driven).
- [S2: Terminal collection, PaymentIntents and avoiding duplicate charges](https://docs.stripe.com/terminal/payments/collect-card-payment?terminal-sdk-platform=server-driven).
- [S3: Checkout fulfillment, asynchronous results and exactly-once processing](https://docs.stripe.com/checkout/fulfillment?ui=full-page).
- [S4: Stripe webhook endpoint, signatures and event delivery](https://docs.stripe.com/webhooks).
- [S5: Stripe API idempotency and retention](https://docs.stripe.com/api/idempotent_requests).
- [S6: Stripe refunds and pending refund outcomes](https://docs.stripe.com/refunds).
- [S7: Terminal regional considerations](https://docs.stripe.com/terminal/payments/regional).
- [S8: Checkout Session creation API](https://docs.stripe.com/api/checkout/sessions/create).
- [S9: Stripe Connect direct charges, for a future managed-platform connection](https://docs.stripe.com/connect/direct-charges).
- [S10: Stripe standalone mode, preview availability, supported readers and operation](https://support.stripe.com/questions/standalone-mode-for-terminal).
