# Field mappings (Floranext -> Flower Shop POS)

Mappings are data, not code. Tenant-specific differences belong in a `--mapping`
override merged over `mappings/floranext-pos-defaults.json`. The defaults carry
no tenant name, store ID, tax rate or SKU pattern.

## Money and dates

- Money is parsed exactly from decimal text and stored as the POS `REAL` columns;
  cents-based comparison (`receivable_reviews`, `store_credit_entries`,
  `imported_payment_activity`) uses two-decimal minor units. Floats are never
  trusted for control totals.
- Business dates are stored `YYYY-MM-DD`; timestamps become ISO-8601 UTC where a
  parseable source exists. A missing date is not invented.
- Report references strip the `(House Account)` and `(Late Fee)` audit suffixes
  before matching the numeric order base. Channel suffixes are normalized with
  `channel_suffix_map`; unknown suffixes are preserved verbatim.

## Identities and relationships

| Source | POS table / column | Rule |
| --- | --- | --- |
| Floranext customer `entity_id` | `customers.customer_id` | Preserved verbatim |
| Floranext order `entity_id` | `orders.entity_id` | Preserved verbatim |
| Floranext order `increment_id` | `orders.increment_id`, `channel_suffix` | Suffix split at the first `-` |
| Order `customer_id` | `orders.customer_id`, `customer_order_links` | Guest orders (`0`/empty) are not linked |
| Customer source ID | `imported_customer_ids(source_id -> customer_id)` | Drives automatic balance matching |
| Order source ID | `imported_order_ids(entity_id -> source_id)` | Delta rescan/identity |
| Billing/shipping text | `addresses` + `orders.billing_addr_raw` | Best-effort street/city/state/zip split; raw kept |

## Orders

| Floranext field | POS column | Note |
| --- | --- | --- |
| `increment_id`, suffix | `increment_id`, `channel_suffix` | House suffixes (HA/PU-HA/Web-HA/Wire Out-HA) are declared in `house_account_suffixes` |
| `status` | `status` | `status_map` normalizes case; unknown text preserved |
| `created_at`/`updated_at` | `created_at`/`updated_at` | ISO UTC when parseable |
| `delivery_date` | `delivery_date` | `YYYY-MM-DD` |
| `delivery_status`,`delivery_type`,`order_type` | same integer columns | Numeric codes preserved |
| `customer_name/email/group` | same | Guest email becomes `guest_email_key` |
| `billing_address`/`shipping_address` | `billing_addr_raw`/`shipping_addr_raw` + `addresses` | Raw text kept |
| `shipping_information` | `shipping_information` | Kept |
| `store_name` | `store_name` | Newlines become ` / ` |
| `order_currency_code` | `currency` | Mapping currency wins when blank |
| `payment_method` | `payment_method` | `payment_method_map`; unknown text preserved |
| `fsn_type`/`fsn_id`/event fields | same | Kept as captured |
| `subtotal`,`shipping_and_handling`,`base_grand_total`,`grand_total`,`total_paid`,`total_refunded` | `subtotal`,`delivery_charge`,`base_grand_total`,`grand_total`,`total_paid`,`total_refunded` | Exact decimal parse |
| Report tax/wire/discount/tips/gift/markup/delivery | `tax_reported`,`report_tax_rate`,`wire_out_fee`,`pos_discount`,`tips`,`gift_card`,`product_markup`,`nontaxable_delivery`,`product_total_reported`,`grand_total_reported` | Joined by order base from the sales report |

## Items and payments

| Source | POS | Note |
| --- | --- | --- |
| Detail item table rows | `order_items` (`line_no`,`name`,`variant`,`category`,`sku`,`qty`,`price`,`subtotal`,`tax`,`discount`,`row_total`) | Header-driven, so column order does not matter; `ID:` in the product text becomes the SKU |
| Sales report `Sale` | `payments(method,amount,raw)` | Positive |
| Sales report `Refund` | `payments` | Negative |
| Sales report `House Account Credit` | `payments` | Negative |
| Sales report `House Account Payment`/`Adjustment` | `payments` | Positive; informational, never replayed through checkout |

Payments are grouped by order and replaced per order (`source = mapping source`),
so a re-run never doubles a receipt and shop-added payments survive.

## Catalog, people and reference data

| Source | POS | Note |
| --- | --- | --- |
| Customer grid | `customers` + `addresses` | Full contact/billing profile |
| Product grid | `catalog(fn_id,sku,name,price,cost,category,disabled,stock_status,stock_quantity)` | Source SKU kept; otherwise prefix + ordinal; `disabled` flag preserved |
| Delivery ZIP charges | `delivery_charge_zip` | Copy of the reference table |
| Sales report rows | `report_sales`/`report_sales_tax` | Appended once (dedupe by payload) |
| Customer reviews | `feedback_messages` | Dedupe by message/date/name |
| Galleries | `galleries` | Name-unique, idempotent |
| Proposals | `proposals` | Summary rows keyed by `entity_id` |
| Billing invoices | `billing_invoices` | Number keyed; raw JSON kept |

## House-account balance policy (`source_balance_snapshot`)

| Source | POS mechanism | Rule |
| --- | --- | --- |
| `houseaccount-normalized.csv` `Due` | one synthetic opening-balance `orders` row per account, carrying gross due | `channel_suffix=HA`, `payment_method=house_account`, item `Opening balance`; range starts at `--balance-entity-base` |
| Imported house invoice | `receivable_reviews` balance `0` | Reviewed at its own paid state so it never inflates the account balance |
| Synthetic opening invoice | `receivable_reviews` balance = gross due | The account's open balance equals the source control |
| `Credit` | `store_credit_entries` | Positive cents reduce net; source-key unique |
| Late-fee controls | `imported_late_fees`/`imported_late_fee_snapshot` | Written only when the source exposes fees separately |

Evidence hashes are produced by the application's own `financials.OrderLedger`
and `receivables.Receivables`, so the first login does not queue a review.
