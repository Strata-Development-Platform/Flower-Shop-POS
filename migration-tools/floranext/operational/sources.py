"""Normalize a Floranext source bundle into customer-agnostic records.

The proven King William capture format is a directory of files (grid rows,
the full sales report, detail-page captures, product/account controls).  This
module discovers those roles by filename and yields normalized Python dicts.
No tenant name, store id, suffix, tax rate or SKU pattern is baked in: callers
pass the mapping config and every transformation is either source-driven or
declared there.

Only stdlib is used.  Inputs are read-only; nothing here writes.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from .core import OpError, canonical_day, canonical_ts, card_display, money_minor, require, text

ROLES = {
    "remainders": ("invoice-remaining.csv", "invoice-balances.csv"),
    "customers": ("customers-grid-rows.jsonl", "customers.jsonl", "customers.json"),
    "orders": ("orders-grid-rows.jsonl", "orders-grid-rows.json", "orders.jsonl"),
    "details": ("order-details.jsonl", "order-details.json"),
    "sales": (
        "report-sales-full-history.csv",
        "report-sales-latest.csv",
        "report-sales.csv",
        "sales-report.csv",
    ),
    "products": ("products-from-grid.csv", "products.csv"),
    "catalog": ("catalog.json",),
    "accounts": ("houseaccount-normalized.csv", "account-balances.csv", "accounts.csv"),
    "late_fees": ("late-fees.json", "late_fees.json"),
    "credits": ("store-credits.json", "store_credits.json", "credits.json"),
    "invoice_tax": ("verified-invoice-tax.csv", "invoice-tax.csv"),
    "payment_activity": ("imported-payment-activity.csv", "payment-activity.csv"),
    "delivery": ("delivery_charge_zip.json",),
    "reviews": ("customer_reviews.json",),
    "galleries": ("galleries.json",),
    "proposals": ("proposals-rows.jsonl", "proposals.jsonl"),
    "billing": ("billing_invoices-grid-rows.jsonl", "billing-invoices.jsonl"),
    "reports": ("report-sales.csv", "report-sales-tax.csv"),
}

_LISTY = ("billing_country_id", "group_id", "store_id", "store_name")


def discover(bundle_dir) -> dict:
    """Map each role to the first bundle file that exists.  Missing roles are absent."""
    root = Path(bundle_dir)
    require(root.is_dir(), "The source bundle must be a directory.")
    found = {}
    for role, names in ROLES.items():
        for name in names:
            path = root / name
            if path.is_file():
                found[role] = path
                break
    return found


def _rows(path):
    """Yield dict rows from .jsonl (one object per line) or .json (an array)."""
    suffix = path.suffix.casefold()
    if suffix == ".jsonl":
        with path.open(encoding="utf-8-sig") as stream:
            for line in stream:
                line = line.strip()
                if line:
                    yield json.loads(line)
    elif suffix == ".json":
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(value, dict):
            value = value.get("rows") or value.get("items") or value.get("data") or [value]
        yield from value
    else:
        raise OpError(f"Unsupported row source: {path.name}")


def _csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        for row in reader:
            yield {(key or "").strip(): value for key, value in row.items()}


def rows(path):
    """Dispatch on suffix; CSV is read strictly for exports, JSON for captures."""
    path = Path(path)
    if path.suffix.casefold() == ".csv":
        return _csv_rows(path)
    return _rows(path)


def _scalar(value):
    if isinstance(value, list):
        return ",".join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return value


def as_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


_MONEY = re.compile(r"[-+]?\s*\$?\s*[-+]?[\d,]+(?:\.\d+)?")


def money2(value):
    """Return float dollars rounded half-up to cents, or None.  Display only."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    match = _MONEY.search(str(value).replace("%", ""))
    if not match:
        return None
    raw = re.sub(r"[$,\s]", "", match.group(0))
    try:
        cents = money_minor(raw, 2)
    except OpError:
        return None
    return round(cents / 100, 2)


def norm_email(value):
    value = (value or "").strip().casefold()
    return value or None


def split_suffix(increment_id):
    """Split ``1000012733-FSN-Web`` into its numeric base and channel suffix."""
    match = re.match(r"^(\d+)(?:-(.+))?$", str(increment_id or "").strip())
    if not match:
        return str(increment_id or "").strip(), None
    return match.group(1), match.group(2)


def order_reference_base(value):
    """Strip house-account / late-fee audit suffixes from a report reference."""
    text_value = str(value or "").strip()
    text_value = re.sub(r"\s*\(house account\)\s*", "", text_value, flags=re.IGNORECASE)
    text_value = re.sub(r"\s*\(late fee\)\s*", "", text_value, flags=re.IGNORECASE)
    text_value = text_value.strip()
    match = re.match(r"^(\d+)(?:-(\S.*))?$", text_value)
    return text_value if not match else match.group(1)


def parse_address(raw):
    """Best-effort split of a one-line Floranext address into POS columns."""
    if not raw:
        return {}
    parts = [part.strip() for part in str(raw).split(",")]
    if len(parts) >= 4:
        return {"street": parts[0], "city": parts[1], "state": parts[2], "zip": parts[3]}
    return {"street": parts[0]} if parts else {}


def customer_records(bundle, cfg):
    path = bundle.get("customers")
    if not path:
        return
    for row in rows(path):
        customer_id = as_int(row.get("entity_id") or row.get("customer_id") or row.get("id"))
        require(customer_id is not None, "Missing customer ID.")
        billing = (row.get("billing_full") or row.get("billing_address") or "").strip() or None
        country = _scalar(row.get("billing_country_id") or row.get("country"))
        group = _scalar(row.get("group_id") or row.get("grp"))
        record = {
            "customer_id": customer_id,
            "name": text(row.get("name")),
            "email": norm_email(row.get("email")) or text(row.get("email")),
            "grp": group or None,
            "phone": text(row.get("billing_telephone") or row.get("phone")),
            "zip": text(row.get("billing_postcode") or row.get("zip")),
            "state": text(row.get("billing_region") or row.get("state")),
            "country": text(country),
            "street": text(row.get("billing_street") or row.get("street")),
            "city": text(row.get("billing_city") or row.get("city")),
            "attention": text(row.get("attention") or row.get("attn") or row.get("billing_attention")),
            "phone_home": text(row.get("phone_home")),
            "phone_cell": text(row.get("phone_cell") or row.get("mobile")),
            "company": text(row.get("billing_company") or row.get("company")),
            "since": text(row.get("created_at") or row.get("since")),
            "confirmed": text(row.get("confirmation") or row.get("confirmed")),
            "gender": text(row.get("gender")),
            "fax": text(row.get("billing_fax") or row.get("fax")),
            "dob": text(row.get("dob")),
            "vat": text(row.get("taxvat") or row.get("vat")),
            "billing_raw": billing,
            "shipping_raw": text(row.get("shipping_full") or row.get("shipping_address")),
        }
        record["addresses"] = []
        if billing:
            part = parse_address(billing)
            record["addresses"].append({"kind": "billing", "raw": billing, **part})
        if record["shipping_raw"]:
            raw = record["shipping_raw"]
            record["addresses"].append({"kind": "shipping", "raw": raw, **parse_address(raw)})
        yield record


def catalog_records(bundle, cfg):
    products = bundle.get("products")
    catalog = bundle.get("catalog")
    if products:
        for index, row in enumerate(rows(products), 1):
            name = text(row.get("Name") or row.get("name"))
            require(name, "Missing product name.")
            source_id = text(row.get("ID") or row.get("id") or row.get("entity_id"))
            # Original importer behaviour: a stable ordinal SKU when the grid exposes no ID.
            sku = (
                text(row.get("SKU") or row.get("sku"))
                or source_id
                or f"{cfg.get('sku_prefix') or 'FSN'}-{index:04d}"
            )
            if not (text(row.get("SKU") or row.get("sku")) or source_id):
                cfg.setdefault("_ordinal", []).append(sku)
            yield {
                "fn_id": source_id or sku,
                "sku": sku,
                "name": name,
                "price": money2(row.get("Price") or row.get("price")),
                "cost": money2(row.get("Cost") or row.get("cost")),
                "category": text(row.get("Categories") or row.get("category")),
                "disabled": as_int(row.get("Disabled") or row.get("status")),
                "stock_status": text(row.get("stock_status")) or "untracked",
                "stock_quantity": as_int(row.get("qty") or row.get("quantity")),
                "image_url": text(row.get("image_url") or row.get("image")),
                "description": text(row.get("description") or row.get("Description")),
            }
    elif catalog:
        for row in rows(catalog):
            name = text(row.get("name"))
            require(name, "Missing product name.")
            yield {
                "fn_id": text(row.get("fn_id") or row.get("id")),
                "sku": text(row.get("sku")),
                "name": name,
                "price": money2(row.get("price")),
                "cost": money2(row.get("cost")),
                "category": text(row.get("category")),
                "disabled": as_int(row.get("disabled")),
                "stock_status": text(row.get("stock_status")) or "untracked",
                "stock_quantity": as_int(row.get("stock_quantity")),
                "image_url": text(row.get("image_url")),
                "description": text(row.get("description") or row.get("Description")),
            }


TRANSACTION_KINDS = {"sale", "house account payment", "refund", "house account credit", "adjustment"}


def sale_records(bundle):
    path = bundle.get("sales")
    if not path:
        return
    for row in rows(path):
        kind = text(row.get("Transaction Type")) or text(row.get("TransactionType"))
        if not kind or kind.casefold() not in TRANSACTION_KINDS:
            continue
        yield {
            "reference": text(row.get("Order #") or row.get("Order Number")),
            "kind": kind,
            "amount": money2(row.get("Grand Total")),
            "tax": money2(row.get("Tax")),
            "tax_rate": text(row.get("Tax Rate")),
            "payment_method": text(row.get("Payment Method")),
            "payment_type": text(row.get("Payment Type")),
            "order_date": text(row.get("Order Date")),
            "business_date": canonical_day(row.get("Order Date")) or canonical_day(row.get("Date")),
            "wire_out_fee": money2(row.get("Wire Out Fee")),
            "discount": money2(row.get("Discount")),
            "tips": money2(row.get("Tips")),
            "gift_card": money2(row.get("Gift Cards")),
            "product_markup": money2(row.get("Product Markup")),
            "nontaxable_delivery": money2(row.get("Nontaxable Delivery")),
            "product_total": money2(row.get("Product Total")),
            "raw": row,
        }


def order_records(bundle, cfg, sale_index):
    details = {}
    detail_path = bundle.get("details")
    if detail_path:
        for record in rows(detail_path):
            eid = as_int(record.get("entity_id"))
            if eid is not None:
                details[eid] = record
    sales_by_base = {}
    for sale in sale_index:
        base = order_reference_base(sale["reference"])
        sales_by_base.setdefault(base, []).append(sale)

    path = bundle.get("orders")
    if not path:
        return
    for grid in rows(path):
        eid = as_int(grid.get("entity_id") or grid.get("order_id"))
        require(eid is not None, "Missing order ID.")
        increment = text(grid.get("increment_id") or grid.get("order_number"))
        base, raw_suffix = split_suffix(increment)
        suffix = cfg["channel_suffix_map"].get(raw_suffix, raw_suffix) if raw_suffix else None
        record = _grid_order(grid, eid, increment, base, suffix, cfg)
        candidates = [sale for sale in sales_by_base.get(base, []) if sale["kind"].casefold() == "sale"]
        record["report"] = _match_sale(record, candidates)
        detail = details.get(eid)
        if detail:
            _apply_detail(record, detail)
            record["has_detail"] = True
        for key in (
            "card_message",
            "delivery_instructions",
            "occasion",
            "employee",
            "designer",
            "pickup_time",
            "fsn_number",
            "fsn_status",
        ):
            if grid.get(key) and not record.get(key):
                record[key] = text(grid[key])
        _captured_fields(record, detail or {})
        if detail or _CARD_LABEL.search(record.get("payment_method") or ""):
            _order_card(record, detail or {})
        yield record


def _grid_order(grid, eid, increment, base, suffix, cfg):
    totals = {
        "subtotal": money2(grid.get("subtotal")),
        "delivery_charge": money2(grid.get("shipping_and_handling")),
        "grand_total": money2(grid.get("base_grand_total") or grid.get("grand_total")),
        "base_grand_total": money2(grid.get("base_grand_total")),
        "total_paid": money2(grid.get("total_paid")),
        "total_refunded": money2(grid.get("total_refunded")),
    }
    customer_id = as_int(grid.get("customer_id"))
    email = norm_email(grid.get("customer_email"))
    return {
        "entity_id": eid,
        "increment_id": increment,
        "base": base,
        "channel_suffix": suffix,
        "status": cfg["status_map"].get(
            str(grid.get("status") or "").strip().casefold(), text(grid.get("status"))
        ),
        "created_at": canonical_ts(grid.get("created_at")),
        "updated_at": canonical_ts(grid.get("updated_at")),
        "delivery_date": canonical_day(grid.get("delivery_date")),
        "delivery_status": as_int(grid.get("delivery_status")),
        "delivery_type": as_int(grid.get("delivery_type")),
        "order_type_code": as_int(grid.get("order_type")),
        "customer_id": customer_id,
        "customer_group": text(grid.get("customer_group"))
        if grid.get("customer_group") not in (None, "", "0")
        else None,
        "customer_name": text(grid.get("customer_name")),
        "customer_email": email,
        "guest_email_key": None if customer_id else email,
        "billing_name": text(grid.get("billing_name")),
        "shipping_name": text(grid.get("shipping_name")),
        "billing_addr_raw": text(grid.get("billing_address")),
        "shipping_addr_raw": text(grid.get("shipping_address")),
        "shipping_information": text(grid.get("shipping_information")),
        "store_name": (text(grid.get("store_name")) or "").replace("\n", " / ") or None,
        "currency": text(grid.get("order_currency_code")) or cfg["currency"],
        "payment_method": cfg["payment_method_map"].get(
            str(grid.get("payment_method") or "").strip().casefold(), text(grid.get("payment_method"))
        ),
        "print_status": as_int(grid.get("print_status")),
        "fsn_type": text(grid.get("fsn_type")),
        "fsn_id": text(grid.get("fsn_id")),
        "event": as_int(grid.get("event")),
        "event_reminder_status": as_int(grid.get("event_reminder_status")),
        "event_reminder_email_sent": as_int(grid.get("event_reminder_email_sent")),
        "event_reminder_sms_status": as_int(grid.get("event_reminder_sms_status")),
        "event_reminder_sms_send_date": text(grid.get("event_reminder_sms_send_date")),
        "is_draft": 0,
        "report_tax_rate": None,
        "tax_reported": None,
        "tips": None,
        "gift_card": None,
        "product_markup": None,
        "nontaxable_delivery": None,
        "product_total_reported": None,
        "grand_total_reported": None,
        "items": [],
        "addresses": [],
        **totals,
    }


_CARD_LABEL = re.compile(r"(?:credit card number|card type|expiration date)\s*:", re.I)


def _order_card(record, detail):
    """Use only explicit order-level fields. Never join different card blocks."""
    blocks = [detail.items()]
    nested = detail.get("credit_card")
    if isinstance(nested, dict):
        blocks.append(nested.items())
    for table in detail.get("tables") or []:
        headers = [str(h).casefold().strip() for h in (table.get("headers") or [])]
        if not headers or headers in (["label", "value"], ["credit card"]):
            blocks.append([row for row in table.get("rows") or [] if isinstance(row, list) and len(row) == 2])
    # Some captures flatten a whole card section into a printable label.
    for key in ("payment_method_print", "payment_method"):
        method = record.get(key) or ""
        if _CARD_LABEL.search(method):
            record[key] = "Credit Card" if key == "payment_method_print" else "credit_card"
            blocks.append([line.split(":", 1) for line in method.splitlines() if ":" in line])
    cards = set()
    parser = card_display().floranext
    for block in blocks:
        card, review = parser(block)
        if review:
            record["card_review"] = True
        if card:
            cards.add(card)
    if len(cards) == 1:
        record["imported_card"] = cards.pop()
    elif cards:
        record["card_review"] = True


def _match_sale(record, candidates):
    if not candidates:
        return None
    exact = [sale for sale in candidates if sale["amount"] == record["grand_total"]]
    if len(exact) == 1:
        return exact[0]
    if len(candidates) == 1:
        return candidates[0]
    return None


def _captured_fields(record, detail):
    """Read the structured output of reference/parse_details.py alongside table captures."""
    for key in (
        "order_date_disp",
        "order_type",
        "cash_amount",
        "fsn_number",
        "fsn_status",
        "payment_method_print",
        "pickup_time",
        "house_account_due_date",
        "sender_phone_home",
        "sender_phone_cell",
    ):
        if detail.get(key):
            record[key] = text(detail[key])
    for key in ("has_ticket", "has_invoice", "has_workorder"):
        if isinstance(detail.get(key), bool):
            record[key] = int(detail[key])
    if detail.get("order_status"):
        record["detail_status"] = text(detail["order_status"])
    if detail.get("card_message_detail") and not record.get("card_message"):
        record["card_message"] = text(detail["card_message_detail"])
    if detail.get("delivery_date"):
        record["delivery_date_disp"] = text(detail["delivery_date"])
        record["delivery_date"] = record.get("delivery_date") or canonical_day(detail["delivery_date"])
    for role in ("sender", "recipient"):
        contact = detail.get(role)
        contact = contact if isinstance(contact, dict) else {}
        for field in ("lines", "email", "text"):
            key = role + "_" + field
            value = contact.get(field) or detail.get(key)
            if value:
                record[key] = text(value)
    totals = detail.get("totals")
    if isinstance(totals, dict):
        for label, value in totals.items():
            field = {
                "tax": "tax",
                "sales tax": "tax",
                "credit card fee": "cc_fee",
                "wire out fee": "wire_out_fee",
                "discount": "pos_discount",
                "delivery charge": "delivery_charge",
                "subtotal": "subtotal",
                "grand total": "grand_total",
            }.get(label.strip().rstrip(":").lower())
            if field and record.get(field) is None:
                record[field] = money2(value)
    if not record["items"] and isinstance(detail.get("items"), list):
        for number, item in enumerate(detail["items"], 1):
            require(isinstance(item, dict), "Expected a structured order item.")
            line = {"line_no": as_int(item.get("line_no")) or number}
            line["name"], notes = _product_name_and_notes(item.get("name"), item.get("description"))
            recipe = text(item.get("recipe"))
            if notes or recipe:
                line["recipe"] = "\n".join(dict.fromkeys(filter(None, (notes, recipe))))
            for key in ("variant", "category", "sku", "product_id"):
                line[key] = text(item.get(key))
            for key in ("qty", "price", "subtotal", "tax", "discount", "row_total", "catalog_price"):
                line[key] = money2(item.get(key))
            if item.get("voided") in (1, "1", True):
                line["voided"] = 1
            record["items"].append(line)
    notes = detail.get("notes") or []
    if not isinstance(notes, list):
        notes = [notes]
    record["notes"] = []
    for note in notes:
        note = note if isinstance(note, dict) else {"text": note}
        if text(note.get("text")):
            record["notes"].append(
                {
                    "ts": text(note.get("ts")),
                    "kind": text(note.get("kind")) or "Store Note",
                    "text": text(note["text"]),
                }
            )
    for kind in ("billing", "shipping"):
        raw = record.get(kind + "_addr_raw")
        if raw and not any(a["kind"] == kind for a in record["addresses"]):
            record["addresses"].append({"kind": kind, "raw": raw, **parse_address(raw)})


def _apply_detail(record, detail):
    for table in detail.get("tables") or []:
        headers = [str(header).strip().casefold() for header in (table.get("headers") or [])]
        rows_ = table.get("rows") or []
        if "product" in headers and "row total" in headers:
            record["items"] = _item_rows(rows_, headers)
        if "label" in headers and "value" in headers:
            _label_values(record, rows_)
    record["detail_status"] = text(detail.get("detail_status")) or record.get("detail_status")
    for key in (
        "delivery_instructions",
        "card_message",
        "occasion",
        "designer",
        "employee",
        "notes",
        "ticket_printed",
        "printed_on",
    ):
        if detail.get(key) not in (None, ""):
            record[key] = text(detail.get(key))
    for kind in ("billing", "shipping"):
        raw = detail.get(f"{kind}_addr_raw") or detail.get(f"{kind}_address")
        if raw:
            record["addresses"].append({"kind": kind, "raw": raw, **parse_address(raw)})


def _product_name_and_notes(product, description=None):
    """Use a real description when available and keep source-only Item labels."""
    lines = [line.strip() for line in (text(product) or "").splitlines() if line.strip()]
    extra = [line.strip() for line in (text(description) or "").splitlines() if line.strip()]
    if extra and extra != lines and extra != lines[1:]:
        lines.extend(extra)
    if not lines:
        return None, ""

    name = lines.pop(0)
    if name.casefold() == "item":
        for index, line in enumerate(lines):
            # A grid can list an identifier or size before the arrangement.
            if line.casefold() in {"item", "standard"} or re.fullmatch(r"ID:\s*[A-Za-z0-9_-]+", line, re.I):
                continue
            name = lines.pop(index)
            break
    return name, "\n".join(lines)


def _item_rows(rows_, headers):
    def col(*names):
        for name in names:
            if name in headers:
                return headers.index(name)
        return None

    indexes = {
        "product": col("product", "item"),
        "description": col("description"),
        "category": col("reporting category", "category"),
        "price": col("price"),
        "qty": col("qty", "quantity", "ordered"),
        "subtotal": col("subtotal"),
        "tax": col("tax amount", "tax"),
        "discount": col("discount amount", "discount"),
        "row_total": col("row total", "total"),
    }
    items = []
    for line_no, row in enumerate(rows_, 1):

        def get(key, row=row):
            index = indexes[key]
            if index is None or index >= len(row):
                return None
            return row[index]

        product = text(get("product")) or ""
        description = text(get("description")) or ""
        name, notes = _product_name_and_notes(product, description)
        attributes = "\n".join((product, description))
        match = re.search(r"ID:\s*([A-Za-z0-9_-]+)", attributes)
        sku = match.group(1) if match else None
        variant = "Standard" if "Standard" in attributes else None
        items.append(
            {
                "line_no": line_no,
                "name": name,
                "variant": variant,
                "category": text(get("category")),
                "sku": sku,
                "recipe": notes,
                "qty": money2(get("qty")),
                "price": money2(get("price")),
                "subtotal": money2(get("subtotal")),
                "tax": money2(get("tax")),
                "discount": money2(get("discount")),
                "row_total": money2(get("row_total")),
            }
        )
    return items


def _label_values(record, rows_):
    labels = {
        "order type": "order_type",
        "payment method": "payment_method_print",
        "delivery date": "delivery_date_disp",
        "occasion": "occasion",
        "card message": "card_message",
        "delivery instructions": "delivery_instructions",
    }
    for row in rows_:
        if len(row) < 2:
            continue
        label = str(row[0]).strip().casefold().rstrip(":")
        value = str(row[1]).strip()
        key = labels.get(label)
        if key and value:
            record[key] = value


def _unique_payment_key(seen, reference, kind, identity):
    """One stable identity per report row; repeats get a deterministic suffix.

    Mirrors the original importer, which wrote every report line once. The
    revised engine additionally demands unique keys, so identical source rows
    are disambiguated by their occurrence number (never by a guessed value).
    """
    base = json.dumps([reference, kind, identity])
    count = seen.get(base, 0) + 1
    seen[base] = count
    return base if count == 1 else json.dumps([reference, kind, identity, count])


def payment_records(bundle, orders_by_base, cfg, selected=None):
    sales = list(sale_records(bundle))
    seen = {}
    audit = cfg.setdefault("_payment_audit", [])
    for index, sale in enumerate(sales, 1):
        base = order_reference_base(sale["reference"])
        candidates = orders_by_base.get(base, [])
        event = {
            "transaction_row": index,
            "reference": sale["reference"],
            "kind": sale["kind"],
            "amount": sale["amount"],
            "day": sale["business_date"],
        }
        if not candidates:
            audit.append(dict(event, reason="unmatched"))
            continue
        explicit = as_int(sale["raw"].get("Source Order ID"))
        require(not sale["raw"].get("Source Order ID") or explicit is not None, "Invalid Source Order ID.")
        exact = [o for o in candidates if o["increment_id"] == sale["reference"]]
        pool = exact or candidates
        if explicit is not None:
            matches = [o for o in candidates if o["entity_id"] == explicit]
            require(len(matches) == 1, "Invalid Source Order ID on payment.")
            order = matches[0]
        elif len(pool) > 1:
            by_amount = [o for o in pool if o.get("grand_total") == sale["amount"]]
            order = by_amount[0] if len(by_amount) == 1 else pool[0]
            audit.append(
                dict(
                    event,
                    reason="amount_match" if len(by_amount) == 1 else "first_candidate",
                    candidates=[o["entity_id"] for o in pool],
                    selected=order["entity_id"],
                )
            )
        else:
            order = pool[0]
        if selected is not None and order["entity_id"] not in selected:
            continue
        if not sale["business_date"]:
            audit.append(dict(event, reason="missing_date"))
        raw_amount = str(sale["raw"].get("Grand Total") or "").strip().replace("$", "")
        if raw_amount.startswith("(") and raw_amount.endswith(")"):
            raw_amount = "-" + raw_amount[1:-1]
        amount = money_minor(raw_amount, 2) / 100
        raw = sale["raw"]
        receipt_id = raw.get("Receipt ID") or raw.get("Transaction ID") or raw.get("Payment ID")
        kind = sale["kind"].casefold()
        if kind == "refund" or kind == "house account credit":
            amount = -abs(amount or 0.0)
        if kind == "sale" and not amount:
            cfg["_zero_sales"] = cfg.get("_zero_sales", 0) + 1
            continue
        method = _payment_method(sale, cfg)
        yield {
            "entity_id": order["entity_id"],
            "method": method,
            "amount": amount,
            "kind": sale["kind"],
            "business_date": sale["business_date"],
            "reference": sale["reference"],
            "raw": f"{sale['kind']}: {sale.get('payment_method') or ''} {sale.get('order_date') or ''}".strip(),
            "source_key": _unique_payment_key(
                seen,
                sale["reference"],
                sale["kind"],
                receipt_id or [sale["order_date"], sale["business_date"], method, amount],
            ),
        }


def _payment_method(sale, cfg):
    raw = str(sale.get("payment_method") or "").casefold()
    mapped = cfg["payment_method_map"].get(raw)
    if mapped:
        return mapped
    if "cash" in raw:
        return "cash"
    if "check" in raw:
        return "check"
    if "credit" in raw or "stripe" in raw or "external" in raw:
        return "credit_card"
    if "house" in raw:
        return "house_account"
    return "archive"


def control(row, *names):
    raw = next((row[k] for k in names if k in row), None)
    require(raw is not None and str(raw).strip(), "Missing monetary control. Supply explicit zeros.")
    cents = money_minor(str(raw).strip().removeprefix("$"), 2)
    require(cents >= 0, "Expected separate nonnegative amounts due and credit.")
    return cents / 100


def account_records(bundle):
    for row in rows(bundle["accounts"]) if bundle.get("accounts") else ():
        cid = as_int(row.get("Customer ID") or row.get("customer_id"))
        require(cid is not None, "Map each house account to a Customer ID first.")
        due = control(row, "Due", "due")
        credit = control(row, "Credit", "credit")
        fees = control(row, "Late Fees", "fees") if "Late Fees" in row or "fees" in row else None
        yield {
            "account_id": cid,
            "due": due,
            "credit": credit,
            "fees": fees,
            "net": round(due - credit, 2),
            "raw": row,
        }


def invoice_balance_records(bundle):
    path = bundle.get("remainders") or bundle.get("accounts")
    for row in rows(path) if path else ():
        reference = text(row.get("Order Number") or row.get("Order #") or row.get("invoice"))
        if reference or bundle.get("remainders"):
            require(reference, "Missing invoice reference.")
            yield {
                "reference": reference,
                **({"entity_id": as_int(row["Source Order ID"])} if row.get("Source Order ID") else {}),
                "remaining": control(row, "Remaining", "remaining"),
                "customer_id": as_int(row.get("Customer ID") or row.get("customer_id")),
            }


def report_records(bundle):
    path = bundle.get("sales")
    if not path:
        return
    for row in rows(path):
        yield json.dumps(row, ensure_ascii=False)


def delivery_zip_records(bundle):
    path = bundle.get("delivery")
    for row in rows(path) if path else ():
        pk = as_int(row.get("pk"))
        if pk is None:
            continue
        yield {
            "pk": pk,
            "dest_zip": text(row.get("dest_zip")),
            "price": text(row.get("price")),
            "cost": text(row.get("cost")),
            "tax_rate": text(row.get("tax_rate")),
            "condition_name": text(row.get("condition_name")),
            "condition_value": text(row.get("condition_value")),
            "status": text(row.get("status")),
            "zone": text(row.get("zone")),
        }


def feedback_records(bundle):
    path = bundle.get("reviews")
    for row in rows(path) if path else ():
        yield {
            "customer_name": text(row.get("sender")),
            "message": text(row.get("comment")),
            "status": text(row.get("status")) or "reviewed",
            "created_at": text(row.get("created_at")),
        }


def gallery_records(bundle):
    path = bundle.get("galleries")
    for row in rows(path) if path else ():
        yield {
            "name": text(row.get("title")) or f"Gallery {row.get('entity_id')}",
            "description": text(row.get("text")) or None,
            "created_at": text(row.get("created_at")),
        }


def proposal_records(bundle):
    path = bundle.get("proposals")
    for row in rows(path) if path else ():
        ext = row.get("extension_attributes") or {}
        yield {
            "entity_id": as_int(row.get("entity_id")),
            "type": text(row.get("type")),
            "status": as_int(row.get("status")),
            "payment_status": as_int(row.get("payment_status")),
            "title": text(row.get("title")),
            "notes": text(row.get("notes")),
            "instructions": text(row.get("instructions")),
            "tax_percentage": row.get("tax_percentage"),
            "labor": row.get("labor"),
            "floral_markup": row.get("floral_markup"),
            "supply_markup": row.get("supply_markup"),
            "subtotal": row.get("subtotal"),
            "tax_amount": row.get("tax_amount"),
            "tax_rate_label": text(row.get("tax_rate_label")),
            "grand_total": row.get("grand_total"),
            "total_paid_amount": row.get("total_paid_amount"),
            "is_taxable_charges": row.get("is_taxable_charges"),
            "base_currency_code": text(row.get("base_currency_code")),
            "primary_customer_id": as_int(row.get("primary_customer_id")),
            "location_name": text(ext.get("location_name")),
            "event_date": text(ext.get("event_date")),
            "person_firstname": text(ext.get("person_firstname")),
            "person_lastname": text(ext.get("person_lastname")),
            "image_url": text(row.get("image_url")),
            "raw": row,
        }


def billing_records(bundle):
    path = bundle.get("billing")
    for row in rows(path) if path else ():
        yield {
            "number": text(row.get("number") or row.get("id")),
            "date": text(row.get("date")),
            "description": text(row.get("description") or row.get("Description")),
            "status": "closed" if row.get("closed") else "open",
            "currency": text(row.get("currency")) or "USD",
            "subtotal": money2(row.get("subtotal")),
            "tax": money2(row.get("tax")),
            "total": money2(row.get("total")),
            "amount_paid": money2(row.get("amount_paid")),
            "amount_refunded": money2(row.get("amount_refunded")),
            "amount_due": money2(row.get("amount_due") or row.get("amount_remaining")),
            "closed": 1 if row.get("closed") else 0,
            "customer_account": text(row.get("customer_account")),
            "raw": json.dumps(row, ensure_ascii=False),
        }
