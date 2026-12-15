"""Saved outbound wire orders, explicit submission, and provider reconciliation."""
import asyncio
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json
import re
import secrets
import sqlite3
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import payment_types
    from . import financials, fsn, fsn_orders, fsn_workspace, order_refunds, order_intake, phone_notifications, staff, order_removal, customer_accounts, receivables
    from .request_payloads import json_object
else:
    import payment_types
    import financials, fsn, fsn_orders, fsn_workspace, order_refunds, order_intake, phone_notifications, staff, order_removal, customer_accounts, receivables
    from request_payloads import json_object

LIVE_SETTING = "fsn_live_wire_out"
SEND = "RelayOrder.apiSendOrder"
STALE_SEND = 180
CHECK_INTERVAL = 3600
PROVIDERS = {"fsn": "Flower Shop Network"}
OCCASIONS = {"anniversary": 2, "birthday": 3, "hospital": 4, "funeral": 5, "sympathy": 5}
ADDRESS_FIELDS = ("company", "street", "unit", "city", "state", "postal", "country")
SCHEMA = """CREATE TABLE IF NOT EXISTS wire_out_orders (
    id INTEGER PRIMARY KEY, entity_id INTEGER UNIQUE REFERENCES orders(entity_id) ON DELETE SET NULL,
    pos_reference TEXT NOT NULL, provider TEXT NOT NULL, environment TEXT NOT NULL,
    routing TEXT NOT NULL CHECK(routing IN ('auto','florist')), florist_id TEXT, florist_name TEXT,
    address TEXT NOT NULL, phone TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'ready' CHECK(state IN ('ready','sending','uncertain','sent')),
    attempt TEXT, attempt_at INTEGER, submitted_preview TEXT,
    remote_id TEXT, remote_status TEXT, completed_on TEXT, fill_cents INTEGER,
    charge_cents INTEGER, currency TEXT, next_check INTEGER NOT NULL DEFAULT 0,
    last_error TEXT, updated_at TEXT NOT NULL,
    auto_send INTEGER NOT NULL DEFAULT 0, dispatch_after INTEGER NOT NULL DEFAULT 0, house_send_approval TEXT,
    recovery_hold INTEGER NOT NULL DEFAULT 0, cancellation_verification TEXT,
    CHECK((routing='florist') = (florist_id IS NOT NULL)),
    UNIQUE(provider,environment,remote_id)
)"""


def migrate(db):
    db.execute(SCHEMA)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(wire_out_orders)")}
    for name in ("auto_send", "dispatch_after", "recovery_hold"):
        if name not in columns:
            db.execute(f"ALTER TABLE wire_out_orders ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0")
    if 'house_send_approval' not in columns:
        db.execute('ALTER TABLE wire_out_orders ADD COLUMN house_send_approval TEXT')
    if 'cancellation_verification' not in columns:
        db.execute('ALTER TABLE wire_out_orders ADD COLUMN cancellation_verification TEXT')
    db.execute("""CREATE TABLE IF NOT EXISTS wire_out_deliveries (
        id INTEGER PRIMARY KEY, wire_id INTEGER NOT NULL UNIQUE REFERENCES wire_out_orders(id) ON DELETE CASCADE,
        entity_id INTEGER NOT NULL REFERENCES orders(entity_id) ON DELETE CASCADE,
        reference TEXT NOT NULL, environment TEXT NOT NULL, remote_id TEXT NOT NULL, created_at TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS wire_out_delivery_reads (
        event_id INTEGER NOT NULL REFERENCES wire_out_deliveries(id) ON DELETE CASCADE,
        staff_id INTEGER NOT NULL REFERENCES staff_accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(event_id,staff_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS wire_out_dispatch_due ON wire_out_orders(auto_send,state,dispatch_after)")
    db.execute("CREATE INDEX IF NOT EXISTS wire_out_status_due ON wire_out_orders(environment,state,next_check)")


def production_enabled(db):
    row = db.execute("SELECT value FROM settings WHERE key=?", (LIVE_SETTING,)).fetchone()
    return bool(row and row[0] == "1")


def providers(get_db):
    with closing(get_db()) as db:
        if not db.execute("SELECT 1 FROM settings WHERE key=? AND value='1'", (fsn.SETTING,)).fetchone():
            return []
        live_enabled = production_enabled(db)
    try:
        environment = fsn.active_environment(get_db)
    except fsn.ConfigurationError:
        return []
    return [{"id": "fsn", "name": PROVIDERS["fsn"], "environment": environment,
             "send_enabled": environment == "development" or live_enabled}]


def normalize_address(value):
    if not isinstance(value, dict):
        raise ValueError("Enter the recipient address fields for Wire Out.")
    fields = {}
    for key in ADDRESS_FIELDS:
        part = value.get(key, "")
        if not isinstance(part, str) or len(part) > 200 or "\0" in part:
            raise ValueError(f"Enter a valid Wire-Out {ADDRESS_LABELS[key].lower()} (up to 200 characters).")
        fields[key] = part.strip()
    missing = [ADDRESS_LABELS[key] for key in ("street", "city", "state", "postal") if not fields[key]]
    if missing:
        raise ValueError("Complete the Wire-Out recipient address: " + ", ".join(missing) + ".")
    return fields


def address_label(address):
    city_state = ", ".join(filter(None, (address["city"], address["state"])))
    locality = " ".join(filter(None, (city_state, address["postal"])))
    return "\n".join(filter(None, (address["company"], address["street"], address["unit"], locality, address["country"])))


def comparison_address(address):
    return " ".join(re.split(r"[,\s]+", address.strip().casefold())).strip() if isinstance(address, str) else ""


ADDRESS_LABELS = {"company": "Company or venue", "street": "Street address", "unit": "Apartment, suite or room",
                  "city": "City", "state": "State or province", "postal": "ZIP or postal code", "country": "Country"}


class AddressMismatch(ValueError):
    def __init__(self, address, order_address):
        wire_address = address_label(address)
        order_address = order_address if isinstance(order_address, str) else ""
        normalized = " " + comparison_address(order_address) + " "
        fields = [key for key in ADDRESS_FIELDS if address.get(key)
                  and " " + comparison_address(address[key]) + " " not in normalized]
        self.comparison = {"order_address": order_address, "wire_address": wire_address,
                           "fields": [{"key": key, "label": ADDRESS_LABELS[key]} for key in fields]}
        check = " Check: " + ", ".join(ADDRESS_LABELS[key] for key in fields) + "." if fields else ""
        super().__init__("The Wire-Out address differs from the order's recipient address." + check
            + " Order recipient: " + (order_address.replace("\n", ", ") or "Not recorded")
            + ". Wire-Out recipient: " + wire_address.replace("\n", ", ")
            + ". Correct the Wire-Out fields to match the order, or correct the recipient address on the order first.")


def validation_error(exc, status=400):
    body = {"error": str(exc)}
    if isinstance(exc, AddressMismatch):
        body.update(code="wire_out_address_mismatch", address_comparison=exc.comparison)
    return JSONResponse(body, status)


def options(get_db, body, shipping_address):
    if not isinstance(body, dict):
        raise ValueError("Choose a Wire-Out provider and routing method.")
    configured = next((p for p in providers(get_db) if p["id"] == body.get("provider")), None)
    if not configured:
        raise ValueError("Choose an enabled Wire-Out provider.")
    route = body.get("routing") or "auto"
    if route not in ("auto", "florist"):
        raise ValueError("Choose automatic routing or select a florist.")
    if route == "florist" and not body.get("florist_id"):
        route = "auto"
    florist_id = fsn_orders.api_id(body.get("florist_id")) if route == "florist" else None
    if route == "florist" and not florist_id:
        raise ValueError("Select a florist from the recipient address search.")
    address = normalize_address(body.get("address"))
    if comparison_address(shipping_address) != comparison_address(address_label(address)):
        raise AddressMismatch(address, shipping_address)
    phone = body.get("phone", "")
    if not isinstance(phone, str) or len(phone) > 80 or len(phone_number(phone)) != 10:
        raise ValueError("Enter the recipient’s 10-digit phone number.")
    return {"provider": configured["id"], "environment": configured["environment"], "routing": route,
            "florist_id": florist_id, "florist_name": fsn_orders.plain(body.get("florist_name"), 200) if florist_id else None,
            "address": json.dumps(address, sort_keys=True), "phone": phone.strip()}


def save_checkout(pos, db, eid, reference, draft, *, auto_send=True):
    db.execute("""INSERT INTO wire_out_orders(entity_id,pos_reference,provider,environment,routing,
        florist_id,florist_name,address,phone,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
               (eid, reference, *(draft[k] for k in ("provider", "environment", "routing", "florist_id", "florist_name", "address", "phone")), pos.now_iso()))
    if auto_send:
        db.execute("UPDATE wire_out_orders SET auto_send=1 WHERE entity_id=?", (eid,))
        if any((financials.cents(row[0]) or 0) > 0 for row in db.execute("SELECT amount FROM payments WHERE entity_id=?", (eid,))):
            payment_check(pos, db, eid)
    else:
        # Paid website relays remain unsent until staff explicitly review them.
        db.execute("UPDATE wire_out_orders SET auto_send=0,recovery_hold=1 WHERE entity_id=?", (eid,))
    pos.audit(db, "wire_out_orders", eid, "draft", None, f"{draft['provider']}:{draft['environment']}:{draft['routing']}")


def row_for(db, eid):
    return db.execute("SELECT * FROM wire_out_orders WHERE entity_id=?", (eid,)).fetchone()


def state_for(row):
    if row["state"] == "sending" and time.time() - row["attempt_at"] >= STALE_SEND:
        return "uncertain"
    return row["state"]


def cancellation_verified(row):
    if not row or row["state"] != "sent" or not row["remote_id"]:
        return False
    if row["remote_status"] == "Cancelled":
        return True
    if row["remote_status"] == "Complete":
        return False
    try:
        evidence = json.loads(row["cancellation_verification"] or "{}")
    except (ValueError, TypeError):
        return False
    return (isinstance(evidence, dict) and evidence.get("remote_id") == row["remote_id"]
            and evidence.get("environment") == row["environment"]
            and bool(evidence.get("reason") and evidence.get("reference") and evidence.get("at")))


def verify_cancellation(pos, eid, body, token):
    reason, reference = body.get("reason"), body.get("reference")
    if (body.get("confirmed") is not True or not isinstance(reason, str)
            or not isinstance(reference, str) or not 1 <= len(reason.strip()) <= 500
            or not 1 <= len(reference.strip()) <= 200
            or any(not c.isprintable() for c in reason + reference)):
        return fsn_orders.error("Confirm FSN cancellation and enter the contact/reference and verification notes.")
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        user = staff.session(db, token)
        if not user or not user.admin or user.must_change_password:
            return fsn_orders.error("Administrator sign-in is required.", 403)
        order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
        row = row_for(db, eid)
        if (not order or user.location != (order["selling_location_id"] or 1)
                or order_refunds.removed(db, eid) or order_removal.pending(db, eid)
                or not row or row["state"] != "sent" or not row["remote_id"]
                or body.get("remote_id") != row["remote_id"]
                or body.get("environment") != row["environment"]
                or row["remote_status"] == "Complete"):
            return fsn_orders.error("This ticket is not eligible for cancellation verification. Reload it and review the original FSN order.", 409)
        if cancellation_verified(row):
            return {"ok": True, "already_verified": True}
        evidence = json.dumps({"remote_id": row["remote_id"], "environment": row["environment"],
                               "reference": reference.strip(), "reason": reason.strip(),
                               "at": pos.now_iso(), "verified_by": user.username})
        db.execute("UPDATE wire_out_orders SET cancellation_verification=? WHERE id=?", (evidence, row["id"]))
        pos.audit(db, "orders", eid, "fsn_cancellation_verified", None, evidence, actor=user.username)
    return {"ok": True}


def public(db, eid):
    row = row_for(db, eid)
    if not row:
        return None
    result = {key: row[key] for key in ("provider", "environment", "routing", "florist_id", "florist_name",
              "auto_send", "dispatch_after", "recovery_hold", "phone", "remote_id", "remote_status", "completed_on", "fill_cents", "charge_cents", "currency", "last_error")}
    return {**result, "address": json.loads(row["address"]), "state": state_for(row), "label": PROVIDERS[row["provider"]],
            "cancellation_verified": cancellation_verified(row),
            "fully_paid": fully_paid(db, eid),
            "house_account": house_account(db, eid),
            "house_send_approved": house_send_approved(db,eid),
            "send_enabled": row["environment"] == "development" or production_enabled(db)}


def order_for_send(db, eid):
    order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    if (not order or order["is_draft"] or order_refunds.removed(db, eid) or order_removal.pending(db,eid)
            or financials.is_cancelled(order["status"], order["detail_status"]) or not financials.is_wire_out(dict(order))):
        raise ValueError("An active, saved Wire-Out order is required.")
    return order


def phone_number(value):
    digits = re.sub(r"[^0-9]", "", value or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def price_string(cents):
    return f"{cents // 100}.{cents % 100:02}"


def prepare(db, row):
    order = order_for_send(db, row["entity_id"])
    order_intake.checkout_contacts(dict(order))
    address = json.loads(row["address"])
    if comparison_address(order["shipping_addr_raw"]) != comparison_address(address_label(address)):
        raise AddressMismatch(address, order["shipping_addr_raw"])
    names = (order["shipping_name"] or "").strip().rsplit(maxsplit=1)
    delivered = fsn_orders.day(order["delivery_date"])
    if len(names) != 2 or not delivered:
        raise ValueError("Enter a recipient first and last name and a valid delivery date.")
    if delivered < datetime.now(financials.SHOP_TIME).date().isoformat():
        raise ValueError("Choose a delivery date of today or later.")
    phone = phone_number(row["phone"])
    if len(phone) != 10:
        raise ValueError("Enter the recipient’s 10-digit phone number in the Wire-Out details.")
    country = address["country"].casefold()
    domestic = country in {"", "us", "usa", "united states", "united states of america", "ca", "can", "canada"}
    postal = address["postal"].upper()
    if domestic and (not re.fullmatch(r"[A-Z]{2}", address["state"].upper())
                     or not re.fullmatch(r"(?:[0-9]{5}(?:-[0-9]{4})?|[A-Z][0-9][A-Z] ?[0-9][A-Z][0-9])", postal)):
        raise ValueError("Use a two-letter state or province and a valid ZIP or postal code.")
    amount = 0
    gross_products = 0
    products = []
    for item in db.execute("""SELECT name,variant,qty,subtotal,discount FROM order_items
        WHERE entity_id=? AND NOT voided ORDER BY line_no,id""", (row["entity_id"],)):
        subtotal = financials.cents(item["subtotal"])
        price = subtotal - (financials.cents(item["discount"]) or 0) if subtotal is not None else -1
        if not item["name"] or price < 0:
            raise ValueError("Each Wire-Out item needs a name and valid price.")
        quantity = Decimal(str(item["qty"] or 1)).normalize()
        description = " · ".join(filter(None, (f"{quantity:f} × {item['name']}" if quantity != 1 else item["name"], item["variant"])))
        products.append({"name": item["name"], "description": description, "price_cents": price})
        amount += price
        gross_products += subtotal
    if not products or not 0 < amount <= 99_999_999_999:
        raise ValueError("Enter a positive Wire-Out merchandise amount.")
    subtotal = financials.cents(order["subtotal"])
    discount = financials.cents(order["pos_discount"]) or 0
    merchandise = subtotal + discount if subtotal is not None else -1
    delivery, tax = financials.cents(order["delivery_charge"]), financials.cents(order["tax"])
    if subtotal != gross_products or not 0 < merchandise <= amount or discount > 0:
        raise ValueError("Review the Wire-Out product totals and discounts before sending.")
    if delivery is None or tax is None or delivery < 0 or tax < 0:
        raise ValueError("Enter known, nonnegative delivery and tax amounts before sending this Wire-Out.")
    amount = merchandise + delivery + tax
    customer = financials.cents(order["grand_total"])
    retained = sum(financials.cents(order[key]) or 0 for key in ("wire_out_fee", "tips", "cc_fee"))
    if customer != amount + retained:
        raise ValueError("Review the Wire-Out totals before sending. Product, delivery, tax and fees must match the customer total.")
    if amount > 99_999_999_999:
        raise ValueError("The combined Wire-Out amount exceeds the supported limit.")
    description = "\n".join([*(item["description"] for item in products),
        f"Product total {price_string(merchandise)}; Delivery {price_string(delivery)}; Tax {price_string(tax)}.",
        "Combined order amount includes delivery and tax."])
    params = {"sendingFloristContact": order["employee"] or "Florist",
              "deliveryDate": delivered, "recipientFirstName": names[0], "recipientLastName": names[1],
              "deliveryAddress1": " ".join(filter(None, (address["street"], address["unit"]))),
              "deliveryCity": address["city"], "deliveryState": address["state"].upper() if domestic else "IT",
              "deliveryZipCode": postal, "recipientPhone": phone, "attention": address["company"],
              "deliverySpecialInstruction": order["delivery_instructions"] or "",
              "cardMessage": order["card_message"] or "", "totalOrderValue": price_string(amount),
              "occasionCode": str(OCCASIONS.get((order["occasion"] or "").strip().casefold(), 1))}
    if not domestic:
        params["deliveryCountry"] = address["country"]
    if row["routing"] == "florist":
        params["receivingFloristId"] = row["florist_id"]
    # FSN requires product prices to equal totalOrderValue. Send one inclusive
    # order price and retain the item/charge breakdown in its description.
    params.update({"products[0][name]": products[0]["name"] if len(products) == 1 else "Floral order",
                   "products[0][description]": description, "products[0][price]": price_string(amount)})
    preview = {"provider": row["provider"], "environment": row["environment"], "routing": row["routing"],
               "florist_name": row["florist_name"], "florist_id": row["florist_id"], "recipient": order["shipping_name"],
               "address": order["shipping_addr_raw"], "delivery_date": delivered, "phone": phone,
               "instructions": params["deliverySpecialInstruction"], "card_message": params["cardMessage"],
               "fill_cents": amount, "merchandise_cents": merchandise, "delivery_cents": delivery, "tax_cents": tax,
               "currency": order["currency"] or "USD",
               "customer_cents": financials.cents(order["grand_total"]), "wire_fee_cents": financials.cents(order["wire_out_fee"]),
               "products": products}
    digest = sha256(json.dumps([row["id"], params, preview], sort_keys=True).encode()).hexdigest()
    return {**preview, "digest": digest}, params


def send_client(pos, draft, *, for_send=False):
    if pos.DEMO_MODE or not fsn.enabled(pos.get_db):
        raise fsn.ConfigurationError("Enable Flower Shop Network in Wire Service settings.")
    client = fsn.Client.from_environment(pos.get_db)
    if client.environment != draft["environment"]:
        raise fsn.ConfigurationError("Restore the draft’s FSN environment before continuing.")
    if for_send and client.environment == "production":
        with closing(pos.get_db()) as db:
            if not production_enabled(db):
                raise fsn.ConfigurationError("Verify Wire-Out in Development, then enable live Wire-Out in Wire Service settings.")
    return client


def order_record(client, remote_id):
    response = client.request(fsn_orders.GET_ORDER, {"orderId": remote_id})
    order = response.get("order") if isinstance(response, dict) else None
    if not isinstance(order, dict) or fsn_orders.api_id(order.get("id")) != remote_id:
        raise fsn.ResponseError("FSN did not confirm the order reference.")
    return order


def remote_fields(order):
    currency = order.get("currency")
    return (fsn_orders.plain(order.get("status"), 35) or None, fsn_orders.day(order.get("dateCompleted")),
            fsn_orders.cents(order.get("charge")), currency if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency) else None)


def record_sent(pos, db, row, remote_id, order, amount):
    status, completed, charge, currency = remote_fields(order)
    db.execute("""UPDATE wire_out_orders SET state='sent',remote_id=?,remote_status=?,completed_on=?,fill_cents=?,
        charge_cents=?,currency=?,next_check=?,last_error=NULL,recovery_hold=0,updated_at=? WHERE id=?""",
               (remote_id, status, completed, amount, charge, currency, int(time.time()) + CHECK_INTERVAL, pos.now_iso(), row["id"]))
    if row["entity_id"] is not None:
        db.execute("UPDATE orders SET fsn_number=?,fsn_id=?,fsn_status=? WHERE entity_id=?",
                   (remote_id, remote_id, status or "Sent", row["entity_id"]))
    if status == "Complete":
        notify_delivered(pos, db, db.execute("SELECT * FROM wire_out_orders WHERE id=?", (row["id"],)).fetchone())
    pos.audit(db, "wire_out_orders", row["pos_reference"], "sent", None, f"fsn:{row['environment']}:{remote_id}")
    return {"ok": True, "remote_id": remote_id}


def check_florist(client, pos, draft, amount):
    # Check eligibility again just before the external send.
    address = json.loads(draft["address"])
    criteria = fsn_workspace.florist_params({"city": address["city"], "state": address["state"],
                                           "postal": address["postal"], "amount": price_string(amount)})
    directory = fsn_workspace.search_florists(pos.get_db, criteria, client=client)
    if not any(florist["id"] == draft["florist_id"] and not florist["blocked"] for florist in directory["rows"]):
        raise ValueError("The selected florist is unavailable. Choose another florist or automatic routing.")


def send(pos, eid, digest, *, automatic=False):
    with closing(pos.get_db()) as db:
        draft = row_for(db, eid)
        if not draft:
            return fsn_orders.error("This order has no Wire-Out draft.", 404)
        if draft["state"] == "sent":
            return {"ok": True, "remote_id": draft["remote_id"]}
        if draft["state"] != "ready":
            return fsn_orders.error("Verify the existing FSN send before trying again.", 409)
        if automatic and draft["recovery_hold"]:
            return fsn_orders.error("This Wire-Out is paused for corrections and requires a reviewed send.", 409)
        try:
            preview, _ = prepare(db, draft)
        except ValueError as exc:
            return validation_error(exc, 409)
        if not send_authorized(db, eid):
            return fsn_orders.error(send_requirement(db, eid), 409)
    if digest != preview["digest"]:
        return fsn_orders.error("The Wire-Out details changed. Review the order again.", 409)
    try:
        client = send_client(pos, draft, for_send=True)
        if draft["routing"] == "florist":
            check_florist(client, pos, draft, preview["fill_cents"])
    except (ValueError, fsn.ConfigurationError, fsn.ResponseError) as exc:
        return validation_error(exc, 409)

    attempt = secrets.token_hex(16)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = row_for(db, eid)
        if not row or row["state"] != "ready":
            return fsn_orders.error("Another send is already recorded for this order.", 409)
        if automatic and row["recovery_hold"]:
            return fsn_orders.error("This Wire-Out is paused for corrections and requires a reviewed send.", 409)
        if not send_authorized(db, eid):
            return fsn_orders.error(send_requirement(db, eid), 409)
        try:
            current, params = prepare(db, row)
        except ValueError as exc:
            return validation_error(exc, 409)
        if current["digest"] != digest:
            return fsn_orders.error("The Wire-Out details changed. Review the order again.", 409)
        if row["environment"] == "production" and not production_enabled(db):
            return fsn_orders.error("Live Wire-Out is disabled in Wire Service settings.", 409)
        db.execute("""UPDATE wire_out_orders SET state='sending',attempt=?,attempt_at=?,submitted_preview=?,
            last_error=NULL,updated_at=? WHERE id=?""", (attempt, int(time.time()), json.dumps(preview), pos.now_iso(), row["id"]))
    try:
        response = client.request(SEND, params)
        remote_id = fsn_orders.api_id(response.get("id")) if isinstance(response, dict) else None
        order = response.get("order") if remote_id else None
        if not remote_id or not isinstance(order, dict) or fsn_orders.api_id(order.get("id")) != remote_id:
            raise fsn.ResponseError("FSN did not return a confirmed order reference.")
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM wire_out_orders WHERE id=? AND attempt=? AND state='sending'",
                                 (row["id"], attempt)).fetchone()
            if not current:
                return fsn_orders.error("Verify the order in FSN before any new send.", 409)
            return record_sent(pos, db, current, remote_id, order, preview["fill_cents"])
    except fsn.ConfigurationError as exc:
        # The FSN client checks configuration before opening the network connection.
        state, message = "ready", str(exc)
    except (fsn.ResponseError, sqlite3.IntegrityError):
        state, message = "uncertain", "FSN did not confirm the response. Verify the order in FSN before sending again."
    with closing(pos.get_rw()) as db, db:
        db.execute("""UPDATE wire_out_orders SET state=?,last_error=?,updated_at=?
            WHERE id=? AND attempt=? AND state='sending'""", (state, message, pos.now_iso(), row["id"], attempt))
    return fsn_orders.error(message, 409)


def recovery_matches(draft, order):
    preview = json.loads(draft["submitted_preview"])
    original = preview.get("_original_wire") or {}
    address = json.loads(original.get("address") or draft["address"])
    recipient = order.get("recipient") or {}
    if not isinstance(recipient, dict):
        return False
    street = " ".join(filter(None, (address["street"], address["unit"])))
    name = f"{recipient.get('firstName') or ''} {recipient.get('lastName') or ''}".strip()
    return (fsn_orders.cents(order.get("charge")) is not None
            and fsn_orders.cents(order.get("orderValue")) == preview["fill_cents"]
            and order.get("dateDelivery") == preview["delivery_date"]
            and comparison_address(recipient.get("address")) == comparison_address(street)
            and comparison_address(name) == comparison_address(preview["recipient"])
            and comparison_address(recipient.get("zip")) == comparison_address(address["postal"]))


def recover(pos, eid, body):
    remote_id = fsn_orders.api_id(body.get("remote_id"))
    reason = fsn_orders.plain(body.get("reason"), 500)
    if "remote_id" in body and not remote_id:
        return fsn_orders.error("Enter a valid FSN order number.")
    if not remote_id and (body.get("not_sent") is not True or not reason):
        return fsn_orders.error("Enter the verified FSN order number or document why the prior send did not occur.")
    with closing(pos.get_db()) as db:
        previous = row_for(db, eid)
        can_link_paused = previous and previous["state"] == "ready" and previous["recovery_hold"] and remote_id
        if not previous or not (state_for(previous) == "uncertain" or can_link_paused):
            return fsn_orders.error("This order is not awaiting verification.", 409)
    order = None
    if remote_id:
        try:
            order = order_record(send_client(pos, previous), remote_id)
            if not recovery_matches(previous, order):
                return fsn_orders.error("The FSN order does not match the submitted relay.", 409)
        except (fsn.ConfigurationError, fsn.ResponseError) as exc:
            return validation_error(exc, 409)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = row_for(db, eid)
        can_link_paused = current and current["state"] == "ready" and current["recovery_hold"] and remote_id
        if not current or current["attempt"] != previous["attempt"] or not (state_for(current) == "uncertain" or can_link_paused):
            return fsn_orders.error("The send status changed. Reload the order.", 409)
        if order:
            if db.execute("SELECT 1 FROM wire_out_orders WHERE provider=? AND environment=? AND remote_id=?",
                          (current["provider"], current["environment"], remote_id)).fetchone():
                return fsn_orders.error("That FSN number is already linked to another POS order.", 409)
            snapshot = json.loads(previous["submitted_preview"])
            original = snapshot.get("_original_wire")
            if original:
                fields = ("provider", "environment", "routing", "florist_id", "florist_name", "address", "phone")
                db.execute("UPDATE wire_out_orders SET " + ",".join(f"{key}=?" for key in fields) + " WHERE id=?",
                           (*[original[key] for key in fields], current["id"]))
                current = row_for(db, eid)
            return record_sent(pos, db, current, remote_id, order, snapshot["fill_cents"])
        try:
            snapshot = json.loads(current["submitted_preview"])
            snapshot["_original_wire"] = {key: current[key] for key in
                ("provider", "environment", "routing", "florist_id", "florist_name", "address", "phone")}
        except (TypeError, ValueError, KeyError):
            return fsn_orders.error("The submitted order details are unavailable; contact support before retrying.", 409)
        db.execute("""UPDATE wire_out_orders SET state='ready',auto_send=0,recovery_hold=1,
            submitted_preview=?,last_error=NULL,updated_at=? WHERE id=?""", (json.dumps(snapshot), pos.now_iso(), current["id"]))
        pos.audit(db, "wire_out_orders", eid, "verified_not_sent", None, reason)
    return {"ok": True}


def fully_paid(db, eid):
    order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    if (not order or order["source"] != "clone" or order["is_draft"]
            or financials.is_cancelled(order["status"], order["detail_status"])
            or order_refunds.removed(db, eid)):
        return False
    total = financials.cents(order["grand_total"])
    paid = 0
    for payment in db.execute("SELECT amount,source FROM payments WHERE entity_id=? AND source<>'pos-collection'", (eid,)):
        amount = financials.cents(payment["amount"])
        if amount is None or amount < 0 or payment["source"] != "clone":
            return False
        paid += amount
    header = financials.cents(order["total_paid"])
    if header is not None and header != paid:
        return False
    # Actual collections count once; write-offs and credits never count as money received.
    collected = db.execute("SELECT coalesce(sum(cents),0) FROM invoice_collections WHERE entity_id=?", (eid,)).fetchone()[0]
    refunded = db.execute("SELECT coalesce(sum(cents),0) FROM invoice_adjustments WHERE entity_id=? AND kind='refund'", (eid,)).fetchone()[0]
    checkout_refunds = db.execute("SELECT coalesce(sum(r.cents),0) FROM checkout_refunds r JOIN payments p ON p.id=r.payment_id WHERE p.entity_id=?", (eid,)).fetchone()[0]
    return total is not None and total > 0 and paid + collected - refunded - checkout_refunds >= total


def validate_payment(pos, db, eid):
    row = row_for(db, eid)
    if not row or row["state"] == "sent":
        return
    if state_for(row) == "uncertain" or row["state"] == "sending":
        raise ValueError("Verify the existing FSN send before taking another payment on this Wire-Out.")
    prepare(db, row)
    try:
        send_client(pos, row, for_send=True)
    except fsn.ConfigurationError as exc:
        raise ValueError(str(exc)) from None


def house_send_approved(db,eid):
    row=row_for(db,eid)
    if not row or not row['house_send_approval'] or order_removal.pending(db,eid):
        return False
    try:
        approval=json.loads(row['house_send_approval'])
    except (ValueError,TypeError):
        return False
    if not isinstance(approval,dict) or type(approval.get('customer_id')) is not int or type(approval.get('cents')) is not int:
        return False
    order=db.execute('SELECT * FROM orders WHERE entity_id=?',(eid,)).fetchone()
    if not order or order['is_draft'] or order_refunds.removed(db,eid) or financials.is_cancelled(order['status'],order['detail_status']) or not order['house_account_due_date']:
        return False
    if db.execute('SELECT 1 FROM invoice_adjustments WHERE entity_id=?',(eid,)).fetchone():
        return False
    cid=customer_accounts.order_links(db).get(eid,order['customer_id'])
    cid=customer_accounts.links(db).get(cid,cid)
    return (cid,financials.cents(order['grand_total']))==(approval['customer_id'],approval['cents']) and order['payment_method']== 'house_account'


def house_account(db, eid):
    row = db.execute('SELECT payment_method FROM orders WHERE entity_id=?', (eid,)).fetchone()
    return bool(row and payment_types.identity(row['payment_method'])[0] == payment_types.HOUSE)


def send_authorized(db,eid):
    if order_removal.pending(db,eid):
        return False
    return house_send_approved(db,eid) if house_account(db,eid) else fully_paid(db,eid)


def send_requirement(db, eid):
    if order_removal.pending(db, eid):
        return 'Complete or cancel the pending order removal before sending this Wire-Out.'
    if house_account(db, eid):
        return 'Confirm the House Account charge and Wire-Out send before sending. No customer payment is required.'
    return 'Record the full payment before sending this Wire-Out.'


def require_house_confirmation(db,eid,confirmation,*,customer_id=None):
    order=db.execute('SELECT * FROM orders WHERE entity_id=?',(eid,)).fetchone()
    cid=customer_id if customer_id is not None else customer_accounts.order_links(db).get(eid,order['customer_id'])
    cid=customer_accounts.links(db).get(cid,cid)
    customer=db.execute('SELECT name FROM customers WHERE customer_id=?',(cid,)).fetchone()
    if (not isinstance(confirmation,dict) or confirmation.get('confirmed') is not True
            or type(confirmation.get('cents')) is not int or confirmation['cents']!=financials.cents(order['grand_total'])
            or not customer or confirmation.get('account_name')!=customer['name']):
        raise ValueError('Confirm the customer, House Account charge and Wire-Out send before continuing.')
    return cid


def authorize_house_send(pos,db,eid,confirmation):
    row=row_for(db,eid)
    if not row or row['state']=='sent':
        return False
    cid=require_house_confirmation(db,eid,confirmation)
    validate_payment(pos,db,eid)
    invoice=receivables.Receivables(db,financials.OrderLedger(db,entity_id=eid)).invoice(eid)
    if not invoice or invoice['account_key']!=customer_accounts.account_key(cid) or invoice['open_balance'] is None:
        raise ValueError('Verify the House Account customer and balance before sending this Wire-Out.')
    approval={'customer_id':cid,'cents':invoice['invoice_total'],'staff_id':staff.CURRENT.get().id,'at':pos.now_iso()}
    db.execute("UPDATE wire_out_orders SET house_send_approval=?,auto_send=1,dispatch_after=0,last_error=NULL WHERE entity_id=? AND state='ready'",(json.dumps(approval),eid))
    pos.audit(db,'orders',eid,'wire_house_send_approved',None,json.dumps(approval))
    return True


def payment_check(pos, db, eid):
    if order_removal.pending(db,eid):
        raise ValueError('This order has a removal pending. Complete or cancel removal before collecting payment.')
    validate_payment(pos, db, eid)
    db.execute("UPDATE wire_out_orders SET auto_send=1,dispatch_after=0,last_error=NULL WHERE entity_id=? AND state='ready'", (eid,))


def dispatch_paid(pos, client):
    now = int(time.time())
    with closing(pos.get_db()) as db:
        rows = db.execute("""SELECT w.* FROM wire_out_orders w JOIN orders o ON o.entity_id=w.entity_id
            WHERE w.environment=? AND w.auto_send=1 AND w.recovery_hold=0 AND w.state='ready' AND w.dispatch_after<=?
            AND NOT EXISTS (SELECT 1 FROM order_removal_requests m WHERE m.entity_id=o.entity_id AND m.state='pending')
            AND (w.house_send_approval IS NOT NULL OR round(coalesce(o.total_paid,0)*100) + coalesce((SELECT sum(c.cents) FROM invoice_collections c WHERE c.entity_id=o.entity_id),0)
                >= round(o.grand_total*100))
            ORDER BY w.dispatch_after,w.id LIMIT 5""", (client.environment, now)).fetchall()
    for row in rows:
        # Defer unpayable or invalid drafts so one old draft cannot starve the queue.
        with closing(pos.get_rw()) as db, db:
            if order_removal.pending(db,row['entity_id']):
                continue
            if not db.execute("""UPDATE wire_out_orders SET dispatch_after=? WHERE id=? AND state='ready' AND recovery_hold=0
                AND dispatch_after<=? RETURNING id""", (now + 30, row["id"], now)).fetchone():
                continue
            if not send_authorized(db, row["entity_id"]):
                continue
            try:
                preview, _ = prepare(db, row)
            except ValueError as exc:
                db.execute("UPDATE wire_out_orders SET last_error=? WHERE id=?", (str(exc), row["id"]))
                continue
        result = send(pos, row["entity_id"], preview["digest"], automatic=True)
        if isinstance(result, JSONResponse):
            message = json.loads(result.body).get("error", "The automatic FSN send needs attention.")
            with closing(pos.get_rw()) as db, db:
                db.execute("UPDATE wire_out_orders SET last_error=? WHERE id=? AND state='ready'", (message, row["id"]))


def notify_delivered(pos, db, row):
    if row["entity_id"] is None:
        return
    order = db.execute("SELECT increment_id,coalesce(selling_location_id,1) AS location FROM orders WHERE entity_id=?", (row["entity_id"],)).fetchone()
    if not order:
        return
    inserted = db.execute("""INSERT OR IGNORE INTO wire_out_deliveries
        (wire_id,entity_id,reference,environment,remote_id,created_at) VALUES(?,?,?,?,?,?) RETURNING id""",
        (row["id"], row["entity_id"], order["increment_id"], row["environment"], row["remote_id"], pos.now_iso())).fetchone()
    if inserted:
        phone_notifications.enqueue(db, f"wire-delivered:{row['environment']}:{row['remote_id']}",
            kind="wire-delivered", environment=row["environment"], entity_id=row["entity_id"], location=order["location"],
            payload={"title": "Test FSN delivery" if row["environment"] == "development" else "FSN order delivered",
                     "body": f"Ticket {order['increment_id']} was marked delivered by FSN.",
                     "url": f"/?notification=order&order_id={row['entity_id']}",
                     "tag": f"wire-delivered:{row['environment']}:{row['remote_id']}"})


def refresh_status(pos, client, row):
    order = order_record(client, row["remote_id"])
    status, completed, charge, currency = remote_fields(order)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT * FROM wire_out_orders WHERE id=? AND remote_id=? AND state='sent'", (row["id"], row["remote_id"])).fetchone()
        if not current:
            return
        # A slow older request cannot regress a delivery already confirmed.
        if current["remote_status"] == "Complete" and status != "Complete":
            status, completed = "Complete", current["completed_on"]
        db.execute("""UPDATE wire_out_orders SET remote_status=coalesce(?,remote_status),completed_on=coalesce(?,completed_on),
            charge_cents=coalesce(?,charge_cents),currency=coalesce(?,currency),next_check=?,last_error=NULL,updated_at=?
            WHERE id=?""", (status, completed, charge, currency, int(time.time()) + CHECK_INTERVAL, pos.now_iso(), row["id"]))
        if row["entity_id"] is not None and status:
            db.execute("UPDATE orders SET fsn_status=? WHERE entity_id=? AND fsn_id=?", (status, row["entity_id"], row["remote_id"]))
        if status != current["remote_status"]:
            pos.audit(db, "wire_out_orders", row["pos_reference"], "remote_status", current["remote_status"], status, actor="fsn")
        if status == "Complete":
            notify_delivered(pos, db, current)


def poll(pos, client):
    now = int(time.time())
    with closing(pos.get_db()) as db:
        due = db.execute("""SELECT * FROM wire_out_orders WHERE provider='fsn' AND environment=? AND state='sent'
            AND next_check<=? AND (coalesce(remote_status,'') NOT IN ('Complete','Cancelled') OR charge_cents IS NULL)
            ORDER BY next_check,id LIMIT 25""", (client.environment, now)).fetchall()
    for row in due:
        with closing(pos.get_rw()) as db, db:
            claimed = db.execute("""UPDATE wire_out_orders SET next_check=? WHERE id=? AND state='sent' AND next_check<=?
                RETURNING id""", (now + CHECK_INTERVAL, row["id"], now)).fetchone()
        if not claimed:
            continue
        try:
            refresh_status(pos, client, row)
        except (fsn.ConfigurationError, fsn.ResponseError):
            with closing(pos.get_rw()) as db, db:
                db.execute("UPDATE wire_out_orders SET last_error='The hourly FSN status check failed; it will retry.' WHERE id=?", (row["id"],))


async def run(pos):
    async def loop(operation, interval):
        while True:
            try:
                if not pos.DEMO_MODE and fsn.enabled(pos.get_db):
                    client = fsn.Client.from_environment(pos.get_db)
                    await run_in_threadpool(operation, pos, client)
            except (fsn.ConfigurationError, fsn.ResponseError, sqlite3.Error, OSError, ValueError):
                pos.LOGGER.warning("The Wire-Out background check could not finish.")
            await asyncio.sleep(interval)
    await asyncio.gather(loop(dispatch_paid, 2), loop(poll, 30))


def list_state(row):
    if row["state"] == "sent":
        status = row["remote_status"] or "Sent"
        return "FSN · " + ("Delivered" if status == "Complete" else status)
    if state_for(row) == "uncertain":
        return "FSN · Verify send"
    if row["state"] == "sending":
        return "FSN · Sending"
    if row["last_error"]:
        return "FSN · Needs attention"
    return "FSN · Awaiting payment" if row["auto_send"] else "FSN · Not sent"


def list_states(db, ids):
    def label(row):
        if row['state'] == 'ready' and row['recovery_hold']:
            return 'FSN · Paused for correction'
        if row['state'] == 'ready' and not row['last_error']:
            if house_account(db, row['entity_id']) and not house_send_approved(db, row['entity_id']):
                return 'FSN · House Account confirmation required'
            if row['auto_send'] and send_authorized(db, row['entity_id']):
                return 'FSN · Queued to send'
        return list_state(row)
    return {row["entity_id"]: {"label": label(row), "state": state_for(row),
            "provider_status": row["remote_status"], "error": row["last_error"], "updated_at": row["updated_at"]}
            for row in db.execute("SELECT * FROM wire_out_orders WHERE entity_id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))}


def install(pos):
    @pos.app.get("/api/wire-out/updates")
    async def wire_out_updates(request: Request):
        if denied := await pos.guard(request):
            return denied
        raw_ids = request.query_params.get("ids", "")
        if len(raw_ids) > 2500 or not re.fullmatch(r"[0-9,]*", raw_ids):
            return fsn_orders.error("Choose valid order references.")
        ids = list({int(value) for value in raw_ids.split(",") if value})
        if len(ids) > 250 or any(value > 2**63-1 for value in ids):
            return fsn_orders.error("Choose up to 250 order references.")
        user = staff.CURRENT.get()
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            allowed = [row[0] for row in db.execute("""SELECT entity_id FROM orders
                WHERE entity_id IN (SELECT value FROM json_each(?))
                AND (? IS NULL OR coalesce(selling_location_id,1)=?)
                AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=orders.entity_id)""",
                (json.dumps(ids), user.location, user.location))]
            events = db.execute("""SELECT d.id,d.entity_id,d.reference,d.environment,d.remote_id FROM wire_out_deliveries d
                JOIN orders o ON o.entity_id=d.entity_id
                WHERE (? IS NULL OR coalesce(o.selling_location_id,1)=?)
                AND NOT EXISTS (SELECT 1 FROM wire_out_delivery_reads r WHERE r.event_id=d.id AND r.staff_id=?)
                AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=d.entity_id)
                ORDER BY d.id LIMIT 20""", (user.location, user.location, user.id)).fetchall()
            return {"statuses": list_states(db, allowed), "deliveries": [dict(row) for row in events]}

    @pos.app.post("/api/wire-out/updates/acknowledge")
    async def wire_out_acknowledge(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request)
        ids = body.get("ids")
        if not isinstance(ids, list) or len(ids) > 20 or any(type(value) is not int or value < 1 or value > 2**63-1 for value in ids):
            return fsn_orders.error("Choose the delivery notifications to dismiss.")
        user = staff.CURRENT.get()
        with closing(pos.get_rw()) as db, db:
            db.execute("""INSERT OR IGNORE INTO wire_out_delivery_reads(event_id,staff_id)
                SELECT d.id,? FROM wire_out_deliveries d JOIN orders o ON o.entity_id=d.entity_id
                WHERE d.id IN (SELECT value FROM json_each(?)) AND (? IS NULL OR coalesce(o.selling_location_id,1)=?)""",
                (user.id, json.dumps(ids), user.location, user.location))
        return {"ok": True}

    @pos.app.get("/api/wire-out/providers")
    async def wire_out_providers(request: Request):
        if denied := await pos.guard(request):
            return denied
        return {"rows": [] if pos.DEMO_MODE else providers(pos.get_db)}

    @pos.app.post("/api/order/{eid}/wire-out")
    async def wire_out_options(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request)
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = row_for(db, eid)
            if not row or row["state"] != "ready":
                return fsn_orders.error("Only an unsent Wire-Out draft can be edited.", 409)
            try:
                order = order_for_send(db, eid)
                draft = options(pos.get_db, body, order["shipping_addr_raw"])
                if draft["environment"] != row["environment"]:
                    raise ValueError("Restore the draft’s original FSN environment before editing.")
            except ValueError as exc:
                return validation_error(exc, 409)
            db.execute("""UPDATE wire_out_orders SET provider=?,environment=?,routing=?,florist_id=?,florist_name=?,
                address=?,phone=?,updated_at=?,last_error=NULL WHERE id=?""", (*draft.values(), pos.now_iso(), row["id"]))
            pos.audit(db, "wire_out_orders", eid, "route", row["routing"], draft["routing"])
        return {"ok": True}

    @pos.app.post("/api/order/{eid}/wire-out/review")
    async def wire_out_review(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            row = row_for(db, eid)
            if not row or row["state"] != "ready":
                return fsn_orders.error("This Wire-Out is unavailable for review.", 409)
            try:
                preview, _ = prepare(db, row)
            except ValueError as exc:
                return validation_error(exc, 409)
        return preview

    @pos.app.post("/api/order/{eid}/wire-out/send")
    async def send_wire_out(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request)
        digest = body.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            return fsn_orders.error("Review the Wire-Out before sending.")
        return await run_in_threadpool(send, pos, eid, digest)

    @pos.app.post("/api/order/{eid}/wire-out/verify")
    async def verify_wire_out(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(recover, pos, eid, await json_object(request))

    @pos.app.post("/api/order/{eid}/wire-out/verify-cancellation")
    async def verify_wire_cancellation(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(verify_cancellation, pos, eid, await json_object(request), request.cookies.get(pos.COOKIE))

    @pos.app.post("/api/order/{eid}/wire-out/refresh")
    async def refresh_wire_out(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            row = row_for(db, eid)
        if not row or row["state"] != "sent":
            return fsn_orders.error("Send the order before checking its FSN status.", 409)
        try:
            client = send_client(pos, row)
            await run_in_threadpool(refresh_status, pos, client, row)
        except (fsn.ConfigurationError, fsn.ResponseError) as exc:
            return validation_error(exc, 409)
        return {"ok": True}
