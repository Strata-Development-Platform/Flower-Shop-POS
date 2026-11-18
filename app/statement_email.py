"""Email confirmed house-account statements through the shop's saved relay."""

from collections import Counter
from contextlib import closing
from datetime import datetime
from email.headerregistry import Address
from email.message import EmailMessage
import hashlib
import hmac
import json
import re
import smtplib

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import financials, receivables, smtp_relay
    from .receipt_printing import money
else:
    import financials, receivables, smtp_relay
    from receipt_printing import money


def configuration(pos, settings):
    password = smtp_relay.read_password(pos.SMTP_PASSWORD_FILE, settings) if settings.get("smtp_username") else ""
    return smtp_relay.delivery_settings(settings, password), password


def available(pos, settings):
    try:
        configuration(pos, settings)
        return True
    except (ValueError, OSError):
        return False


def statement_message(settings, relay, day, recipient, rows):
    shop = " ".join((settings.get("shop_name") or "Flower Shop POS").split())
    message = EmailMessage()
    message["From"] = Address(display_name=relay["smtp_from_name"] or shop, addr_spec=relay["smtp_from_address"])
    message["To"] = recipient["email"]
    message["Subject"] = f"{shop} house-account statement"
    if relay["smtp_reply_to"]:
        message["Reply-To"] = relay["smtp_reply_to"]
    lines = [f"Hello {recipient['name']},", "", f"Here is your house-account balance as of {day}.", ""]
    for row in rows:
        reference = f"Invoice {row['increment_id']}" if row["entity_id"] is not None else "Late fee"
        if row["business_date"]:
            reference += f" ({row['business_date']})"
        if row.get("house_account_due_date"):
            reference += f", due {row['house_account_due_date']}"
        lines.append(f"{reference}: {money(row['open_balance'] / 100)}")
    lines.extend(["", f"Total amount due: {money(recipient['open_balance'] / 100)}", "",
                  "Please contact us if you have questions about your statement.", shop])
    for field in ("shop_phone", "shop_email"):
        if settings.get(field):
            lines.append(settings[field])
    message.set_content("\n".join(lines))
    return message


def email_counts(accounts):
    counts = Counter()
    for members in accounts.members.values():
        addresses = {financials.buyer_email(member.get("email")) for member in members}
        counts.update(addresses - {None})
    return counts


def recipient(accounts, key, shared):
    email = str(accounts.profiles.get(key, {}).get("email") or "").strip()
    normalized = financials.buyer_email(email)
    if normalized:
        try:
            smtp_relay.validate_address(email, "customer email")
        except ValueError:
            pass
        else:
            if shared[normalized] > 1:
                return email, "Email is shared by multiple customer accounts"
            return email, None
    return None, "Missing or invalid customer email"


def prepare(pos, db, body, settings, relay):
    selected = body.get("account_keys")
    if body.get("all_open") is True and "account_keys" not in body:
        selected = None
    elif ("all_open" not in body and isinstance(selected, list) and selected
          and all(isinstance(key, str) and re.fullmatch(r"(?:customer:[0-9]+|guest:[a-f0-9]{24})", key)
                  for key in selected)):
        selected = set(selected)
    else:
        raise ValueError("Select customer accounts or explicitly choose all open accounts.")
    report = receivables.Receivables(db, financials.OrderLedger(db))
    accounts, _ = report.open_accounts()
    shared = email_counts(report.accounts)
    day = datetime.now(financials.SHOP_TIME).date().isoformat()
    preview, messages = [], []
    for account in accounts:
        key = account["account_key"]
        if selected is not None and key not in selected:
            continue
        email, reason = recipient(report.accounts, key, shared)
        contact = {"account_key": key, "name": account["name"], "email": email,
                     "open_balance": account["open_balance"], "reason": reason}
        preview.append(contact)
        if not reason:
            messages.append((contact, statement_message(settings, relay, day, contact, report.statement(key))))
    signature = hmac.new(pos.SECRET, digestmod=hashlib.sha256)
    signature.update(json.dumps([selected is None, sorted(selected or ()), preview], sort_keys=True).encode())
    for _, message in messages:
        signature.update(message.as_bytes())
        signature.update(b"\0")
    return preview, messages, signature.hexdigest()


def deliver(relay, password, messages):
    sent, failed, uncertain = [], [], []
    issue = None
    try:
        with smtp_relay.connected(relay, password) as connection:
            for recipient, message in messages:
                try:
                    connection.send_message(message)
                except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused,
                        smtplib.SMTPDataError, smtplib.SMTPNotSupportedError):
                    failed.append(recipient["account_key"])
                except (OSError, smtplib.SMTPException):
                    uncertain.append(recipient["account_key"])
                    issue = "The SMTP relay disconnected before confirming a statement."
                    break
                else:
                    sent.append(recipient["account_key"])
    except (ValueError, smtp_relay.RelayError) as exc:
        issue = str(exc)
    attempted = set(sent + failed + uncertain)
    remaining = [row["account_key"] for row, _ in messages if row["account_key"] not in attempted]
    return {"sent": sent, "failed": failed, "uncertain": uncertain, "not_attempted": remaining,
            **({"issue": issue} if issue and (uncertain or remaining) else {})}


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
                return json.loads(previous["result"])
        settings = pos.read_settings(db)
        try:
            relay, password = configuration(pos, settings)
            preview, messages, digest = prepare(pos, db, body, settings, relay)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except OSError:
            return JSONResponse({"error": "The POS could not read its SMTP configuration."}, 500)
        if not send:
            return {"rows": [financials.public_money(row) for row in preview], "digest": digest}
        if body.get("digest") != digest:
            return JSONResponse({"error": "The statement balances or recipients changed. Preview the batch again."}, 409)
        if not messages:
            return JSONResponse({"error": "No selected accounts have an eligible statement email address."}, 400)
        db.execute("INSERT INTO statement_email_requests(request_key,staff_id,payload) VALUES (?,?,?)",
                   (request_key, user_id, payload))
    result = deliver(relay, password, messages)
    result["skipped"] = [row["account_key"] for row in preview if row["reason"]]
    with closing(pos.get_rw()) as db, db:
        db.execute("UPDATE statement_email_requests SET result=? WHERE request_key=?", (json.dumps(result), request_key))
        pos.audit(db, "statement_email_requests", request_key, "outcome", None, json.dumps(result))
    return result


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS statement_email_requests (
        request_key TEXT PRIMARY KEY, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
        payload TEXT NOT NULL, result TEXT)""")


def install(pos):
    @pos.app.post("/api/receivables/email/preview")
    async def preview_statement_email(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "Choose which statements to email."}, 400)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id, body, send=False)

    @pos.app.post("/api/receivables/email/send")
    async def send_statement_email(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "Confirm which statements to email."}, 400)
        return await run_in_threadpool(process, pos, pos.staff.CURRENT.get().id, body, send=True)
