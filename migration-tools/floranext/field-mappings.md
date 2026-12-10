# Bundle preparation

Use UTF-8. Keep source IDs stable, use explicit zeros, and provide exact two-decimal amounts. See [sources.py](operational/sources.py) for recognized filenames and aliases. Mapping overrides use the keys in [the default mapping](mappings/floranext-pos-defaults.json). These files are prepared inputs. Check coverage against the original exports.

| File | Destination and requirements |
| --- | --- |
| customers-grid-rows.jsonl | Customer ID, profile, attention or attn, home and cell numbers, billing and shipping addresses. Supply complete profiles. |
| products-from-grid.csv | ID, SKU, Name, Price, Cost, Categories, Disabled and stock fields. The source ID/SKU is used first; when the grid supplies neither, the importer assigns a deterministic ordinal SKU (`<sku_prefix>-NNNN`), matching the original King William behaviour. Provide website details in the draft. |
| orders-grid-rows.jsonl and order-details.jsonl | Join by entity_id. Preserve the original `increment_id` (old order number) verbatim, including duplicate numbers, plus customer link, status, fulfillment, addresses, amounts and captured line tables. |
| report-sales-full-history.csv | Payment-basis rows. Supply exact Order #, Transaction Type, Grand Total, Payment Method and Order Date. Include Receipt ID, Transaction ID or Payment ID where available. No checkout or gateway action runs. |
| houseaccount-normalized.csv | One row per mapped Customer ID with Due including fees, Credit as a separate positive amount and optional Late Fees. Never substitute a house-account ID without a proven mapping. |
| invoice-remaining.csv | Order Number including suffix, Remaining and optional Customer ID. Include every eligible imported house invoice, including paid invoices. Totals plus separate fees must equal Due for every account. |
| late-fees.json | Complete array of customer_id, charge_date and remaining. Combine by customer and date. Provide explicit zero controls when clearing fees. |
| proposals.jsonl | Proposal summary fields, extension_attributes for event details and optional nested sections, images and payments as shown below. |
| storefront-draft.json | Optional complete private draft using the installed POS editor format. Include one entry per selected SKU. Preserve stable collection IDs and parent_id links. |

## Example proposal record

```json
{"entity_id":77,"title":"Wedding","extension_attributes":{"event_date":"2027-06-12"},"sections":[{"name":"Ceremony","items":[{"name":"Roses","qty":2,"price":"25.00","row_total":"50.00"}]}],"images":[{"file":"photos/roses.jpg","title":"Roses"}],"payments":[{"amount":"10.00","method":"cash","paid_on":"2026-12-01"}]}
```

## Example draft

```json
{
  "shop":{"name":"Example Florist","logo_file":"photos/logo.png"},
  "collections":[{"id":"gifts","name":"Gifts"},{"id":"spring","name":"Spring","parent_id":"gifts"}],
  "products":[{"sku":"R1","description":"Seasonal roses","category_ids":["gifts","spring"],
    "sizes":[{"name":"Large","price":"65.00"}],"photo_file":"photos/roses.jpg","availability":"available"}],
  "pages":[{"title":"About","slug":"about","description":"Our shop"}],
  "redirects":[{"old":"/old.html","new":"/about"}]
}
```

Use bundle-relative JPEG, PNG or WebP files. The POS validates and cleans images. Gallery entries can also use photo_file. Supply add-on SKUs as newline-separated strings in addon_skus, and use the native locations, areas and addon_groups sections where applicable. Supply a complete draft on refresh. The importer leaves activation, publication and theme selection alone.

## Historical order numbers

Old Floranext order numbers are preserved for historical reference, never renumbered:

- `orders.increment_id` keeps the original source order number verbatim (a duplicated
  source number stays duplicated on both rows).
- `imported_order_numbers(entity_id, source_order_number, source_entity_id)` keeps an
  immutable copy so the historical number survives later POS edits.
- `seq` is advanced past every imported order number (and opening-invoice number) after
  the import, so a new local order never reuses a historical number. The original
  numbers remain visible on historical orders.

## Detail and exception handling

- Both table captures and structured order details are supported. Preserve sender and recipient lines, email, text, original address strings, card line breaks, delivery instructions, event and wire references, employee, designer, print information and notes. Supply structured items with name, SKU, product ID, variant, quantity in `qty`, prices, discount, tax and row total. Existing table items take precedence. Supply dates, phone lines and notes as captured. Missing details cannot be inferred from the grid.
- Give a payment or invoice remainder a `Source Order ID` when the printed number is ambiguous. It identifies the Floranext entity. For payments the importer otherwise prefers the full printed reference, then a unique amount among candidates, then the first candidate. For invoice remainders it narrows by supplied customer and source entity before choosing an unused invoice. Check fallback assignments against the source. A later correction to a committed mapping needs reconciliation or a clean replay.
- Month-name report dates such as Dec 2, 2026 are supported. Repeated report rows retain separate occurrences. An unmatched payment is reported and cannot be attached to an order until its identity is resolved. A dated payment snapshot has stricter completeness checks.
- Preserve the original product grid order when IDs and SKUs are absent. Save the generated SKU mapping before a refresh. A renamed or reordered ordinal product needs a stable explicit mapping.
- The tolerant account path stages omitted house accounts at assumed zero. The report lists them separately. Prove settlement from a complete source control or add the missing explicit balances before cutover.
