"""Customer-facing ledger and paid invoice evidence from the recorded account activity."""

from collections import defaultdict
from datetime import datetime, timezone
import json
from zoneinfo import ZoneInfo

if __package__:
    from . import card_display, financials, imported_payments as imports, order_prints, payment_types, staff, print_contacts, print_documents, shop_branding
    from .receipt_printing import money
else:
    import financials
    import imported_payments as imports
    import order_prints
    import card_display
    import payment_types
    import staff
    import print_contacts
    import print_documents
    import shop_branding
    from receipt_printing import money


def dollars(cents):
    return money(cents / 100) if cents is not None else "Unverified"


def statement_html(pos, report, key, day):
    rows = report.statement(key)
    profile = report.accounts.profiles[key]
    settings = pos.read_settings(report.db, branding=True)
    source = order_prints.statement(rows, report.raw_orders, report.ledger.lines, profile,
                                   pos.customer_address(profile), settings, day)
    if __package__:
        from . import store_credit
    else:
        import store_credit
    credit = store_credit.balance(report.db, profile.get("customer_id"))
    if credit:
        source = source.replace('</header>', '</header><p>Store credit available: ' + dollars(credit) + '. This credit has not yet been applied to the amount due.</p>', 1)
    return print_documents.printable_html(report.db, source)


class AccountDocuments:
    def __init__(self, report, key, entity_ids=None):
        self.report = report
        self.key = key
        self.profile = report.accounts.profiles[key]
        if __package__:
            from . import store_credit
        else:
            import store_credit
        self.credit_history = store_credit.history(report.db, self.profile.get("customer_id"))
        self.entries = {entry["entity_id"]: entry for entry in report.accounts.orders.get(key, ())
                        if not entry.get('order_reversal') and entry["included"] and entry["kind"] in {"Invoice", "Account payment", "Credit", "Balance forward"}
                        and (entity_ids is None or entry["entity_id"] in entity_ids)}
        self.invoices = {eid: invoice for eid in self.entries if (invoice := report.invoice(eid))}
        self.activity = defaultdict(list)
        self.imported = defaultdict(list)
        self.zones = {}
        db = report.db
        if not self.entries:
            return
        self.cards = card_display.by_order(db, self.entries)
        selected = json.dumps(list(self.entries))
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('invoice_collections','invoice_adjustments','checkout_refunds')")}
        queries = {
            "invoice_collections": """SELECT entity_id,location_id,collected_at AS stamp,method,cents,'Payment' AS kind,check_number,payment_id
                FROM invoice_collections WHERE entity_id IN (SELECT value FROM json_each(?))""",
            "invoice_adjustments": """SELECT entity_id,location_id,posted_at AS stamp,'' AS method,-cents AS cents,
                CASE kind WHEN 'refund' THEN 'Refund' ELSE 'Write-off' END AS kind,NULL AS check_number
                FROM invoice_adjustments WHERE entity_id IN (SELECT value FROM json_each(?))""",
            "checkout_refunds": """SELECT p.entity_id,r.location_id,r.posted_at AS stamp,p.method,-r.cents AS cents,'Refund' AS kind,p.check_number
                FROM checkout_refunds r JOIN payments p ON p.id=r.payment_id
                WHERE p.entity_id IN (SELECT value FROM json_each(?))""",
        }
        for table, query in queries.items():
            if table not in tables:
                continue
            for row in db.execute(query, (selected,)):
                method = payment_types.label(db, row["method"]) if row["method"] else ""
                if row["check_number"]:
                    method += " · Check # " + row["check_number"]
                if table == "invoice_collections":
                    card = self.cards.get(row["entity_id"], {}).get(row["payment_id"])
                    if card:
                        method += " · " + card
                day = self.local_day(row["stamp"], row["location_id"])
                self.activity[row["entity_id"]].append((day, row["kind"], method, row["cents"]))
        for event in imports.account_events(db, list(self.entries)):
            if not event["review"]:
                self.imported[event["entity_id"]].append(event)
        for eid, reversal in report.ledger.reversals.items():
            if eid in self.entries:
                self.activity[eid].append((reversal['business_date'],reversal['record_type'],'',-reversal['invoice_total']))

    def local_day(self, stamp, location):
        if location not in self.zones:
            self.zones[location] = ZoneInfo(staff.location_time_zone(self.report.db, location))
        try:
            parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(self.zones[location]).date().isoformat()

    def payment_rows(self, entry):
        eid = entry["entity_id"]
        order = self.report.raw_orders[eid]
        imported = self.imported.get(eid, ())
        rows = [(event["business_date"], event.get("activity_label", event["kind"]),
                 event["method"] + (" · Check # " + event["check_number"] if event.get("check_number") else ""), financials.cents(event["amount"]))
                for event in imported]
        paid = entry["paid"]
        if (entry["kind"] == "Invoice" and paid and not financials.house_tender(order)
                and not any(event.get("payment_record_url") for event in imported)):
            checkout = entry["source"] == "clone" and paid == entry["tender_paid"]
            method = order.get("payment_method_print") or order.get("payment_method")
            if checkout:
                for payment in self.report.db.execute("SELECT id,method,amount,paid_at,check_number FROM payments WHERE entity_id=? AND source='clone' ORDER BY id", (eid,)):
                    day = self.local_day(payment["paid_at"] or order["created_at"], entry["selling_location_id"])
                    method = payment_types.label(self.report.db, payment["method"])
                    card = self.cards.get(eid, {}).get(payment["id"])
                    if card:
                        method += " · " + card
                    if payment["check_number"]:
                        method += " · Check # " + payment["check_number"]
                    rows.append((day, "Payment", method, financials.cents(payment["amount"])))
            else:
                rows.append((None, "Payment", method, paid))
        recorded_refunds = (*rows, *self.activity.get(eid, ()))
        if entry["refund"] and not any(kind == "Refund" or amount < 0 and "payment" in kind.casefold()
                                     for _, kind, _, amount in recorded_refunds):
            rows.append((None, "Refund", "", -entry["refund"]))
        return [*rows, *self.activity.get(eid, ())]

    def paid_invoice(self, eid):
        entry = self.entries.get(eid)
        if not entry or entry.get('removed') or entry["kind"] != "Invoice" or entry["invoice_total"] <= 0:
            return None
        invoice = self.invoices.get(eid)
        due = invoice["open_balance"] if invoice else entry["due"]
        if due != 0 or entry["refund"] or (invoice and invoice["written_off"]):
            return None
        rows = self.payment_rows(entry)
        if any(kind in {"Refund", "Write-off", "House Account Credit"} or amount < 0 for _, kind, _, amount in rows):
            return None
        payments = [(day, amount) for day, kind, _, amount in rows if kind in {"Payment", "House Account Payment"}]
        if sum(amount for _, amount in payments) != entry["invoice_total"]:
            return None
        # A paid balance can be proven without a payment timestamp. A "Paid on" date needs
        # enough fully dated payments to settle the invoice and no gaps in the evidence.
        dates = [day for day, amount in payments if amount > 0]
        paid_on = max(dates) if dates and all(dates) else None
        return {"invoice_reference": entry["increment_id"] or str(eid), "paid_on": paid_on}

    def ledger_lines(self):
        all_rows = []
        for eid, entry in self.entries.items():
            reference = entry["increment_id"] or str(eid)
            invoice = self.invoices.get(eid)
            due = invoice["open_balance"] if invoice else entry["due"]
            if entry["kind"] == "Invoice":
                line = f"{financials.record_type(entry)} {reference} | Total {dollars(entry['invoice_total'])} | Current amount due {dollars(due)}"
            else:
                line = f"{entry['kind']} {reference} | {dollars(entry['invoice_total'])}"
            day = entry["business_date"] or ""
            all_rows.append((day, 0, line))
            for day, kind, method, amount in self.payment_rows(entry):
                description = kind + (f" ({method})" if method else "")
                all_rows.append((day or "", 1, f"{description} | Invoice {reference} | {dollars(amount)}"))
        for entry in self.report.late_fees.get(self.key, ()):
            all_rows.append((entry["business_date"] or "", 0, f"Late fee | Current amount due {dollars(entry['open_balance'])}"))
        for credit in self.credit_history:
            label = "Store credit issued" if credit["cents"] > 0 else "Store credit used"
            all_rows.append((financials.date_text(credit["posted_at"], utc=True) or "", 2,
                             f"{label} | {credit['reference']} | {dollars(abs(credit['cents']))}"))
        all_rows.sort(key=lambda row: (not row[0], *row))
        return [f"{day or 'Date unavailable'} | {line}" for day, _, line in all_rows]

    def invoice_html(self, pos, eid, paid=None):
        entry = self.entries[eid]
        invoice = self.invoices.get(eid)
        finance = financials.public_money(invoice or entry)
        finance["due"] = 0 if paid else finance.get("open_balance", finance.get("due"))
        if invoice:
            finance["collections"] = finance["collected"]
        order = {**self.report.raw_orders[eid], "items": self.report.ledger.lines[eid], "financial": finance,
                 "card_labels": list(dict.fromkeys(self.cards.get(eid, {}).values())),
                 "billing_company": self.profile.get("company")}
        settings = pos.read_settings(self.report.db, branding=True, location=entry["selling_location_id"])
        source = order_prints.render(order, settings, "invoice", paid_on=paid["paid_on"] if paid else None, confirmed_paid=bool(paid), email_copy=True)
        return print_documents.printable_html(self.report.db, source)

    def ledger_html(self, pos, day, summary):
        settings = pos.read_settings(self.report.db, branding=True)
        contact = print_contacts.profile_contact(self.profile.get("name") or "Customer", self.profile.get("company"),
                                                pos.customer_address(self.profile), company_first=True)
        rows = []
        for eid, entry in sorted(self.entries.items(), key=lambda pair: (pair[1]["business_date"] or "9999", pair[0])):
            invoice = self.invoices.get(eid)
            due = invoice["open_balance"] if invoice else entry["due"]
            reference = order_prints.escape(entry["increment_id"] or eid)
            description = "; ".join(order_prints.item_description(item) for item in self.report.ledger.lines[eid]
                                    if item.get("name") and not item.get("voided"))
            billing = "House Account" if entry["house"] else "Purchase"
            rows.append(f'<tr class="ledger-invoice"><td>{order_prints.escape(entry["business_date"] or "Date unavailable")}</td>'
                f'<td><strong>{reference}</strong><small>{billing}</small></td>'
                f'<td><strong>{order_prints.escape(financials.record_type(entry))}</strong><small>{order_prints.escape(description)}</small></td>'
                f'<td class="number">{dollars(entry["invoice_total"])}</td><td class="number">-</td>'
                f'<td class="number"><strong>{dollars(due)}</strong></td></tr>')
            for paid_day, kind, method, amount in sorted(self.payment_rows(entry), key=lambda row: row[0] or "9999"):
                if not amount:
                    continue
                charge = dollars(-amount) if amount < 0 else "-"
                credit = dollars(amount) if amount > 0 else "-"
                label = kind + (f" ({method})" if method else "")
                if "confirmation pending" in kind:
                    label += f" - recorded amount {dollars(abs(amount))}"
                    charge = credit = "-"
                rows.append(f'<tr class="ledger-activity"><td>{order_prints.escape(paid_day or "Date unavailable")}</td>'
                    f'<td>{reference}</td><td>{order_prints.escape(label)}</td><td class="number">{charge}</td>'
                    f'<td class="number">{credit}</td><td class="number">-</td></tr>')
        for fee in self.report.late_fees.get(self.key, ()):
            rows.append(f'<tr><td>{order_prints.escape(fee["business_date"])}</td><td>Account</td><td>Outstanding late fee</td>'
                        f'<td class="number">{dollars(fee["open_balance"])}</td><td>-</td><td class="number">{dollars(fee["open_balance"])}</td></tr>')
        for credit_entry in self.credit_history:
            label = "Store credit issued" if credit_entry["cents"] > 0 else "Store credit used"
            rows.append(f'<tr><td>{order_prints.escape(financials.date_text(credit_entry["posted_at"],utc=True))}</td>'
                f'<td>{order_prints.escape(credit_entry["reference"])}</td><td>{label}</td><td>-</td>'
                f'<td>{dollars(abs(credit_entry["cents"]))}</td><td>Store credit</td></tr>')
        credit_balance = sum(row["cents"] for row in self.credit_history)
        credit_note = f'<p>Store credit available: {dollars(credit_balance)}. Not yet applied to the account balance.</p>' if credit_balance else ""
        table_rows = "".join(rows) or '<tr><td colspan="6">No recorded account activity.</td></tr>'
        balance = dollars(financials.cents(summary["open_balance"]))
        review = ("<p>Historical amounts still under review are excluded from the verified balance.</p>"
                  if summary["current_review_count"] or summary["archive_review_count"] else "")
        content = f'''<header class="masthead"><div class="imprint">{shop_branding.imprint(settings)}</div>
          <div class="document-heading"><h1>Account ledger</h1>{order_prints.details((("As of", day),))}</div></header>
          {order_prints.contact_block("Customer", contact)}
          <section class="balance-banner"><h2>Current account balance</h2><p>Current verified house-account balance: {balance}</p>{credit_note}{review}</section>
          <p class="ledger-explanation">Purchase history and payment activity are grouped by invoice. The last column shows each invoice’s current balance, not a running total. Paid purchases are included for your records; only open House Account charges contribute to the account balance above.</p>
          <table class="ledger-table"><thead><tr><th>Date</th><th>Invoice</th><th>Description / activity</th>
          <th class="number">Charges / refunds</th><th class="number">Payments / credits</th><th class="number">Invoice balance</th></tr></thead>
          <tbody>{table_rows}</tbody></table>'''
        return print_documents.printable_html(self.report.db, order_prints.document("Account ledger", "ledger", content))


def confirmed_paid_invoice(report, eid):
    key = report.accounts.order_accounts.get(eid)
    if key:
        return AccountDocuments(report, key, {eid}).paid_invoice(eid)
    entry = report.ledger.entries.get(eid)
    if (not entry or entry.get('removed') or entry['kind'] != 'Invoice' or not entry['included'] or entry['flags']
            or entry['invoice_total'] <= 0 or entry['due'] != 0 or entry['refund']):
        return None
    payments = list(report.db.execute("SELECT amount,paid_at,collection_location_id FROM payments WHERE entity_id=? AND source='clone' AND amount>0", (eid,)))
    if sum(financials.cents(row['amount']) for row in payments) != entry['invoice_total']:
        return None
    dates = []
    for row in payments:
        stamp = row['paid_at'] or report.raw_orders[eid]['created_at']
        try:
            parsed = datetime.fromisoformat(str(stamp).replace('Z', '+00:00'))
            zone = ZoneInfo(staff.location_time_zone(report.db, row['collection_location_id'] or entry['selling_location_id']))
            dates.append((parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(zone).date().isoformat())
        except (ValueError, TypeError):
            dates.append(None)
    return {'invoice_reference': entry['increment_id'] or str(eid), 'paid_on':max(dates) if dates and all(dates) else None}
