"""Dated receipts, house-account billing, and archived activity by payment type."""

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

if __package__:
    from . import financials, imported_payments, location_api, payment_types
else:
    import financials, imported_payments, location_api, payment_types


TOTALS = ("received", "refunded", "net_received", "house_billed", "archive_adjustments", "store_credit_used")


def dates(params):
    period = params.get("period", "daily")
    if period == "custom":
        start, end = financials.date_bounds(params)
        if not start or not end:
            raise ValueError("Choose both dates for a custom report.")
        return start, end
    try:
        day = date.fromisoformat(params["date"]) if params.get("date") else datetime.now(financials.SHOP_TIME).date()
        start = end = day
        if period == "weekly":
            start = day - timedelta(days=day.weekday())
            end = start + timedelta(days=6)
        elif period == "monthly":
            start = day.replace(day=1)
            end = day.replace(day=monthrange(day.year, day.month)[1])
        elif period == "yearly":
            start = day.replace(month=1, day=1)
            end = day.replace(month=12, day=31)
        elif period != "daily":
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("Choose a valid report period and date.") from None
    return start.isoformat(), end.isoformat()


def is_archived_adjustment(method):
    name = payment_types.archive_label(method).casefold().replace("-", " ")
    return "write off" in name or name == "house account credit"


def imported_order_methods(db, location):
    labels = set()
    by_code = defaultdict(set)
    for row in db.execute("""SELECT DISTINCT payment_method,payment_method_print FROM orders WHERE source<>'clone'
            AND (? IS NULL OR coalesce(selling_location_id,1)=?)""", (location, location)):
        raw, printed = (payment_types.archive_label(value) for value in row)
        if printed and not is_split(printed):
            labels.add(printed)
            if raw.startswith("apayment_custom_"):
                by_code[raw].add(printed)
        if raw and not raw.startswith("apayment_custom_"):
            labels.add(raw)
    mapping = {code: next(iter(names)) for code, names in by_code.items() if len(names) == 1}
    return labels, mapping


def historical_types(db, location):
    labels, mapping = imported_order_methods(db, location)
    if imported_payments.report_exists(db):
        for row in db.execute("""SELECT DISTINCT p.method FROM imported_payment_activity p
                LEFT JOIN orders o USING(entity_id) WHERE (? IS NULL OR coalesce(o.selling_location_id,1)=?)
                AND p.method IS NOT NULL""", (location, location)):
            labels.add(row[0])
    kinds = [payment_types.identity(label) for label in sorted(labels, key=lambda value: (value.casefold(), value))]
    return kinds, mapping


def recorded_types(db, location):
    scope = (location, location)
    labels = {row[0] for row in db.execute("""
        SELECT DISTINCT method FROM payments WHERE source='clone' AND (? IS NULL OR coalesce(collection_location_id,1)=?)
        UNION SELECT DISTINCT method FROM invoice_collections WHERE (? IS NULL OR location_id=?)""", (*scope, *scope))}
    if has_proposals(db):
        labels.update(row[0] for row in db.execute("""SELECT DISTINCT a.method FROM proposal_payments a
            JOIN proposals p ON p.entity_id=a.proposal_id WHERE (? IS NULL OR coalesce(p.location_id,1)=?)""", scope))
    return dict(payment_types.identity(value) for value in sorted(labels, key=payment_types.normalize))


def is_split(label):
    return payment_types.archive_label(label).casefold().startswith("split payment")


def archive_activity(db, ledger, start, end, location, method_names):
    orders = {order["entity_id"]: order for order in ledger.raw_orders}
    # Keep the original split billing amount stable after later account collections.
    def house_amount(entry):
        order = orders[entry["entity_id"]]
        total = entry["invoice_total"]
        if order["source"] == "clone" and order["payment_method"] == payment_types.SPLIT:
            paid = db.execute("""SELECT coalesce(sum(round(amount*100)),0)
                FROM payments WHERE entity_id=? AND source='clone'""", (entry["entity_id"],)).fetchone()[0]
            remainder = max(abs(total) - int(paid), 0)
            return -remainder if total < 0 else remainder
        return total

    for entry in ledger.selection(start, end):
        if entry.get('order_reversal') and entry['house'] and (location is None or entry['selling_location_id']==location):
            yield (entry['business_date'],entry['increment_id'],payment_types.HOUSE,'House Account credit — order reversal','house_billed',house_amount(entry))
        if not entry["included"] or entry["kind"] != "Invoice":
            continue
        if location is not None and entry["selling_location_id"] != location:
            continue
        order = orders[entry["entity_id"]]
        raw = payment_types.normalize(order["payment_method"])
        label = order["payment_method_print"] or method_names.get(raw)
        if not label and not raw.startswith("apayment_custom_"):
            label = raw
        day, reference = entry["business_date"], entry["increment_id"]
        billed = (entry["house_account_due_date"] if entry["source"] == "clone"
                  else entry["house"] or payment_types.identity(label)[0] == payment_types.HOUSE)
        if billed:
            if entry["invoice_total"] > 0 and (not is_split(label) or (
                    order["source"] == "clone" and raw == payment_types.SPLIT)):
                yield (day, reference, payment_types.HOUSE, "House-account charge", "house_billed", house_amount(entry))
        elif entry["source"] != "clone" and entry["paid"] and 0 < entry["paid"] <= entry["invoice_total"] and entry["due"] is not None:
            method = None if is_split(label) else label
            yield (day, reference, method, "Archived checkout payment", "received", entry["paid"])
    if not imported_payments.report_exists(db):
        return
    for row in db.execute(f"""SELECT p.*,o.increment_id,{imported_payments.ORDER_STATUS}
            FROM imported_payment_activity p JOIN orders o USING(entity_id)
            WHERE NOT p.requires_review AND p.payment_date BETWEEN ? AND ?
            AND (? IS NULL OR coalesce(o.selling_location_id,1)=?)""", (start, end, location, location)):
        if imported_payments.cancelled_order(row) or not row["amount_cents"]:
            continue
        method, kind, amount = row["method"], row["kind"], row["amount_cents"]
        # Imported refunds and account credits can be bookkeeping entries.
        tender = (kind == "House Account Payment" and amount > 0 and not is_archived_adjustment(method)
                  and payment_types.identity(method)[0] != payment_types.HOUSE)
        bucket = "received" if tender else "archive_adjustments"
        yield (row["payment_date"], row["increment_id"], method, f"Archived {kind.lower()}", bucket, amount)


def has_proposals(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='proposals'").fetchone() is not None


def proposal_activity(db, start, end, location, *, recorded_only=False):
    if not has_proposals(db):
        return
    # Online card fees are collected in addition to the principal applied to the event.
    online = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='request_payments'").fetchone():
        online = dict(db.execute("""SELECT ledger_key,fee+tax FROM request_payments
            WHERE ledger_key LIKE 'proposal_payments:%' AND posted IS NOT NULL"""))
    for row in db.execute("""SELECT a.id,a.proposal_id,a.amount,a.method,a.kind,a.paid_on,a.created_at,a.source,a.check_number
            FROM proposal_payments a JOIN proposals p ON p.entity_id=a.proposal_id
            WHERE (? IS NULL OR coalesce(p.location_id,1)=?)""", (location, location)):
        if recorded_only and row["source"] != "clone":
            continue
        day = financials.date_text(row["paid_on"] or row["created_at"], utc=row["source"] == "clone")
        amount = financials.cents(row["amount"])
        if financials.within(day, start, end) and amount and amount > 0:
            activity = {"deposit": "Proposal deposit", "retainer": "Proposal retainer"}.get(row["kind"], "Proposal payment")
            bucket = "archive_adjustments" if payment_types.identity(row["method"])[0] == payment_types.HOUSE else "received"
            amount += online.get(f"proposal_payments:{row['id']}", 0)
            yield (day, f"Proposal {row['proposal_id']}", row["method"], activity, bucket, amount, row["check_number"])


def report(db, ledger, params, location):
    start, end = dates(params)
    historical, method_names = historical_types(db, location)
    types = {**payment_types.STANDARD, **dict(historical), **recorded_types(db, location)}
    configured = payment_types.configured(db)
    types.update({code: row["name"] for code, row in configured.items()})
    chosen = params.get("payment_type")
    totals = defaultdict(Counter)
    transactions = []

    def add(day, reference, method, activity, bucket, cents, check_number=None):
        if method in configured:
            code, name = method, configured[method]["name"]
        else:
            code, name = payment_types.identity(method)
        types.setdefault(code, name)
        if code == "store_credit":
            bucket = "store_credit_used"
        totals[code][bucket] += cents
        if bucket in {"received", "refunded", "store_credit_used"}:
            if bucket != "store_credit_used":
                totals[code]["net_received"] += cents
        if not chosen or chosen == code:
            transactions.append({"business_date": day, "reference": reference, "type_label": types[code],
                                 "activity": activity, "amount": cents / 100, "check_number": check_number})

    for row in location_api.collection_activity(db, location):
        day = row["business_date"]
        if financials.within(day, start, end):
            cents = row["cents"] + row["fee_cents"] + row["fee_tax_cents"]
            add(day, row["increment_id"], row["method"], row["activity"], "refunded" if cents < 0 else "received", cents, row.get("check_number"))
    for event in archive_activity(db, ledger, start, end, location, method_names):
        add(*event)
    for event in proposal_activity(db, start, end, location):
        add(*event)

    order = [*payment_types.STANDARD, *sorted(types.keys() - payment_types.STANDARD.keys(), key=lambda k: types[k].casefold())]
    if chosen and chosen not in types:
        raise ValueError("Choose a payment type from the report list.")
    summary = [{"code": code, "name": types[code], **{key: totals[code][key] / 100 for key in TOTALS}}
               for code in order if (code == chosen or (not chosen and
                           (code in payment_types.STANDARD or code in configured or code in totals)))]
    transactions.sort(key=lambda row: (row["business_date"], str(row["reference"])), reverse=True)
    return {**financials.page_rows(transactions, params), "from": start, "to": end, "summary": summary,
            "payment_types": [{"code": code, "name": types[code]} for code in order]}
