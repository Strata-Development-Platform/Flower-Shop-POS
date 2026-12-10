# Limitations and supported coverage

The importer is production-usable for the operational tables it writes and is
explicit about what it does not yet support. Do not infer a field is imported
because Floranext displays it.

## Supported now

- Customers and their billing/shipping profiles (`customers`, `addresses`).
- Catalog authority fields (`fn_id`, `sku`, `name`, `price`, `cost`, `category`,
  `disabled`, `stock_status`, `stock_quantity`) from the product grid.
- Orders (identity, status, dates, customer, delivery, store, currency, payment
  method, FSN/event fields, totals, report tax/discount/tips components).
- Order line items from captured detail tables (header-driven), preserving the
  `ID:` SKU, quantity, price and totals.
- Payments, refunds and house-account credits from the payment-basis sales
  report, one-time and idempotent.
- House-account opening balances, credits and (when exposed) late-fee snapshots,
  reconciled to exact per-account parity by `verify`.
- Crosswalk and review tables: `imported_customer_ids`, `imported_order_ids`,
  `customer_order_links`, `receivable_reviews`, `store_credit_entries`,
  `imported_late_fees`/`imported_late_fee_snapshot`.
- Reference copy: `delivery_charge_zip`, `feedback_messages`, `galleries`,
  `proposals` (summary), `billing_invoices` (raw retained), `report_sales`,
  `report_sales_tax`.

## Deliberately not implemented yet

- **Storefront/website design.** Product photos, descriptions, categories,
  disabled-product visibility and legacy URL redirects are captured but the
  storefront `design` JSON (pages, navigation, `redirects`) is not authored by
  this importer. Product authority is the catalog; storefront content stays a
  separate, private, authorized step.
- **Proposal line items, sections and images.** Only the proposal summary row is
  imported; components, sections, deposited amounts and event images stay out.
- **Catalog variations / option matrices, inventory quantities and photos.**
  Variation children are not expanded into separate SKUs; `stock_quantity` is
  copied when present but stock movements are not replayed.
- **Customer history beyond the imported window.** The bundle's window bounds
  orders/items/payments. Customer master data is imported whole because it is not
  time-windowed. Balances are the source's current control snapshot, not a
  per-window recomputation.
- **Gestures, reminders, campaigns, contacts, employees, tax tables, proposal
  categories.** Captured reference areas exist in the bundle but only a subset is
  written; the rest remain readable history.
- **Order notes, versions, drafts, refund approval workflows.** Imported orders
  are static archive rows; workflow actions are not reconstructed.
- **Late fees when the source mixes them into gross due.** By default they ride
  inside the opening-balance invoice; the separate snapshot is written only when
  `late_fees` is exposed independently.
- **Per-invoice archived payments vs the opening snapshot.** A paid imported
  house invoice is reviewed to zero; its historical payments stay informational
  and are not replayed. The account control is authoritative.
- **Storefront PII and secrets in git** are optional; use synthetic fixtures or a
  private bundle.

## Acquisition limits

- Acquisition is opt-in and conservative (one lane, human-shaped gaps, session
  rotation, 403/429 backoff). It is slower than a crawler by design.
- Manual 2FA is still manual: refresh the stored session before a long run.
- Detail pages can be rate-limited; a failed page is logged and retried on the
  next run.
- `curl_cffi`-style browser impersonation is optional; `requests` works with the
  proven cookies but may be blocked by stricter WAF rules.

## Known product behaviors to respect

- A draft order does not post to a house account until it is un-drafted; the
  importer imports point-in-time values, not workflow transitions.
- Historical receipts are informational; ordinary checkout is never replayed to
  avoid double-charging customers.
