"""POS sales, cash movements and current receivables aging with explicit report bases."""
from collections import Counter, defaultdict
from datetime import date, datetime

if __package__:
    from . import financials, location_api, payment_types, payment_type_report, receivables
else:
    import financials, location_api, payment_types, payment_type_report, receivables

REPORTS = {"pos-summary", "refunds-voids", "ar-aging", "recorded-activity"}


def recorded_activity(db, ledger, params, location):
    start, end = financials.date_bounds(params)
    raw = {row["entity_id"]: row for row in ledger.raw_orders}
    rows = []
    for row in location_api.collection_activity(db, location):
        if not financials.within(row["business_date"], start, end):
            continue
        order = raw.get(row["entity_id"], {})
        entry = ledger.entries.get(row["entity_id"])
        if entry and entry["currency"] != "USD":
            continue
        if row["activity"] == "Checkout payment" and (order.get("is_draft") or order.get("payment_method") == "fsn-provider"
                or payment_types.tender_code(row["method"]) == payment_types.HOUSE
                or order.get("order_type") == "Subscription / Standing Order" and row["method"] == "recorded"):
            continue
        rows.append({**row, "amount_cents": row["cents"] + row["fee_cents"] + row["fee_tax_cents"]})
    for day, reference, method, activity, bucket, amount, check in payment_type_report.proposal_activity(db, start, end, location, recorded_only=True):
        if payment_types.identity(method)[0] == payment_types.HOUSE:
            continue
        rows.append({"business_date": day, "increment_id": reference, "entity_id": None,
                     "method": method, "activity": activity, "amount_cents": amount, "check_number": check,
                     "fee_cents": 0, "fee_tax_cents": 0})
    totals = Counter()
    by_method = defaultdict(Counter)
    for row in rows:
        amount = row["amount_cents"]
        method = payment_types.tender_code(row["method"])
        label = payment_types.label(db, row["method"])
        bucket = "store_credit_used" if method == "store_credit" else "payments" if amount >= 0 else "refunds"
        value = -amount if bucket == "refunds" else amount
        totals[bucket] += value
        by_method[label][bucket] += value
        row.update(method_label=label, amount=amount / 100)
    totals["net_payments"] = totals["payments"] - totals["refunds"]
    rows.sort(key=lambda r: (r["business_date"] or "", r.get("collected_at") or "", str(r["increment_id"])), reverse=True)
    return {**financials.page_rows(rows, params), "from": start, "to": end,
            "basis": "Payments use the date money was collected or returned in shop time, including collections on older invoices, proposal payments and funds retained as store credit. Store-credit redemption is shown separately from new money received. Invoice-date sales and tax remain separate.",
            "totals": {key: totals[key] / 100 for key in ("payments", "refunds", "net_payments", "store_credit_used")},
            "by_method": [{"method_label": label, **{key: values[key] / 100 for key in ("payments", "refunds", "store_credit_used")},
                           "net_payments": (values["payments"] - values["refunds"]) / 100} for label, values in sorted(by_method.items())]}


def report(db, ledger, name, params, location):
    if name == "recorded-activity":
        return recorded_activity(db, ledger, params, location)
    start, end = financials.date_bounds(params)
    selected = [entry for entry in ledger.selection(start, end)
                if location is None or entry["selling_location_id"] == location]
    raw_orders = {row["entity_id"]: row for row in ledger.raw_orders}
    movements = []
    for row in location_api.collection_activity(db, location):
        entry = ledger.entries.get(row["entity_id"], {})
        order = raw_orders.get(row["entity_id"], {})
        if not financials.within(row["business_date"], start, end) or entry.get("currency") != "USD":
            continue
        if row["activity"] == "Checkout payment" and (
                order.get("is_draft") or order.get("payment_method") == "fsn-provider"
                or payment_types.tender_code(row["method"]) == payment_types.HOUSE
                or order.get("order_type") == "Subscription / Standing Order" and row["method"] == "recorded"):
            continue
        movements.append(row)
    received = sum(row["cents"] + row["fee_cents"] + row["fee_tax_cents"] for row in movements if row["cents"] > 0 and row['method']!='store_credit')
    returned = -sum(row["cents"] + row["fee_cents"] + row["fee_tax_cents"] for row in movements if row["cents"] < 0 and row['method']!='store_credit')
    result = {"standard_pos": True, "from": start, "to": end}

    def metric(label, cents, *, count=False):
        return {"label": label, "value": cents if count else cents / 100, "kind": "num" if count else "money"}

    if name == "ar-aging":
        try:
            today = date.fromisoformat(params.get("as_of") or end) if params.get("as_of") or end else datetime.now(financials.SHOP_TIME).date()
        except ValueError:
            raise ValueError("Choose a valid aging date.") from None
        balances = receivables.Receivables(db, ledger)
        grouped = {}
        review = 0
        buckets = ("current", "days_1_30", "days_31_60", "days_61_90", "days_over_90", "undated")
        for entry in ledger.entries.values():
            if location is not None and entry["selling_location_id"] != location:
                continue
            invoice = balances.invoice(entry["entity_id"])
            if not invoice:
                continue
            if invoice["open_balance"] is None:
                review += 1
                continue
            if not invoice["open_balance"]:
                continue
            key = invoice["account_key"]
            row = grouped.setdefault(key, {"account_key": key, "name": invoice["name"], **dict.fromkeys(buckets, 0), "balance": 0})
            due = invoice.get("house_account_due_date")
            if not due and entry["business_date"]:
                due = financials.net_30_due_date(entry["business_date"])
            try:
                age = (today - date.fromisoformat(due)).days
                bucket = "current" if age <= 0 else "days_1_30" if age <= 30 else "days_31_60" if age <= 60 else "days_61_90" if age <= 90 else "days_over_90"
            except (TypeError, ValueError):
                bucket = "undated"
            row[bucket] += invoice["open_balance"]
            row["balance"] += invoice["open_balance"]
        # Imported late fees have no invoice/location evidence; include only at company scope.
        if location is None:
            for key, fees_for_account in balances.late_fees.items():
                profile = balances.accounts.profiles.get(key, {})
                row = grouped.setdefault(key, {"account_key": key, "name": profile.get("name") or "Customer", **dict.fromkeys(buckets, 0), "balance": 0})
                amount = sum(fee["open_balance"] for fee in fees_for_account)
                row["undated"] += amount
                row["balance"] += amount
        totals = {bucket: sum(row[bucket] for row in grouped.values()) for bucket in buckets}
        rows = [{**row, **{key: row[key] / 100 for key in (*buckets, "balance")}} for row in grouped.values()]
        rows.sort(key=lambda row: (-row["balance"], row["name"].casefold()))
        return {**result, **financials.page_rows(rows, params), "title": "Accounts receivable aging",
                "basis": f"Current verified open balances aged by due date as of {today.isoformat()}. This is not a historical balance reconstruction. Undated balances include imported late fees at company scope; unverified invoices are excluded.",
                "metrics": [metric("Current verified balance", sum(totals.values())), metric("Invoices awaiting confirmation", review, count=True)],
                "columns": [["name", "Customer", "account"], ["current", "Not yet due", "money"],
                    ["days_1_30", "1-30 days", "money"], ["days_31_60", "31-60 days", "money"],
                    ["days_61_90", "61-90 days", "money"], ["days_over_90", "Over 90 days", "money"],
                    ["undated", "Undated", "money"], ["balance", "Balance", "money"]]}

    if name == "refunds-voids":
        rows = []
        for movement in movements:
            if movement["cents"] < 0 and movement['method']!='store_credit':
                rows.append({"entity_id": movement["entity_id"], "increment_id": movement["increment_id"],
                    "business_date": movement["business_date"], "activity": "Money returned", "method": payment_types.label(db, movement["method"]),
                    "amount": -(movement["cents"] + movement["fee_cents"] + movement["fee_tax_cents"]) / 100,
                    "evidence": movement["activity"]})
        for entry in selected:
            if entry.get('order_reversal'):
                rows.append({**entry,'activity':entry['record_type'],'amount':abs(entry['invoice_total'])/100,'method':'House Account' if entry['house'] else '',
                    'evidence':'Charge reversal; actual refunds are listed separately.'})
            elif entry["kind"] in {"Cancelled", "Voided"}:
                rows.append({**entry, "activity": "Canceled / rejected" if entry["kind"] == "Cancelled" else "Voided ticket",
                             "amount": None, "evidence": "No refund inferred. Any posted money returned is listed separately."})
            elif entry.get("reported_refund") and entry["source"] != "clone":
                rows.append({**entry, "activity": "Imported refund / reversal - review", "amount": entry["reported_refund"] / 100,
                             "evidence": "Original imported amount retained; excluded from posted cash-refund totals."})
            elif entry["kind"] == "Credit":
                rows.append({**entry, "activity": "Credit invoice", "amount": abs(entry["invoice_total"]) / 100,
                             "evidence": "Billing credit; does not by itself prove money was returned."})
        rows.sort(key=lambda row: (row["business_date"] or "", str(row["increment_id"])), reverse=True)
        return {**result, **financials.page_rows(rows, params), "title": "Refunds, credits and cancellations",
                "basis": "Cash refunds come only from posted POS refund records and use the date money was returned. Cancellations, rejections, credit invoices and imported reversals are listed separately and never assumed to be cash refunds.",
                "metrics": [metric("Money returned (posted POS)", returned),
                            metric("Canceled / rejected tickets", sum(row["kind"] == "Cancelled" for row in selected), count=True)],
                "columns": [["business_date", "Date", "date"], ["increment_id", "Ticket", "order"],
                    ["activity", "Activity"], ["method", "Payment type"], ["amount", "Amount", "money"], ["evidence", "Basis / note"]]}

    totals = Counter()
    raw = {row["entity_id"]: row for row in ledger.raw_orders}
    for entry in selected:
        if not entry["included"] or entry["kind"] not in {"Invoice", "Credit"}:
            continue
        order = raw[entry["entity_id"]]
        if entry["tax"] is None:
            totals["review"] += 1
            continue
        tax = entry["tax"]
        tips = financials.cents(order.get("tips")) or 0
        if entry.get('order_reversal'):
            tips = -tips
            if entry['house']:
                totals['house_charged'] += entry['invoice_total']
        before_tax = entry["invoice_total"] - tax - tips
        if entry["kind"] == "Invoice":
            discount = abs(financials.cents(order.get("pos_discount")) or 0)
            totals["sales"] += before_tax + discount
            totals["discounts"] += discount
            totals["orders"] += 1
            if entry["house"]:
                totals["house_charged"] += entry["invoice_total"]
        else:
            totals["credits"] += abs(before_tax)
        totals["tax"] += tax
        totals["tips"] += tips
        totals["invoiced"] += entry["invoice_total"]
    net = totals["sales"] - totals["discounts"] - totals["credits"]
    tender = defaultdict(Counter)
    for row in movements:
        key = payment_types.label(db, row["method"])
        amount = row["cents"] + row["fee_cents"] + row["fee_tax_cents"]
        tender[key]["received" if amount > 0 else "refunded"] += abs(amount)
    rows = [{"method": key, "received": values["received"] / 100, "refunded": values["refunded"] / 100,
             "net": (values["received"] - values["refunded"]) / 100} for key, values in sorted(tender.items())]
    return {**result, **financials.page_rows(rows, params), "title": "POS sales summary",
            "basis": "Sales use invoice date; sales include delivery and fees, exclude tax and tips, and show credit invoices separately. POS receipts and cash refunds use the date collected/returned, including payments on older tickets. Imported payment headers and provider-paid wire orders are excluded from POS cash totals. Sales with unknown tax are excluded and counted for review.",
            "metrics": [metric("Sales before order discounts", totals["sales"]), metric("Order discounts", totals["discounts"]),
                        metric("Credit invoices (before tax)", totals["credits"]), metric("Net sales (before tax)", net),
                        metric("Sales tax", totals["tax"]), metric("Tax on collection fees (net)", sum(row["fee_tax_cents"] for row in movements)), metric("Tips", totals["tips"]), metric("Total invoiced", totals["invoiced"]),
                        metric("House Account charges", totals["house_charged"]), metric("POS money received", received),
                        metric("POS money returned", returned), metric("Net POS collections", received - returned),
                        metric("Sales invoices", totals["orders"], count=True), metric("Sales awaiting tax confirmation", totals["review"], count=True)],
            "columns": [["method", "Payment type"], ["received", "Received", "money"], ["refunded", "Money returned", "money"], ["net", "Net collected", "money"]]}
