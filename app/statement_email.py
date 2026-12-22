"""Queue and deliver customer documents through the shop's saved relay."""

import asyncio
from contextlib import closing, nullcontext
from datetime import datetime
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email import policy
import hashlib
import hmac
import json
import logging
from math import ceil
import re
import secrets
import smtplib
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

LOG = logging.getLogger(__name__)
QUEUE_LEASE = 300
TEMPORARY_RETRY_DELAYS = (60, 120, 240)

if __package__:
    from .request_payloads import STANDARD_JSON_LIMIT, json_object
    from . import delivery_reports, late_fees, account_documents, customer_email, financials, receivables, smtp_relay, print_documents
else:
    from request_payloads import STANDARD_JSON_LIMIT, json_object
    import delivery_reports, late_fees, account_documents, customer_email, financials, receivables, smtp_relay, print_documents


def configuration(pos, settings):
    password = smtp_relay.read_password(pos.SMTP_PASSWORD_FILE, settings) if settings.get("smtp_username") else ""
    return smtp_relay.delivery_settings(settings, password), password


def available(pos, settings):
    try:
        configuration(pos, settings)
        return True
    except (ValueError, OSError):
        return False


def customer_message(settings, relay, recipient, subject):
    shop = " ".join((settings.get("shop_name") or "Flower Shop POS").split())
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = Address(display_name=relay["smtp_from_name"] or shop, addr_spec=relay["smtp_from_address"])
    message["To"] = recipient["email"]
    message["Subject"] = f"{shop} {subject}"
    if relay["smtp_reply_to"]:
        message["Reply-To"] = relay["smtp_reply_to"]
    return message, shop


def recipient(accounts, key):
    profile = accounts.profiles.get(key, {})
    if profile.get("ambiguous_email"):
        return None, "Link these guest orders to the correct customer account before emailing."
    email = str(profile.get("email") or "").strip()
    normalized = financials.buyer_email(email)
    if normalized:
        try:
            smtp_relay.validate_address(email, "customer email")
        except ValueError:
            pass
        else:
            return email, None
    return None, "Missing or invalid customer email"


def validate_recipient_email(value):
    if not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Enter one valid recipient email address.")
    email = value.strip()
    if len(email) > 254 or not financials.buyer_email(email):
        raise ValueError("Enter one valid recipient email address.")
    smtp_relay.validate_address(email, "recipient email")
    return email


def single_recipient(accounts, key, override):
    profile = accounts.profiles[key]
    account_email = str(customer_email.without_placeholder(profile.get("email")) or "").strip()
    email, reason = recipient(accounts, key)
    editable = not profile.get("ambiguous_email")
    if editable and override is not None and (not reason or override.casefold() != account_email.casefold()):
        email, reason = override, None
    return {"account_email": account_email, "email": email, "reason": reason,
            "recipient_editable": editable}


def prepare_statement(pos, db, body, settings, relay, override):
    include_unpaid = body.get("include_unpaid_invoices", False)
    if type(include_unpaid) is not bool:
        raise ValueError("Choose whether to include unpaid invoices.")
    notice = body.get("notice")
    if notice not in (None, "late_fee"):
        raise ValueError("Choose a supported statement notice.")
    selected = body.get("account_keys")
    if body.get("all_open") is True and "account_keys" not in body:
        selected = None
    elif ("all_open" not in body and isinstance(selected, list) and selected
          and all(isinstance(key, str) and re.fullmatch(r"(?:customer:[0-9]+|guest:[a-f0-9]{24})", key)
                  for key in selected)):
        selected = set(selected)
    else:
        raise ValueError("Select customer accounts or explicitly choose all open accounts.")
    single = selected is not None and len(body["account_keys"]) == 1
    if override is not None and not single:
        raise ValueError("A recipient can be changed for one customer email at a time.")
    report = receivables.Receivables(db, financials.OrderLedger(db))
    accounts, _ = report.open_accounts()
    day = datetime.now(financials.SHOP_TIME).date().isoformat()
    preview, messages = [], []
    for account in accounts:
        key = account["account_key"]
        if selected is not None and key not in selected:
            continue
        if notice == "late_fee" and (account["late_fees"] <= 0 or account["open_balance"] <= 0):
            continue
        if single:
            addressing = single_recipient(report.accounts, key, override)
        else:
            email, reason = recipient(report.accounts, key)
            addressing = {"email": email, "reason": reason}
        contact = {"account_key": key, "name": account["name"], **addressing,
                   "open_balance": account["open_balance"]}
        if notice:
            contact["late_fees"] = account["late_fees"]
        unpaid = [row for row in report.open_invoices(key) if row["open_balance"] > 0] if include_unpaid else []
        if include_unpaid:
            contact["unpaid_invoice_count"] = len(unpaid)
        preview.append(contact)
        if not contact["reason"]:
            message, _ = customer_message(settings, relay, contact, "late-fee notice and updated account statement" if notice else "house-account statement")
            source = account_documents.statement_html(pos, report, key, day)
            if notice:
                amount = account["late_fees"] / 100
                intro = (f'<section class="late-fee-notice" style="border:1px solid #555;padding:12px;margin:12px 0">'
                         f'<h2>Late-fee notice</h2><p>Your account includes outstanding late fees totaling ${amount:,.2f}. '
                         'The updated statement below includes these charges and your current account balance. '
                         'Please contact the shop with any questions.</p></section>')
                source = source.replace('</header>', '</header>' + intro, 1)
            documents = account_documents.AccountDocuments(report, key, {row["entity_id"] for row in unpaid}) if unpaid else None
            attachments = [(documents.invoice_html(pos, row["entity_id"]), f"unpaid-invoice-{row['entity_id']}.pdf")
                           for row in unpaid]
            print_documents.set_email_document(message, source, "statement-" + key.replace(":", "-") + ".pdf",
                                               additional_documents=attachments)
            messages.append((contact, message))
    return preview, messages, [selected is None, sorted(selected or ()), notice, include_unpaid]


def document_options(report, key, rows):
    documents = account_documents.AccountDocuments(report, key, {row["entity_id"] for row in rows})
    for row in rows:
        if paid := documents.paid_invoice(row["entity_id"]):
            row["paid_invoice"] = paid


def prepare_document(pos, db, body, settings, relay, override):
    kind = body['document']
    key, eid = body.get('account_key'), body.get('invoice_id')
    ids = body.get('invoice_ids') if kind == 'paid_invoices' else [eid] if kind == 'paid_invoice' else []
    if (kind not in ('ledger', 'paid_invoice', 'paid_invoices') or 'account_keys' in body or 'all_open' in body
            or not isinstance(key, str) or not re.fullmatch(r'(?:customer:[0-9]+|guest:[a-f0-9]{24})', key)
            or not isinstance(ids, list) or any(type(value) is not int or value <= 0 for value in ids)
            or len(ids) != len(set(ids)) or len(ids) > 1000
            or kind.startswith('paid_invoice') and not ids
            or kind == 'ledger' and ('invoice_id' in body or 'invoice_ids' in body)
            or kind == 'paid_invoice' and 'invoice_ids' in body
            or kind == 'paid_invoices' and 'invoice_id' in body):
        raise ValueError('Choose a customer account and a document to email.')
    report = receivables.Receivables(db, financials.OrderLedger(db))
    if key not in report.accounts.profiles:
        raise ValueError('Customer account not found.')
    profile = report.accounts.profiles[key]
    summary, _ = report.customer_summary(key)
    addressing = single_recipient(report.accounts, key, override)
    documents = account_documents.AccountDocuments(report, key, set(ids) if ids else None)
    paid = [documents.paid_invoice(value) for value in ids]
    if ids and not all(paid):
        raise ValueError('This invoice is not a confirmed paid invoice for this account.')
    invoice_info = ({'invoice_reference': ', '.join(value['invoice_reference'] for value in paid),
                     'paid_on': max(value['paid_on'] for value in paid) if all(value['paid_on'] for value in paid) else None}
                    if paid else {})
    contact = {'account_key':key, 'name':profile.get('name') or 'Customer', **addressing,
               'open_balance':financials.cents(summary['open_balance']), **invoice_info}
    messages = []
    if not contact['reason']:
        if paid:
            message, _ = customer_message(settings, relay, contact, 'paid invoices' if len(ids) > 1 else 'paid invoice')
            sources = [(documents.invoice_html(pos, value, proof), f'invoice-{value}.pdf') for value, proof in zip(ids, paid)]
            print_documents.set_email_document(message, *sources[0], additional_documents=sources[1:],
                additional_label='paid invoice copies stamped with their payment dates')
        else:
            message, _ = customer_message(settings, relay, contact, 'account ledger')
            day = datetime.now(financials.SHOP_TIME).date().isoformat()
            source = documents.ledger_html(pos, day, summary)
            print_documents.set_email_document(message, source, 'ledger-' + key.replace(':', '-') + '.pdf')
        messages.append((contact, message))
    return [contact], messages, [kind, key, ids if kind == 'paid_invoices' else eid]


def prepare_proposal(pos, db, body, settings, relay, override):
    pid = body.get("proposal_id")
    if type(pid) is not int or body.get("document") != "proposal":
        raise ValueError("Choose a proposal to email.")
    row = db.execute("SELECT * FROM proposals WHERE entity_id=?", (pid,)).fetchone()
    if row is None:
        raise ValueError("Proposal not found.")
    contract = pos.proposal_contract(db, row)
    profile = contract.get("customer") or {}
    original = str(customer_email.without_placeholder(profile.get("email")) or "").strip()
    email = override or original
    try:
        email = validate_recipient_email(email)
        reason = None
    except ValueError:
        email, reason = None, "Enter a valid recipient email address."
    contact = {"account_key": f"proposal:{pid}", "name": profile.get("name") or "Customer",
               "account_email": original, "email": email, "recipient_editable": True, "reason": reason}
    messages = []
    if email:
        sections, items = pos.read_proposal_items(db, pid)
        branding = pos.read_settings(db, branding=True, location=row["location_id"] or 1)
        images = pos.proposal_images.list_images(db, pid, client=True)
        source = pos.proposal_contracts.render(dict(row), contract, sections, items, branding, images=images)
        message, shop = customer_message(branding, relay, contact, "proposal")
        message.set_content(f"{shop} has prepared a proposal for your event. Please see the attached PDF.")
        message._pos_pdf_source = print_documents.proposal_pdf_source(db, pid, source)
        message._pos_pdf_filename = f"proposal-{pid}.pdf"
        message._pos_additional_pdfs = []
        messages.append((contact, message))
    return [contact], messages, ["proposal", pid]


def prepare_delivery_report(pos, db, body, settings, relay, override):
    row = delivery_reports.record(db, body["source"], body["record_id"])
    if row is None or not delivery_reports.can_email(row):
        raise ValueError("A linked order and access to that order are required to email this report.")
    order = pos.order_detail(row["entity_id"])
    if isinstance(order, JSONResponse) or order.get("removed"):
        raise ValueError("The linked order is unavailable.")
    if override:
        raise ValueError("Use the customer email saved on the linked order.")
    try:
        email = validate_recipient_email(order.get("receipt_email"))
    except ValueError:
        raise ValueError("Add a valid email address to the order’s customer record first.") from None
    source, rid = row["source"], row["record_id"]
    contact = {"account_key": f"delivery-{source}:{rid}", "email": email, "name": order.get("customer_name") or "Customer",
               "reason": None}
    branding = pos.read_settings(db, location=row["location_id"])
    message, shop = customer_message(branding, relay, contact, "delivery report")
    message.set_content(f"Your delivery report from {shop} is attached.")
    message._pos_pdf_source = delivery_reports.report_html(pos, db, row, printable=True)
    message._pos_pdf_filename = f"delivery-{source}-{rid}.pdf"
    message._pos_additional_pdfs = []
    return [contact], [(contact, message)], ["delivery_report", source, rid]


def prepare_order_document(pos, db, body, settings, relay, override):
    eid = body.get("order_id")
    kind = body.get("document")
    receipt = kind == "order_receipt"
    if type(eid) is not int or kind not in ("order_invoice", "order_receipt"):
        raise ValueError("Choose an order document to email.")
    order = pos.order_detail(eid)
    if isinstance(order, JSONResponse) or order.get("removed") or order.get("financial", {}).get("kind") in ("Cancelled", "Shop write-off"):
        raise ValueError("This order does not have an available receipt." if receipt else
                         "This order does not have an available invoice.")
    if receipt:
        finance = order["financial"]
        if not finance["included"] or finance["kind"] not in pos.receipt_printing.POSTED_KINDS or order.get("is_draft"):
            raise ValueError("Complete the order before emailing its receipt.")
        if pos.DEMO_MODE or pos.payment_receipts.is_test_order(db, eid):
            raise ValueError("Receipts cannot be emailed for test orders.")
    payment_id = body.get("payment_id") if receipt else None
    original = "" if payment_id is not None else str(customer_email.without_placeholder(order.get("receipt_email")) or "").strip()
    email = override or original
    try:
        email = validate_recipient_email(email)
        reason = None
    except ValueError:
        email, reason = None, "Enter a valid recipient email address."
    contact = {"account_key": f"{kind.replace('_', '-')}:{eid}", "name": order.get("customer_name") or "Customer",
               "account_email": original, "email": email, "recipient_editable": True, "reason": reason}
    if receipt:
        contact["previous_receipt"] = pos.payment_receipts.previous(db, eid)
    messages = []
    if email:
        branding = pos.read_settings(db, branding=True, location=order.get("selling_location_id") or 1)
        if receipt:
            source = (pos.payment_receipts.individual(branding, order, payment_id) if payment_id is not None
                      else pos.receipt_printing.browser_receipt(branding, order=order))
            reference = " ".join(str(order["increment_id"]).split())
            message, _ = customer_message(branding, relay, contact, f"receipt for order #{reference}")
            filename = f"receipt-{eid}.pdf"
        else:
            report = receivables.Receivables(db, financials.OrderLedger(db))
            paid = account_documents.confirmed_paid_invoice(report, eid)
            source = pos.order_prints.render(order, branding, "invoice", confirmed_paid=bool(paid),
                                             paid_on=paid["paid_on"] if paid else None, email_copy=True)
            message, _ = customer_message(settings, relay, contact, "invoice")
            filename = f"invoice-{eid}.pdf"
        source = print_documents.printable_html(db, source)
        print_documents.set_email_document(message, source, filename)
        messages.append((contact, message))
    return [contact], messages, [kind, eid, payment_id]


def prepare(pos, db, body, settings, relay):
    if "include_unpaid_invoices" in body and "document" in body:
        raise ValueError("Unpaid invoice copies can only be included with statements.")
    if "notice" in body and "document" in body:
        raise ValueError("Late-fee notices include an updated account statement.")
    builder = (prepare_delivery_report if body.get("document") == "delivery_report" else
               prepare_proposal if body.get("document") == "proposal" else
               prepare_order_document if body.get("document") in ("order_invoice", "order_receipt") else
               prepare_document if "document" in body else prepare_statement)
    override = validate_recipient_email(body["recipient_email"]) if "recipient_email" in body else None
    preview, messages, scope = builder(pos, db, body, settings, relay, override)
    signature = hmac.new(pos.SECRET, digestmod=hashlib.sha256)
    signature.update(json.dumps([*scope, preview], sort_keys=True).encode())
    for _, message in messages:
        signature.update(message.as_bytes())
        if builder in (prepare_proposal, prepare_delivery_report):
            signature.update(message._pos_pdf_source.encode())
        for source, filename in getattr(message, "_pos_additional_pdfs", ()):
            signature.update(json.dumps([filename, source]).encode())
        signature.update(b"\0")
    return preview, messages, signature.hexdigest()


def relay_key(relay):
    host, username = smtp_relay.password_identity(relay)
    identity = [host, (username or relay["smtp_from_address"]).casefold()]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def budget(pos, relay, key, *, reserve=False):
    """Count attempts under a shared mailbox's rolling POS limits."""
    minute, day = smtp_relay.send_limits(relay)
    with closing(pos.get_rw() if reserve else pos.get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE" if reserve else "BEGIN")
        now = time.time()
        hold = db.execute("SELECT resume_at FROM smtp_send_holds WHERE relay_key=?", (key,)).fetchone()
        if hold and hold[0] > now:
            return 0, hold[0] - now
        attempts = [r[0] for r in db.execute(
            "SELECT attempted_at FROM smtp_send_attempts WHERE relay_key=? AND attempted_at>? ORDER BY attempted_at DESC",
            (key, now - 86400))]
        remaining, wait = minute, 0
        for window, cap in ((60, minute), (86400, day)):
            if cap == 0:
                continue
            recent = [at for at in attempts if at > now - window]
            remaining = min(remaining, cap - len(recent))
            if len(recent) >= cap:
                wait = max(wait, recent[cap - 1] + window - now)
        if reserve and remaining > 0:
            db.execute("DELETE FROM smtp_send_attempts WHERE relay_key=? AND attempted_at<=?", (key, now - 86400))
            db.execute("INSERT INTO smtp_send_attempts VALUES (?,?)", (key, now))
        return max(0, remaining), wait


def record_hold(pos, key, delay):
    with closing(pos.get_rw()) as db, db:
        db.execute("""INSERT INTO smtp_send_holds VALUES (?,?)
            ON CONFLICT(relay_key) DO UPDATE SET resume_at=max(resume_at,excluded.resume_at)""",
                   (key, time.time() + delay))


def pause_notice(wait, *, provider=False):
    cause = "The SMTP relay requested a pause." if provider else "The POS paused to stay within its email sending limits."
    if not wait:
        return cause + " The queue will resume automatically."
    minutes = ceil(wait / 60)
    return f"{cause} The queue will resume in about {minutes} minute{'s' if minutes != 1 else ''}."


def deliver(pos, relay, password, messages, *, start=None, settle=None, retry=None):
    sent, failed, uncertain = [], [], []
    deferred = []
    issue = None
    key = relay_key(relay)
    capacity, wait = budget(pos, relay, key)
    limited = not capacity
    ready = []
    for recipient, message in messages:
        if len(ready) >= capacity:
            limited = True
            break
        try:
            if not getattr(message, "_payment_only", False):
                print_documents.attach_pdf(message)
        except ValueError:
            failed.append(recipient["account_key"])
            if settle:
                settle(recipient["account_key"], "failed")
            issue = "A PDF could not be created. Affected documents were not emailed."
        else:
            ready.append((recipient, message))
    try:
        with smtp_relay.connected(relay, password) if ready else nullcontext() as connection:
            for recipient, message in ready:
                slots, wait = budget(pos, relay, key, reserve=True)
                if not slots:
                    limited = True
                    break
                account = recipient["account_key"]
                if start and not start(account):
                    break
                try:
                    connection.send_message(message)
                except (smtplib.SMTPRecipientsRefused, smtplib.SMTPResponseException,
                        smtplib.SMTPNotSupportedError) as exc:
                    delay = smtp_relay.limit_delay(exc)
                    if delay:
                        record_hold(pos, key, delay)
                        deferred.append(account)
                        if settle:
                            settle(account, "queued")
                        issue = pause_notice(delay, provider=True)
                        limited = True
                        break
                    if smtp_relay.temporary_refusal(exc) and retry:
                        if retry(account):
                            deferred.append(account)
                            issue = "The relay temporarily refused an email. The POS will retry it automatically."
                            continue
                        issue = "The relay kept temporarily refusing an email after several retries."
                    failed.append(account)
                    if settle:
                        settle(account, "failed")
                except (OSError, smtplib.SMTPException):
                    uncertain.append(account)
                    if settle:
                        settle(account, "uncertain")
                    issue = "The SMTP relay disconnected before confirming an email."
                    break
                else:
                    sent.append(account)
                    if settle:
                        settle(account, "sent")
    except (ValueError, smtp_relay.RelayError) as exc:
        delay = smtp_relay.limit_delay(exc.__cause__)
        if delay:
            record_hold(pos, key, delay)
            issue = pause_notice(delay, provider=True)
            limited = True
        else:
            issue = issue or str(exc)
    attempted = set(sent + failed + uncertain + deferred)
    remaining = [row["account_key"] for row, _ in messages if row["account_key"] not in attempted]
    if limited and remaining and not deferred and (issue is None or failed):
        _, wait = budget(pos, relay, key)
        issue = f"{issue} {pause_notice(wait)}" if issue else pause_notice(wait)
    return {"sent": sent, "failed": failed, "uncertain": uncertain, "not_attempted": remaining,
            **({"limited": True, "deferred": deferred} if limited and (remaining or deferred) else {}),
            **({"issue": issue} if issue and (failed or uncertain or remaining or deferred) else {})}


def enqueue(db, request_key, relay, messages):
    db.execute("INSERT INTO smtp_email_batches(request_key,relay_key) VALUES (?,?)", (request_key, relay_key(relay)))
    db.executemany("""INSERT INTO smtp_email_queue(request_key,account_key,message,documents)
        VALUES (?,?,?,?)""", ((request_key, recipient["account_key"], message.as_bytes(), json.dumps([
            message._pos_pdf_source, message._pos_pdf_filename, message._pos_additional_pdfs,
        ])) for recipient, message in messages))


def enqueue_request(pos, db, request_key, user_id, payload, relay, messages, skipped=()):
    """Record a batch inside the caller's transaction. Delivery happens after commit."""
    saved = json.dumps({"skipped": list(skipped), "sent": [], "failed": [], "uncertain": [],
                        "not_attempted": [], "queued": []})
    db.execute("INSERT INTO statement_email_requests(request_key,staff_id,payload,result) VALUES (?,?,?,?)",
               (request_key, user_id, payload, saved))
    enqueue(db, request_key, relay, messages)
    pos.audit(db, "statement_email_requests", request_key, "queued", None, json.dumps({"count": len(messages)}))
    return saved


def batch_result(db, request_key, saved, *, backup=False):
    result = json.loads(saved)
    batch = db.execute("SELECT issue FROM smtp_email_batches WHERE request_key=?", (request_key,)).fetchone()
    if not batch:
        return result
    result = {**result, "sent": [], "failed": [], "uncertain": [], "not_attempted": [], "queued": []}
    for row in db.execute("SELECT account_key,state FROM smtp_email_queue WHERE request_key=? ORDER BY id", (request_key,)):
        state = ("uncertain" if backup else "queued") if row["state"] == "sending" else row["state"]
        result[state].append(row["account_key"])
    if batch["issue"]:
        result["issue"] = batch["issue"]
    return result


def claim_batch(pos, request_key):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        batch = db.execute("""SELECT b.request_key,b.relay_key FROM smtp_email_batches b
            WHERE next_attempt<=? AND lease_until<=? AND (? IS NULL OR b.request_key=?)
              AND EXISTS (SELECT 1 FROM smtp_email_queue q WHERE q.request_key=b.request_key
                AND (q.state='sending' OR (q.state='queued' AND q.retry_at<=?)))
            ORDER BY next_attempt,b.rowid LIMIT 1""", (now, now, request_key, request_key, now)).fetchone()
        if not batch:
            return None
        key, mailbox = batch["request_key"], batch["relay_key"]
        lease = secrets.token_hex(16)
        # A crashed worker might have handed these messages to SMTP already.
        db.execute("""UPDATE smtp_email_queue SET state='uncertain',message=NULL,documents=NULL
            WHERE request_key=? AND state='sending'""", (key,))
        db.execute("UPDATE smtp_email_batches SET lease=?,lease_until=? WHERE request_key=?",
                   (lease, now + QUEUE_LEASE, key))
        return key, mailbox, lease


def set_message_state(pos, key, lease, account, state):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("""UPDATE smtp_email_batches SET lease_until=?
            WHERE request_key=? AND lease=?""", (time.time() + QUEUE_LEASE, key, lease)).rowcount:
            return False
        keep = state in ("queued", "sending")
        return bool(db.execute("""UPDATE smtp_email_queue SET state=?,
            message=CASE WHEN ? THEN message END, documents=CASE WHEN ? THEN documents END
            WHERE request_key=? AND account_key=? AND state IN ('queued','sending')""",
            (state, keep, keep, key, account)).rowcount)


def retry_message(pos, key, lease, account):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        if not db.execute("""UPDATE smtp_email_batches SET lease_until=?
            WHERE request_key=? AND lease=?""", (now + QUEUE_LEASE, key, lease)).rowcount:
            return False
        row = db.execute("""SELECT temporary_failures FROM smtp_email_queue
            WHERE request_key=? AND account_key=? AND state='sending'""", (key, account)).fetchone()
        if not row or row[0] >= len(TEMPORARY_RETRY_DELAYS):
            return False
        db.execute("""UPDATE smtp_email_queue SET state='queued',
            temporary_failures=temporary_failures+1,retry_at=? WHERE request_key=? AND account_key=?""",
            (now + TEMPORARY_RETRY_DELAYS[row[0]], key, account))
        return True


def dispatch(pos, request_key=None):
    claim = claim_batch(pos, request_key)
    if not claim:
        return
    key, mailbox, lease = claim
    issue, delay = None, 0
    try:
        with closing(pos.get_db()) as db:
            rows = list(db.execute("""SELECT account_key,message,documents FROM smtp_email_queue
                WHERE request_key=? AND state='queued' AND retry_at<=? ORDER BY id LIMIT 20""", (key, time.time())))
            if rows:
                relay, password = configuration(pos, pos.read_settings(db))
        if rows:
            if relay_key(relay) != mailbox:
                raise ValueError("The email queue is paused until the originally approved SMTP account is available.")
            messages = []
            for row in rows:
                message = BytesParser(policy=policy.SMTP).parsebytes(row["message"])
                message._pos_pdf_source, message._pos_pdf_filename, message._pos_additional_pdfs = json.loads(row["documents"])
                message._payment_only = (message._pos_pdf_source is None and message._pos_pdf_filename is None
                    and not message._pos_additional_pdfs and message.get("X-POS-Payment-Only")=="1")
                messages.append(({"account_key": row["account_key"]}, message))
            outcome = deliver(pos, relay, password, messages,
                start=lambda account: set_message_state(pos, key, lease, account, "sending"),
                settle=lambda account, state: set_message_state(pos, key, lease, account, state),
                retry=lambda account: retry_message(pos, key, lease, account))
            issue = outcome.get("issue")
            if outcome.get("limited"):
                _, delay = budget(pos, relay, mailbox)
            elif outcome["not_attempted"]:
                delay = 60
    except (ValueError, OSError) as exc:
        issue, delay = (str(exc) if isinstance(exc, ValueError) else "The POS could not read its SMTP configuration."), 60
    with closing(pos.get_rw()) as db, db:
        updated = db.execute("""UPDATE smtp_email_batches SET lease=NULL,lease_until=0,next_attempt=?,issue=?
            WHERE request_key=? AND lease=?""", (time.time() + max(delay, 1), issue, key, lease))
        if updated.rowcount and not db.execute("""SELECT 1 FROM smtp_email_queue
            WHERE request_key=? AND state IN ('queued','sending') LIMIT 1""", (key,)).fetchone():
            saved = db.execute("SELECT result FROM statement_email_requests WHERE request_key=?", (key,)).fetchone()[0]
            result = json.dumps(batch_result(db, key, saved))
            db.execute("UPDATE statement_email_requests SET result=? WHERE request_key=?", (result, key))
            pos.audit(db, "statement_email_requests", key, "outcome", None, result, actor="email-queue")


async def run(pos):
    while True:
        await asyncio.sleep(3)
        try:
            await run_in_threadpool(dispatch, pos)
        except Exception:
            LOG.exception("Unable to advance the POS email queue")


def process(pos, user_id, body, *, send):
    request_key = body.get("request_key")
    if send and (not isinstance(request_key, str) or not re.fullmatch(r"[a-f0-9]{32}", request_key)):
        return JSONResponse({"error": "A unique email request reference is required."}, 400)
    payload = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with closing(pos.get_rw() if send else pos.get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE" if send else "BEGIN")
        if send:
            previous = db.execute("SELECT staff_id,payload,result FROM statement_email_requests WHERE request_key=?",
                                  (request_key,)).fetchone()
            if previous:
                if (previous["staff_id"], previous["payload"]) != (user_id, payload):
                    return JSONResponse({"error": "This email request reference is already in use."}, 409)
                if not previous["result"]:
                    return JSONResponse({"error": "This email batch started and its outcome is pending or unconfirmed."}, 409)
                return batch_result(db, request_key, previous["result"])
        settings = pos.read_settings(db)
        if body.get("document") == "order_receipt" and settings.get("smtp_enabled") != "1":
            return JSONResponse({"error": "An administrator needs to enable SMTP in Shop settings → Network & email before sending receipts."}, 400)
        try:
            relay, password = configuration(pos, settings)
            preview, messages, digest = prepare(pos, db, body, settings, relay)
            plans = None
            if "payment_request" in body:
                plans = pos.payment_requests.plans(pos, db, body, preview, messages)
                digest = hmac.new(pos.SECRET, json.dumps([digest, [plan[0] for plan in plans]],
                    sort_keys=True).encode(), hashlib.sha256).hexdigest()
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except OSError:
            return JSONResponse({"error": "The POS could not read its SMTP configuration."}, 500)
        if not send:
            return {"rows": [financials.public_money(row) for row in preview], "digest": digest}
        if body.get("digest") != digest:
            return JSONResponse({"error": "The document or recipient changed. Preview the email again."}, 409)
        if not messages:
            return JSONResponse({"error": "No selected accounts have an eligible email address."}, 400)
        if plans:
            messages = pos.payment_requests.issue(pos, db, plans, request_key)
        saved = enqueue_request(pos, db, request_key, user_id, payload, relay, messages,
                                [row["account_key"] for row in preview if row["reason"]])
    dispatch(pos, request_key)
    with closing(pos.get_db()) as db, db:
        db.execute("BEGIN")
        return batch_result(db, request_key, saved)


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS statement_email_requests (
        request_key TEXT PRIMARY KEY, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
        payload TEXT NOT NULL, result TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS smtp_send_attempts (
        relay_key TEXT NOT NULL, attempted_at REAL NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS smtp_send_attempts_by_relay ON smtp_send_attempts(relay_key,attempted_at)")
    db.execute("""CREATE TABLE IF NOT EXISTS smtp_send_holds (
        relay_key TEXT PRIMARY KEY, resume_at REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS smtp_email_batches (
        request_key TEXT PRIMARY KEY REFERENCES statement_email_requests(request_key) ON DELETE CASCADE,
        relay_key TEXT NOT NULL, lease TEXT, lease_until REAL NOT NULL DEFAULT 0,
        next_attempt REAL NOT NULL DEFAULT 0, issue TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS smtp_email_queue (
        id INTEGER PRIMARY KEY, request_key TEXT NOT NULL REFERENCES smtp_email_batches(request_key) ON DELETE CASCADE,
        account_key TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued'
            CHECK(state IN ('queued','sending','sent','failed','uncertain')),
        message BLOB, documents TEXT, temporary_failures INTEGER NOT NULL DEFAULT 0,
        retry_at REAL NOT NULL DEFAULT 0, UNIQUE(request_key,account_key))""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(smtp_email_queue)")}
    for name, kind in (("temporary_failures", "INTEGER"), ("retry_at", "REAL")):
        if name not in columns:
            db.execute(f"ALTER TABLE smtp_email_queue ADD COLUMN {name} {kind} NOT NULL DEFAULT 0")
    db.execute("CREATE INDEX IF NOT EXISTS smtp_email_queue_state ON smtp_email_queue(request_key,state,id)")
    db.execute("CREATE INDEX IF NOT EXISTS smtp_email_queue_account ON smtp_email_queue(account_key,id)")


def install(pos):
    @pos.app.get("/api/email/batches/{request_key}")
    async def email_batch_status(request_key: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        user_id = pos.staff.CURRENT.get().id

        def read_status():
            with closing(pos.get_db()) as db, db:
                db.execute("BEGIN")
                row = db.execute("SELECT result FROM statement_email_requests WHERE request_key=? AND staff_id=?",
                                 (request_key, user_id)).fetchone()
                if not row or not row["result"]:
                    return JSONResponse({"error": "Email batch not found."}, 404)
                return batch_result(db, request_key, row["result"])

        return await run_in_threadpool(read_status)

    @pos.app.post("/api/delivery-history/report/{source}/{record_id}/email/{operation}")
    async def delivery_report_email(source: str, record_id: int, operation: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        if source not in ("order", "paper") or operation not in ("preview", "send"):
            return JSONResponse({"error": "Unknown delivery report action."}, 404)
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id,
                                       {**body, "document": "delivery_report", "source": source, "record_id": record_id},
                                       send=operation == "send")

    @pos.app.post("/api/order/{eid}/email-receipt/{operation}")
    async def order_receipt_email(eid: int, operation: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        if operation not in ("preview", "send"):
            return JSONResponse({"error": "Unknown receipt email action."}, 404)
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id,
                                       {**body, "document": "order_receipt", "order_id": eid}, send=operation == "send")

    @pos.app.post("/api/order/{eid}/email-invoice/preview")
    async def preview_order_invoice_email(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id,
                                       {**body, "document": "order_invoice", "order_id": eid}, send=False)

    @pos.app.post("/api/order/{eid}/email-invoice/send")
    async def send_order_invoice_email(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id,
                                       {**body, "document": "order_invoice", "order_id": eid}, send=True)

    @pos.app.post("/api/proposal/{pid}/email/preview")
    async def preview_proposal_email(pid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id,
                                       {**body, "document": "proposal", "proposal_id": pid}, send=False)

    @pos.app.post("/api/proposal/{pid}/email/send")
    async def send_proposal_email(pid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id,
                                       {**body, "document": "proposal", "proposal_id": pid}, send=True)

    @pos.app.post("/api/receivables/email/preview")
    async def preview_statement_email(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        if body.get("document") in ("proposal", "order_invoice", "order_receipt", "delivery_report"):
            return JSONResponse({"error": "Use the relevant document email action."}, 400)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id, body, send=False)

    @pos.app.post("/api/receivables/email/send")
    async def send_statement_email(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        if body.get("document") in ("proposal", "order_invoice", "order_receipt", "delivery_report"):
            return JSONResponse({"error": "Use the relevant document email action."}, 400)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id, body, send=True)
