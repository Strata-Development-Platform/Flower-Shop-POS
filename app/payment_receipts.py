"""Queue a customer receipt once per posted payment, in the payment transaction."""

from datetime import datetime
from hashlib import sha256
from html import escape
import logging
import re
from zoneinfo import ZoneInfo

if __package__:
    from . import card_display, local_time, payment_types, print_documents, shop_branding, statement_email
else:
    import card_display, local_time, payment_types, print_documents, shop_branding, statement_email


LOG = logging.getLogger(__name__)


def is_test_order(db, eid):
    return db.execute("""SELECT 1 FROM cardpointe_test_account_orders WHERE entity_id=?
        UNION ALL SELECT 1 FROM payments p JOIN gateway_payment_attempts g ON g.ledger_key='payments:' || p.id
          WHERE p.entity_id=? AND g.environment='uat' LIMIT 1""", (eid, eid)).fetchone() is not None


def previous(db, eid):
    """Keep the last receipt in the signed preview so simultaneous sends require a fresh review."""
    row = db.execute("""SELECT id,state FROM smtp_email_queue
        WHERE (account_key=? OR account_key GLOB ?) AND state!='failed'
        ORDER BY id DESC LIMIT 1""", (f"order-receipt:{eid}", f"payment-receipt:order:{eid}:*")).fetchone()
    return dict(row) if row else None


def document(settings, reference, timestamp, method, cents, allocations, credit, fee, fee_tax, tenders=()):
    def money(value):
        return f"${value // 100:,}.{value % 100:02d}"

    def line(label, value):
        return f'<tr><td>{escape(label)}</td><td class="amount">{money(value)}</td></tr>'

    rows = [line(f"Invoice #{item['increment_id']}", item["cents"]) for item in allocations]
    rows.extend(line(item['label'], item['cents']) for item in tenders)
    if credit:
        if not allocations:
            rows.append(line("Applied to balance", cents - credit))
        rows.append(line("Issued as store credit", credit))
    if fee:
        rows.append(line("Credit card fee", fee))
    if fee_tax:
        rows.append(line("Tax on card fee", fee_tax))
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Payment receipt</title>
<style>body{{font:15px/1.5 Arial,sans-serif;color:#21392e}}main{{max-width:560px;margin:auto;padding:20px}}
.shop-logo{{max-width:160px;max-height:90px}}.shop-name{{font-size:20px;font-weight:bold}}
header{{border-bottom:1px solid #c4d2ca;padding-bottom:16px}}h1{{font-size:24px}}
@media print{{button{{display:none}}}}table{{width:100%;border-collapse:collapse}}td{{padding:6px 0}}.amount{{text-align:right}}
tr:last-child{{font-weight:bold;font-size:18px;border-top:1px solid #c4d2ca}}</style></head>
<body><main><header>{shop_branding.imprint(settings)}</header>
<h1>Payment receipt</h1><p><strong>{escape(reference)}</strong><br>{escape(timestamp)}<br>{escape(method)}</p>
<table>{''.join(rows)}{line("Amount received", cents)}</table>
<p>Thank you for your payment.</p></main></body></html>"""


def individual(settings, order, payment_id):
    """Render only the selected receipt, without the buyer or other contributors."""
    if order.get('payment_method') != 'split' or type(payment_id) is not int:
        raise ValueError("Choose a split payment.")
    payment = next((p for p in order["payments"] if p["id"] == payment_id), None)
    if not payment or not payment.get("amount") or payment["amount"] <= 0:
        raise ValueError("Payment unavailable.")
    label = payment["method_label"]
    if payment.get("check_number"):
        label += " #" + payment["check_number"]
    return document(settings, f"Order #{order['increment_id']} · Payment #{payment_id}",
                    payment.get("paid_at") or order.get("created_at") or "", label,
                    round(payment["amount"] * 100), (), 0, 0, 0)


def grouped_tenders(db, prefix, proposal, customer_id, location, actor):
    """Resolve amounts from posted records, never from the browser's running total."""
    if proposal is not None:
        rows = db.execute("""SELECT method,check_number,round(amount*100) cents
            FROM proposal_payments WHERE proposal_id=? AND request_id GLOB ? AND source='clone'
            ORDER BY id""",(proposal['entity_id'],prefix))
    else:
        rows = db.execute("""SELECT method,json_extract(response,'$.check_number') check_number,
            json_extract(response,'$.total_cents') cents FROM account_collection_requests
            WHERE request_key GLOB ? AND customer_id=? AND location_id=? AND staff_id=? ORDER BY rowid""",
            (prefix,customer_id,location,actor))
    return [dict(label=payment_types.label(db,r['method']) + (" #"+r['check_number'] if r['check_number'] else ""),
                 cents=int(r['cents'])) for r in rows]


def queue(pos, db, *, event, location, method, cents, reference, customer_id=None, email=None,
          proposal=None, paid_on=None, accounts=None, allocations=(), credit=0, fee=0, fee_tax=0, tenders=(), group_key=None):
    """Skip ineligible payments. A receipt error must never interrupt a sale."""
    if pos.DEMO_MODE or cents <= 0 or method == payment_types.HOUSE:
        return
    if not db.execute("SELECT 1 FROM settings WHERE key='auto_email_receipts' AND value='1'").fetchone():
        return
    db.execute("SAVEPOINT payment_receipt")
    try:
        group = re.fullmatch(r"(sg_[a-f0-9]{32}_)(add|end)_[a-f0-9]{32}",group_key or "")
        if group and not credit:
            if group[2] == "add":
                return
            tenders = grouped_tenders(db, group[1]+"*", proposal, customer_id, location, pos.staff.CURRENT.get().id)
            if not tenders:
                return
            cents = sum(row['cents'] for row in tenders)
            method,fee,fee_tax = "split",0,0
            if accounts is not None:
                reference = "Account payment"
        key = "payment-receipt:" + event
        if db.execute("SELECT 1 FROM statement_email_requests WHERE request_key=?", (key,)).fetchone():
            return
        if pos.cardpointe_test_accounts.is_test_account(db, customer_id):
            return
        settings = pos.read_settings(db, branding=True, location=location)
        now = pos.now_iso()
        if paid_on and paid_on != datetime.fromisoformat(now).astimezone(ZoneInfo(settings["time_zone"])).date().isoformat():
            return  # Historical entries aren't new customer payments.
        if accounts is not None:
            account = accounts.order_accounts.get(allocations[0]["entity_id"])
            email, _ = statement_email.recipient(accounts, account)
        elif proposal is not None:
            email = (pos.proposal_contract(db, proposal).get("customer") or {}).get("email")
        elif customer_id is not None:
            buyer = db.execute("SELECT email FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
            email = buyer["email"] if buyer else None
        try:
            email = statement_email.validate_recipient_email(email)
        except ValueError:
            return
        relay, _ = statement_email.configuration(pos, settings)
        contact = {"account_key": key, "email": email}
        message, _ = statement_email.customer_message(settings, relay, contact, "payment receipt")
        if group and tenders:
            allocations = ()
        method_label = payment_types.label(db, method)
        card = card_display.event_label(db, event)
        if card and not tenders:
            method_label += " · " + card
        source = document(settings, reference, local_time.timestamp_label(now, settings["time_zone"]),
                          method_label, cents, allocations, credit, fee, fee_tax, tenders)
        print_documents.set_email_document(message, print_documents.printable_html(db, source),
                                           f"payment-receipt-{event.replace(':', '-')}.pdf")
        statement_email.enqueue_request(pos, db, key, pos.staff.CURRENT.get().id, sha256(key.encode()).hexdigest(),
                                        relay, [(contact, message)])
    except Exception as exc:
        db.execute("ROLLBACK TO payment_receipt")
        LOG.warning("Could not queue payment receipt %s (%s)", event, type(exc).__name__)
    finally:
        db.execute("RELEASE payment_receipt")
