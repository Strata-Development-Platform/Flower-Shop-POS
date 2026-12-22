"""Reconcile stored invoices, tender evidence and archive exports in integer cents."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, DecimalException, ROUND_HALF_UP
import json
import re
from zoneinfo import ZoneInfo

if __package__:
    from .customer_email import is_placeholder
else:
    from customer_email import is_placeholder

SHOP_TIME = ZoneInfo("America/New_York")
ARCHIVE_EXPORTS = ("report_daily_sales", "report_sales", "report_sales_tax")
CANCELLED = {"canceled", "cancelled", "void", "voided", "rejected", "declined", "fsn rejected", "order rejected"}
WIRE_ORDER = "Wire service order"
SHOP_WRITE_OFF = "Shop write-off"
LEGACY_CAPTURE = re.compile(r"\bcaptured\s+amount\s+of\s+(-?\$?[\d,.]+)", re.I)
CAPTURE = re.compile(r"\bcaptured\s+amount\s+of\s+(-?\$?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)(?!\d|[.,]\d)", re.I)
CAPTURED_MONEY = r"\$(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}(?!\d)"
FSN_WEB_TOTALS = re.compile(
    rf"\bOrder\s+Totals\s+(?:Edit\s+)?Grand\s+Total\s+(?P<gross>{CAPTURED_MONEY})"
    rf"\s+Subtotal\s+(?P<subtotal>{CAPTURED_MONEY})"
    rf"(?:\s+Delivery\s+Charge\s+(?P<delivery>{CAPTURED_MONEY}))?"
    rf"\s+Total\s+Tax\s+(?P<tax>{CAPTURED_MONEY})"
    rf"(?:\s+\(\d+(?:\.\d+)?\s*%\)(?:\s+(?P<breakdown>{CAPTURED_MONEY}))?)?"
    r"(?=\s+(?:Cancel|OK)\b|\s*$)", re.I,
)
ACCOUNT_PAYMENT_TYPES = {"house account payment", "house account / payment", "payment on account"}
MONEY_FIELDS = {
    "invoice_total", "subtotal", "merchandise", "discount", "tax", "delivery_charge",
    "cc_fee", "wire_out_fee", "tips", "paid", "refund", "due", "header_paid", "tender_paid",
    "grid_total", "captured_total", "joined_report_total", "billed", "credits", "payments",
    "refunds", "reported_refund", "known_due", "net_invoiced", "net_payments", "price", "line_total", "open_balance",
    "matched_export_total", "distinct_invoice_total", "export_difference", "late_fees", "collected", "written_off",
    "collection_fee_tax", "write_off_value",
}


def cents(value):
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]
    try:
        amount = Decimal(text.replace("$", "").replace(",", ""))
        return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (DecimalException, ValueError, OverflowError):
        return None


def public_money(row):
    return {key: value / 100 if key in MONEY_FIELDS and value is not None else value
            for key, value in row.items()}


def record_type(entry):
    """Display late-fee charges separately while retaining their billing behavior."""
    kind = entry["kind"]
    if kind == "Invoice" and str(entry.get("order_type") or "").strip().casefold() == "house account / late fee":
        return "Late-Fee"
    return kind


def ledger_record(entry):
    if entry["kind"] == "Cancelled":
        return {**entry, **dict.fromkeys(("invoice_total", "tax", "paid", "refund", "due", "header_paid",
                                        "tender_paid", "house_account_due_date", "wire_out_fee"))}
    return entry


def json_object(data):
    if isinstance(data, dict):
        return data
    try:
        parsed = json.loads(data or "")
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def first_amount(*values):
    return next((amount for value in values if (amount := cents(value)) is not None), None)


def order_reference(value):
    return re.sub(r"\s+\([^()]*\)\s*$", "", str(value or "").strip()).casefold()


def captured_fsn_web_tax(order, gross, notes):
    subtotal = cents(order["subtotal"])
    delivery = cents(order["delivery_charge"]) or 0
    if gross is None or subtotal is None:
        return None
    matches = set()
    for note in notes:
        for match in FSN_WEB_TOTALS.finditer(note):
            amounts = {name: cents(value) for name, value in match.groupdict().items()}
            tax = amounts["tax"]
            if (tax is None or amounts["gross"] != gross or amounts["subtotal"] != subtotal
                    or (amounts["delivery"] or 0) != delivery or subtotal + delivery + tax != gross
                    or amounts["breakdown"] not in (None, tax)):
                return None
            matches.add(tax)
    return next(iter(matches)) if len(matches) == 1 else None


def date_text(value, *, utc=False):
    value = str(value or "").strip()
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%m/%d/%Y", "%m/%d/%y", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %I:%M %p",
                    "%A, %B %d, %Y", "%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                continue
        return None
    if stamp.tzinfo is not None or (utc and len(value) > 10):
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        stamp = stamp.astimezone(SHOP_TIME)
    return stamp.date().isoformat()


def order_business_date(created_at, display, *, created_utc):
    return date_text(created_at, utc=created_utc) or date_text(display)


def date_bounds(params):
    try:
        start, end = (date.fromisoformat(params[key]).isoformat() if params.get(key) else None
                      for key in ("from", "to"))
    except ValueError:
        raise ValueError("Enter a valid start and end date.") from None
    if start and end and start > end:
        raise ValueError("The start date must be on or before the end date.")
    return start, end


def within(day, start, end):
    if start or end:
        return bool(day and (not start or day >= start) and (not end or day <= end))
    return True


def buyer_email(value):
    email = str(value or "").strip().casefold()
    return email if not is_placeholder(email) and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) else None


def page_rows(rows, params):
    try:
        size = max(1, min(int(params.get("pageSize", 100)), 250))
        page = max(1, int(params.get("page", 1)))
    except (ValueError, TypeError):
        page, size = 1, 100
    start = (page - 1) * size
    return {"rows": [public_money(row) for row in rows[start:start + size]], "total": len(rows),
            "page": page, "pageSize": size}


def net_30_due_date(business_date):
    return (date.fromisoformat(business_date) + timedelta(days=30)).isoformat()


def is_house(order):
    suffix = str(order.get("channel_suffix") or "").casefold()
    order_type = str(order.get("order_type") or "").casefold()
    return (bool(order.get("house_account_due_date")) or "ha" in suffix.split("-") or order_reference(order.get("increment_id")).endswith("-ha")
            or "house account" in order_type or order_type.strip() in ACCOUNT_PAYMENT_TYPES or house_tender(order))


def house_tender(order):
    labels = {"house account", "houseaccount", "on account", "charge to account", "ha", "apayment house"}
    return any(" ".join(re.sub(r"[_-]", " ", str(order.get(key) or "")).casefold().split()) in labels
               for key in ("payment_method", "payment_method_print"))


def is_wire_out(order):
    return any("wire out" in str(order.get(key) or "").casefold()
               for key in ("channel_suffix", "order_type", "increment_id"))


def is_cancelled(status, detail_status):
    return any(str(value or "").strip().casefold() in CANCELLED for value in (status, detail_status))


def order_kind(order, lines, gross):
    if is_cancelled(order.get("status"), order.get("detail_status")):
        return "Cancelled"
    if order.get("is_draft"):
        return "Draft"
    if order["source"] == "clone" and order.get("payment_method") == "fsn-provider":
        return WIRE_ORDER
    if order["source"] == "clone" and order.get("payment_method") == "write_off":
        return SHOP_WRITE_OFF
    if lines and all(line["voided"] for line in lines):
        return "Voided"
    if any(line["voided"] for line in lines):
        return "Review void"
    names = {str(line["name"] or "").strip().casefold() for line in lines}
    label = str(order.get("order_type") or "").strip().casefold()
    if names and names <= {"balance forward", "balance brought forward"}:
        return "Balance forward"
    if label in ACCOUNT_PAYMENT_TYPES:
        return "Account payment"
    if gross is None:
        return "Missing invoice total"
    return "Credit" if gross < 0 else "Invoice"


def payment_evidence(order, tenders, gross, capture_pattern=CAPTURE):
    """An order header is one aggregate, while captured tenders are evidence for it."""
    notes = []
    edited_house = order.get("pricing_edited") and is_house(order)
    header = cents(order.get("total_paid"))
    seen = set()
    accepted = []
    for tender in tenders:
        method = str(tender["method"] or "").casefold()
        raw = str(tender["raw"] or "").strip()
        recorded = cents(tender["amount"])
        if order["source"] == "clone" and method == "recorded" and order["order_type"] == "Subscription / Standing Order":
            notes.append("Standing order has an automatic payment entry")
            continue
        if tender["source"] != "clone" and method == "online" and raw:
            match = capture_pattern.search(raw)
            recorded = cents(match[1]) if match else None
        if recorded is None or recorded < 0:
            notes.append("Payment entry needs review")
            continue
        if tender["source"] != "clone" and raw:
            key = (method, " ".join(raw.casefold().split()))
            if key in seen:
                notes.append("Duplicate archived payment entry")
                continue
            seen.add(key)
        accepted.append(recorded)
    tender_total = sum(accepted) if accepted else None
    if header is not None and header < 0:
        header = None
        notes.append("Invalid order payment total")
    if header is not None and tender_total is not None and header != tender_total:
        notes.append("Order payment total differs from payment entries")
    if header is not None:
        paid, source = header, "Order payment total"
    elif tender_total is not None and (edited_house or not (gross is not None and gross >= 0 and tender_total > gross)):
        paid, source = tender_total, "Recorded payment entries"
    elif tender_total is not None:
        paid, source = None, "Needs review"
        notes.append("Payment entries exceed invoice total")
    elif order["source"] == "clone" and not notes:
        paid, source = 0, "Billed to house account" if order.get("house_account_due_date") else "No payment recorded"
    else:
        paid, source = None, "Unknown"
    if paid is not None and gross is not None and gross >= 0 and paid > gross and not edited_house:
        notes.append("Recorded payment exceeds invoice total")
    return paid, source, header, tender_total, notes


def summarize(entries):
    totals = dict.fromkeys(("invoices", "billed", "credits", "tax", "payments", "refunds", "known_due",
                            "missing_payment", "missing_tax"), 0)
    for entry in entries:
        if not entry["included"] or entry["kind"] == "Cancelled":
            continue
        kind = entry["kind"]
        if kind == "Invoice":
            totals["invoices"] += 1
            totals["billed"] += entry["invoice_total"]
            totals["missing_payment"] += entry["due"] is None
            totals["known_due"] += entry["due"] or 0
        elif kind == "Credit":
            totals["credits"] -= entry["invoice_total"]
        if kind in {"Invoice", "Credit"}:
            totals["tax"] += entry["tax"] or 0
            totals["missing_tax"] += entry["tax"] is None
        if kind in {"Invoice", "Credit", "Account payment"}:
            totals["payments"] += entry["paid"] or 0
            totals["refunds"] += entry["refund"] or 0
    totals["net_invoiced"] = totals["billed"] - totals["credits"]
    totals["net_payments"] = totals["payments"] - totals["refunds"]
    return totals


class OrderReferenceIndex:
    def __init__(self, orders):
        self.by_id = {}
        self.by_reference = defaultdict(list)
        self.by_number = defaultdict(set)
        self.tax_rows = None
        for eid, increment_id in orders:
            ref = order_reference(increment_id)
            self.by_id[eid] = ref
            if ref:
                self.by_reference[ref].append(eid)
                self.by_number[ref.split("-", 1)[0]].add(ref)

    @classmethod
    def from_database(cls, db):
        return cls(db.execute("SELECT entity_id,increment_id FROM orders"))

    @staticmethod
    def ticket_number(increment_id):
        number = order_reference(increment_id).split("-", 1)[0]
        return number if number.isascii() and number.isdecimal() and len(number) >= 5 else None

    @classmethod
    def for_ticket(cls, db, number):
        """Narrow numeric tickets to a superset of the matching channel family.

        Keep all channels for ambiguous bare tax references and all copies for
        duplicate detection. The usual normalization still decides every match.
        """
        index = cls(db.execute(
            "SELECT entity_id,increment_id FROM orders WHERE instr(increment_id, ?) > 0 "
            "OR typeof(increment_id)='blob'", (number,)))
        index.tax_rows = index.read_tax(db, number=number)
        return index

    def export_reference(self, row):
        ref = order_reference(row.get("Order #"))
        if ref.isdecimal():
            channels = self.by_number.get(ref, ())
            if len(channels) > 1:
                # A bare archived reference does not identify a channel when several match.
                return ""
            if len(channels) == 1 and ref not in self.by_reference:
                return next(iter(channels))
        return ref

    def read_tax(self, db, references=None, *, number=None):
        references = self.by_reference if references is None else references
        rows = defaultdict(list)
        # ASCII digits survive JSON encoding except for Unicode escapes. Include
        # escaped and binary imports for normal decoding even without a literal hit.
        records = (db.execute("SELECT data FROM report_sales_tax") if number is None else
                   db.execute("SELECT data FROM report_sales_tax WHERE instr(data, ?) > 0 "
                              "OR instr(data, ?) > 0 OR typeof(data)='blob'", (number, r"\u")))
        for (data,) in records:
            row = json_object(data)
            ref = self.export_reference(row)
            if ref and ref in references:
                rows[ref].append(row)
        return rows


def period_order_ids(db, start, end):
    """Use the same shop-day rules as the ledger before loading items, tenders and tax."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    edited = set()
    if "order_edit_balances" in tables:
        edited = {row[0] for row in db.execute("SELECT entity_id FROM order_edit_balances")}
    selected = set()
    for eid, created, display, source in db.execute(
            "SELECT entity_id,created_at,order_date_disp,source FROM orders"):
        day = order_business_date(created, display, created_utc=source == "clone" or eid in edited)
        if within(day, start, end):
            selected.add(eid)
    # Reversals post on their own day, even when the original invoice is older.
    if "order_reversals" in tables:
        selected.update(eid for eid, posted in db.execute("SELECT entity_id,posted_at FROM order_reversals")
                        if within(date_text(posted, utc=True), start, end))
    return selected


class OrderLedger:
    def __init__(self, db, entity_id=None, *, entity_ids=None, capture_pattern=CAPTURE, reference_index=None):
        self.db = db
        self.entity_ids = tuple(entity_ids) if entity_ids is not None else None
        scope, args = "", ()
        selected = set((entity_id,) if entity_id is not None else self.entity_ids or ())
        if reference_index is None:
            reference_index = (OrderReferenceIndex.from_database(db) if selected or self.entity_ids is None
                               else OrderReferenceIndex(()))
        self.reference_index = reference_index
        self.by_reference = reference_index.by_reference
        if entity_id is not None or self.entity_ids is not None:
            # A page can contain only one buyer from a conflicting duplicate invoice.
            references = {reference_index.by_id.get(eid) for eid in selected}
            for ref in references:
                selected.update(self.by_reference.get(ref, ()))
        if entity_id is not None:
            args = tuple(sorted(selected))
            scope = " WHERE entity_id IN (" + ",".join("?" for _ in args) + ")"
        elif self.entity_ids is not None:
            args = (json.dumps(sorted(selected)),)
            scope = " WHERE entity_id IN (SELECT value FROM json_each(?))"
        self.raw_orders = [dict(row) for row in db.execute("SELECT * FROM orders" + scope + " ORDER BY entity_id", args)]
        edited = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_edit_balances'").fetchone():
            edited = dict(db.execute("SELECT entity_id,balance_cents FROM order_edit_balances"))
        for order in self.raw_orders:
            if order["entity_id"] in edited:
                order["pricing_edited"] = True
        self.rejected_ids = set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fsn_orders'").fetchone():
            if __package__:
                from .fsn_orders import rejected_order
            else:
                from fsn_orders import rejected_order
            if db.execute("SELECT 1 FROM fsn_orders WHERE state='rejected' LIMIT 1").fetchone():
                filter_sql = "entity_id IN (SELECT value FROM json_each(?)) AND " if entity_id is not None or self.entity_ids is not None else ""
                filter_args = (json.dumps([row["entity_id"] for row in self.raw_orders]),) if filter_sql else ()
                self.rejected_ids = {row[0] for row in db.execute("SELECT entity_id FROM orders WHERE " + filter_sql + rejected_order(), filter_args)}
        self.lines = defaultdict(list)
        for row in db.execute("SELECT * FROM order_items" + scope + " ORDER BY entity_id,line_no,id", args):
            self.lines[row["entity_id"]].append(dict(row))
        tenders = defaultdict(list)
        for row in db.execute("SELECT entity_id,method,amount,raw,source FROM payments" + scope + (" AND" if scope else " WHERE") + " source<>'pos-collection' ORDER BY id", args):
            tenders[row["entity_id"]].append(dict(row))
        tax_rows = reference_index.tax_rows
        if tax_rows is None:
            references = {reference_index.by_id[order["entity_id"]] for order in self.raw_orders}
            tax_rows = reference_index.read_tax(db, references) if references else {}
        tax_reviews = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoice_tax_reviews'").fetchone():
            tax_reviews = {row["entity_id"]: dict(row) for row in db.execute(
                "SELECT entity_id,order_reference,business_date,invoice_total_cents,tax_cents"
                " FROM invoice_tax_reviews" + scope, args)}
        fsn_web_orders = {order["entity_id"] for order in self.raw_orders if order["source"] != "clone"
                          and cents(order["tax"]) in (None, 0)
                          and reference_index.by_id[order["entity_id"]].endswith("-fsn-web")}
        totals_notes = defaultdict(list)
        if fsn_web_orders:
            for row in db.execute("""SELECT entity_id,text FROM notes
                    WHERE entity_id IN (SELECT value FROM json_each(?)) AND source='archive'
                      AND lower(trim(kind))='store note' AND text LIKE '%Order Totals%Total Tax%'""",
                                  (json.dumps(sorted(fsn_web_orders)),)):
                totals_notes[row["entity_id"]].append(row["text"])
        self.buyers = {}
        self.entries = {}
        for order in self.raw_orders:
            eid = order["entity_id"]
            self.buyers[eid] = order["customer_id"] or buyer_email(order["guest_email_key"]) or buyer_email(order["customer_email"])
            self.entries[eid] = self.build_entry(order, self.lines[eid], tenders[eid],
                                                tax_rows.get(reference_index.by_id[eid], ()),
                                                tax_reviews.get(eid), capture_pattern, totals_notes.get(eid))
        for eid, balance in edited.items():
            if balance is not None and eid in self.entries and self.entries[eid]["house"] and self.entries[eid]["kind"] == "Invoice":
                self.entries[eid]["due"] = balance
        self.mark_duplicate_orders()
        self.reversals = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='order_reversals'").fetchone():
            for reversal in db.execute('SELECT * FROM order_reversals' + scope, args):
                eid = reversal['entity_id']
                if eid not in self.entries:
                    continue
                original = json.loads(reversal['snapshot'])
                current = self.entries[eid]
                self.entries[eid] = {**current, 'kind':original['kind'], 'record_type':original['record_type'],
                    'due':0, 'removed':True, 'flags':[], 'removal_at':reversal['posted_at']}
                if original['kind'] == 'Draft':
                    continue
                self.reversals[eid] = {**original, 'kind':'Credit', 'record_type':'House Account credit — order reversal' if original['house'] else 'Order reversal',
                    'invoice_total':-reversal['cents'], 'tax':-reversal['tax_cents'], 'paid':0, 'refund':0,
                    'due':0, 'header_paid':0, 'tender_paid':0, 'flags':[], 'order_reversal':True,
                    'business_date':date_text(reversal['posted_at'],utc=True), 'removed':True}

    def export_rows(self, table):
        return (json_object(row[0]) for row in self.db.execute(f"SELECT data FROM {table}"))

    def export_reference(self, row):
        return self.reference_index.export_reference(row)

    def build_entry(self, order, lines, tenders, tax_rows, tax_review=None, capture_pattern=CAPTURE, totals_notes=None):
        eid = order["entity_id"]
        clone = order["source"] == "clone" or order.get("pricing_edited", False)
        gross = first_amount(order["grand_total"], order["base_grand_total"]) if clone else first_amount(
            order["base_grand_total"], order["grand_total"])
        source = ("POS order" if clone else
                  "Archived order grid" if cents(order["base_grand_total"]) is not None else "Captured invoice or order detail")
        grid = cents(order["base_grand_total"])
        captured = cents(order["grand_total"])
        joined = cents(order["grand_total_reported"])
        report_totals = {amount for row in tax_rows if (amount := cents(row.get("Grand Total"))) is not None}
        flags = []
        if gross is None and not clone and len(report_totals) == 1:
            gross, source = next(iter(report_totals)), "Matched archive export"
        if not clone and grid is not None and captured is not None and grid != captured:
            flags.append("Archived invoice and grid totals differ")
        if not clone and (len(report_totals) > 1 or any(total != gross for total in report_totals)):
            flags.append("Archived report totals differ or include amendments")
        if not clone and joined is not None and gross is not None and joined != gross:
            flags.append("Stored archive report total differs from invoice")
        tax = cents(order["tax"])
        tax_source = "POS order" if clone else "Captured invoice or order detail"
        if not clone:
            matching_tax = {amount for row in tax_rows
                            if gross is not None and cents(row.get("Grand Total")) == gross
                            and (amount := cents(row.get("Tax"))) is not None}
            if len(matching_tax) == 1:
                report_tax = next(iter(matching_tax))
                if tax is not None and report_tax != tax:
                    flags.append("Archived tax differs from captured invoice")
                tax, tax_source = report_tax, "Matching archive tax row"
            elif len(matching_tax) > 1:
                tax, tax_source = None, "Needs review"
                flags.append("Archive tax rows disagree")
            elif tax in (None, 0) and cents(order["tax_reported"]) not in (None, 0):
                tax, tax_source = None, "Needs review"
                flags.append("Archive tax needs a matching invoice")
        kind = "Cancelled" if eid in self.rejected_ids else order_kind(order, lines, gross)
        day = order_business_date(order["created_at"], order["order_date_disp"], created_utc=clone)
        if (tax is None and not clone and kind == "Invoice" and tax_review
                and tax_review["order_reference"] == order_reference(order["increment_id"])
                and tax_review["business_date"] == day and tax_review["invoice_total_cents"] == gross):
            tax, tax_source = tax_review["tax_cents"], "Verified imported invoice export"
            if "Archive tax needs a matching invoice" in flags:
                flags.remove("Archive tax needs a matching invoice")
        if (tax is None and kind == "Invoice" and totals_notes and "Archive tax rows disagree" not in flags
                and captured in (None, gross)):
            note_tax = captured_fsn_web_tax(order, gross, totals_notes)
            if note_tax is not None and cents(order["tax_reported"]) in (None, 0, note_tax):
                tax, tax_source = note_tax, "Captured FSN-Web order totals"
                if "Archive tax needs a matching invoice" in flags:
                    flags.remove("Archive tax needs a matching invoice")
        if kind in {"Voided", "Review void", "Missing invoice total"}:
            flags.append(kind if kind != "Review void" else "Voided line has no posted invoice adjustment")
        paid, payment_source, header_paid, tender_paid, payment_flags = payment_evidence(order, tenders, gross, capture_pattern)
        flags.extend(payment_flags)
        payment_conflict = header_paid is not None and tender_paid is not None and header_paid != tender_paid
        refund = cents(order["total_refunded"])
        refund = abs(refund) if refund is not None else None
        reported_refund = refund
        # A negative invoice, cancellation or house-account reversal does not prove money was returned.
        if refund and order["source"] != "clone" and kind != "Cancelled" and (
                paid is None or paid < refund or tender_paid is None or tender_paid < refund
                or payment_conflict or is_house(order)):
            flags.append("Reported refund needs proof of money returned")
            refund = 0
        if refund and (paid is None or refund > paid):
            flags.append("Recorded refund exceeds known payments")
        if paid and kind not in {"Invoice", "Credit", "Account payment"}:
            flags.append("Payment recorded on an order outside sales")
        if kind == "Invoice" and paid is None:
            flags.append("Invoice payment total is unknown")
        if order.get("credit_memo_note") and not refund:
            flags.append("Credit memo note has no recorded refund")
        if kind in {"Invoice", "Credit"} and tax is None:
            flags.append("Invoice tax is unknown")
        if not day:
            flags.append("Order date is unknown")
        currency = str(order["currency"] or "USD").upper()
        if currency != "USD":
            flags.append("Invoice currency is outside USD reports")
        return {
            "entity_id": eid, "increment_id": order["increment_id"], "source": order["source"],
            "selling_location_id": order.get("selling_location_id") or 1,
            "business_date": day, "delivery_date": date_text(order["delivery_date"]),
            "kind": kind, "record_type": record_type({**order, "kind": kind}),
            "included": currency == "USD", "currency": currency,
            "invoice_total": gross, "invoice_source": source if gross is not None else "Unknown",
            "tax": tax, "tax_source": tax_source if tax is not None else "Unknown", "paid": paid,
            "reported_refund": reported_refund,
            "payment_source": payment_source, "refund": refund, "header_paid": header_paid,
            "tender_paid": tender_paid, "grid_total": grid, "captured_total": captured,
            "joined_report_total": joined,
            "due": 0 if kind == SHOP_WRITE_OFF and paid == 0 else max(gross - paid, 0) if kind == "Invoice" and paid is not None and not payment_conflict else None,
            "house": is_house(order), "house_account_due_date": order.get("house_account_due_date"),
            "wire_out": is_wire_out(order), "customer_id": order["customer_id"],
            "customer_name": order["customer_name"], "order_type": order["order_type"],
            "employee": order["employee"], "detail_status": order["detail_status"] or order["status"],
            "wire_out_fee": cents(order["wire_out_fee"]), "flags": sorted(set(flags)),
        }

    def mark_duplicate_orders(self):
        for ids in self.by_reference.values():
            if len(ids) < 2:
                continue
            rows = [self.entries[eid] for eid in ids if eid in self.entries]
            if len(rows) < 2:
                continue
            fingerprints = {(self.buyers[row["entity_id"]], row["kind"], row["currency"], row["invoice_total"],
                             row["tax"], row["paid"], row["refund"], row["business_date"]) for row in rows}
            same_buyer = self.buyers[rows[0]["entity_id"]] is not None
            if len(fingerprints) == 1 and same_buyer:
                for row in rows[1:]:
                    row["included"] = False
                    row["flags"].append("Duplicate copy of invoice")
            else:
                for row in rows:
                    row["included"] = False
                    row["flags"].append("Conflicting duplicate invoice reference")

    def selection(self, start, end):
        return sorted((row for row in (*self.entries.values(), *self.reversals.values()) if within(row["business_date"], start, end)),
                      key=lambda row: (row["business_date"] or "", row["entity_id"]), reverse=True)

    def export_checks(self, start, end):
        checks = []
        for table in ARCHIVE_EXPORTS:
            counter = Counter()
            counts = Counter()
            matched_amounts = {}
            export_total = 0
            for raw in self.export_rows(table):
                reference = self.export_reference(raw)
                candidates = [self.entries[eid] for eid in self.by_reference.get(reference, [])
                              if self.entries[eid]["included"]]
                entry = candidates[0] if len(candidates) == 1 else None
                if entry and entry["kind"] == "Cancelled":
                    continue
                day = entry["business_date"] if entry else date_text(raw.get("Order Date"))
                if not within(day, start, end):
                    continue
                counts["rows"] += 1
                if not raw.get("Order #"):
                    counts["rows_without_reference"] += 1
                    continue
                counter[reference or order_reference(raw.get("Order #"))] += 1
                if entry is None:
                    counts["unmatched_rows"] += 1
                    continue
                counts["matched_rows"] += 1
                grand = cents(raw.get("Grand Total"))
                if grand is not None and entry["invoice_total"] is not None:
                    export_total += grand
                    matched_amounts[entry["entity_id"]] = entry["invoice_total"]
                    if grand != entry["invoice_total"]:
                        counts["different_totals"] += 1
            distinct_total = sum(matched_amounts.values())
            checks.append({"export": table, "rows": counts["rows"],
                           "duplicate_rows": sum(n - 1 for n in counter.values()),
                           "unmatched_rows": counts["unmatched_rows"], "matched_rows": counts["matched_rows"],
                           "rows_without_reference": counts["rows_without_reference"],
                           "different_totals": counts["different_totals"],
                           "matched_export_total": export_total if matched_amounts else None,
                           "distinct_invoice_total": distinct_total if matched_amounts else None,
                           "export_difference": export_total - distinct_total if matched_amounts else None})
        return checks


def grouped_totals(rows, field, group):
    groups = defaultdict(list)
    for row in rows:
        if row["included"] and row["kind"] != "Cancelled":
            groups[group(row)].append(row)
    return [{field: key, **summarize(entries)} for key, entries in sorted(groups.items())]


def item_report(ledger, entries, report):
    details = []
    for order in entries:
        if not order["included"] or (order["kind"] != "Invoice" and not order.get('order_reversal')):
            continue
        for line in ledger.lines[order["entity_id"]]:
            if line["voided"]:
                continue
            price = cents(line["price"])
            quantity = line["qty"]
            subtotal = cents(line["subtotal"])
            if subtotal is None and price is not None and quantity is not None:
                try:
                    subtotal = int((Decimal(str(quantity)) * price).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                except (ValueError, DecimalException):
                    pass
            discount = abs(cents(line["discount"]) or 0)
            net = subtotal - discount if subtotal is not None else None
            tax = cents(line["tax"])
            details.append({
                "entity_id": order["entity_id"], "increment_id": order["increment_id"],
                "business_date": order["business_date"], "line_no": line["line_no"],
                "name": line["name"] or "Unnamed item", "sku": line["sku"], "category": line["category"] or "Uncategorized",
                "qty": quantity, "price": price, "merchandise": net, "discount": discount, "tax": tax,
                "line_total": net + tax if net is not None and tax is not None else cents(line["row_total"]),
            })
            if order.get('order_reversal'):
                for field in ('qty','merchandise','discount','tax','line_total'):
                    if details[-1][field] is not None:
                        details[-1][field] = -details[-1][field]
    if report == "by-item":
        return details
    groups = defaultdict(list)
    for line in details:
        key = line["category"] if report == "by-category" else (line["sku"] or line["name"]).casefold()
        groups[key].append(line)
    rows = []
    for lines in groups.values():
        label = "category" if report == "by-category" else "name"
        rows.append({
            label: lines[0][label], "sku": lines[0]["sku"] if report == "by-product" else None,
            "invoices": len({line["entity_id"] for line in lines}), "items": len(lines),
            "merchandise": sum(line["merchandise"] or 0 for line in lines),
            "discount": sum(line["discount"] for line in lines),
            "tax": sum(line["tax"] or 0 for line in lines),
            "missing_tax": sum(line["tax"] is None for line in lines),
            "missing_merchandise": sum(line["merchandise"] is None for line in lines),
        })
    return sorted(rows, key=lambda row: row["merchandise"], reverse=True)


ZERO_DECIMAL_STRIPE = {
    "BIF", "CLP", "DJF", "GNF", "JPY", "KMF", "KRW", "MGA", "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF",
}


def vendor_date(value):
    text = str(value or "")
    if text.isdecimal() and len(text) >= 9:
        try:
            return datetime.fromtimestamp(int(text), tz=timezone.utc).date().isoformat()
        except (OverflowError, ValueError, OSError):
            return None
    return date_text(value)


def vendor_invoice(row, raw=None):
    """Decode retained Stripe invoice amounts once, including on pre-fix databases."""
    raw = json_object(row.get("raw")) if raw is None else raw
    stripe = raw.get("object") == "invoice"
    currency = str(raw.get("currency") or row.get("currency") or "USD").upper()
    scale = 1 if currency in ZERO_DECIMAL_STRIPE else 100

    def minor(name):
        value = raw.get(name)
        return value / scale if isinstance(value, int) and not isinstance(value, bool) else None

    fields = ("subtotal", "tax", "total", "amount_paid", "amount_refunded", "amount_due")
    amounts = {key: minor(key) if stripe else row.get(key) for key in fields}
    remaining = minor("amount_remaining") if stripe else None
    due = cents(amounts["amount_due"])
    paid = cents(amounts["amount_paid"])
    if remaining is None and due is not None and paid is not None:
        remaining = max(due - paid, 0) / 100
    flags = []
    if stripe and amounts["total"] is None:
        flags.append("Vendor invoice total is missing")
    if stripe and due is not None and paid is not None and remaining is not None and cents(remaining) != max(due - paid, 0):
        flags.append("Vendor balance differs from amount due less payments")
    return {
        "id": row.get("id"), "number": raw.get("number") or row.get("number"),
        "date": vendor_date(raw.get("date") or row.get("date")), "status": raw.get("status") or row.get("status"),
        "description": raw.get("description") or row.get("description"), "currency": currency,
        "closed": bool(row.get("closed")), **amounts, "amount_remaining": remaining,
        "credits_applied": minor("post_payment_credit_notes_amount") if stripe else None,
        "flags": flags,
    }


def vendor_history(db):
    invoices = {}
    for row in db.execute("SELECT * FROM billing_invoices ORDER BY id"):
        invoice = vendor_invoice(dict(row))
        key = (invoice["currency"], invoice["number"] or invoice["id"])
        if key in invoices:
            invoice["flags"].append("Duplicate vendor invoice reference")
        invoices[key] = invoice
    return sorted(invoices.values(), key=lambda row: (row["date"] or "", row["id"]), reverse=True)
