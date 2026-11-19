"""Saved outbound wire orders, explicit submission, and provider reconciliation."""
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
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import financials, fsn, fsn_orders, fsn_workspace, order_refunds, order_intake, staff
    from .request_payloads import json_object
else:
    import financials, fsn, fsn_orders, fsn_workspace, order_refunds, order_intake, staff
    from request_payloads import json_object

LIVE_SETTING = "fsn_live_wire_out"
SEND = "RelayOrder.apiSendOrder"
STALE_SEND = 180
CHECK_INTERVAL = 300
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
    CHECK((routing='florist') = (florist_id IS NOT NULL)),
    UNIQUE(provider,environment,remote_id)
)"""


def migrate(db):
    db.execute(SCHEMA)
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
        raise ValueError("Enter the recipient’s structured address for Wire Out.")
    fields = {}
    for key in ADDRESS_FIELDS:
        part = value.get(key, "")
        if not isinstance(part, str) or len(part) > 200 or "\0" in part:
            raise ValueError("Enter valid recipient address fields.")
        fields[key] = part.strip()
    if not all(fields[key] for key in ("street", "city", "state", "postal")):
        raise ValueError("Enter the recipient’s street, city, state and postal code.")
    return fields


def address_label(address):
    city_state = ", ".join(filter(None, (address["city"], address["state"])))
    locality = " ".join(filter(None, (city_state, address["postal"])))
    return "\n".join(filter(None, (address["company"], address["street"], address["unit"], locality, address["country"])))


def comparison_address(address):
    return " ".join(re.split(r"[,\s]+", address.strip().casefold())).strip() if isinstance(address, str) else ""


def options(get_db, body, shipping_address):
    if not isinstance(body, dict):
        raise ValueError("Choose a Wire-Out provider and routing method.")
    configured = next((p for p in providers(get_db) if p["id"] == body.get("provider")), None)
    if not configured:
        raise ValueError("Choose an enabled Wire-Out provider.")
    route = body.get("routing")
    if route not in ("auto", "florist"):
        raise ValueError("Choose automatic routing or select a florist.")
    florist_id = fsn_orders.api_id(body.get("florist_id")) if route == "florist" else None
    if route == "florist" and not florist_id:
        raise ValueError("Select a florist from the recipient address search.")
    address = normalize_address(body.get("address"))
    if comparison_address(shipping_address) != comparison_address(address_label(address)):
        raise ValueError("Match the structured Wire-Out address to the recipient address on the order.")
    phone = body.get("phone", "")
    if not isinstance(phone, str) or len(phone) > 80 or len(phone_number(phone)) != 10:
        raise ValueError("Enter the recipient’s 10-digit phone number.")
    return {"provider": configured["id"], "environment": configured["environment"], "routing": route,
            "florist_id": florist_id, "florist_name": fsn_orders.plain(body.get("florist_name"), 200) if florist_id else None,
            "address": json.dumps(address, sort_keys=True), "phone": phone.strip()}


def save_checkout(pos, db, eid, reference, draft):
    db.execute("""INSERT INTO wire_out_orders(entity_id,pos_reference,provider,environment,routing,
        florist_id,florist_name,address,phone,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
               (eid, reference, *draft.values(), pos.now_iso()))
    pos.audit(db, "wire_out_orders", eid, "draft", None, f"{draft['provider']}:{draft['environment']}:{draft['routing']}")


def row_for(db, eid):
    return db.execute("SELECT * FROM wire_out_orders WHERE entity_id=?", (eid,)).fetchone()


def state_for(row):
    if row["state"] == "sending" and time.time() - row["attempt_at"] >= STALE_SEND:
        return "uncertain"
    return row["state"]


def public(db, eid):
    row = row_for(db, eid)
    if not row:
        return None
    result = {key: row[key] for key in ("provider", "environment", "routing", "florist_id", "florist_name",
              "phone", "remote_id", "remote_status", "completed_on", "fill_cents", "charge_cents", "currency", "last_error")}
    return {**result, "address": json.loads(row["address"]), "state": state_for(row), "label": PROVIDERS[row["provider"]],
            "send_enabled": row["environment"] == "development" or production_enabled(db)}


def order_for_send(db, eid):
    order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    if (not order or order["is_draft"] or order_refunds.removed(db, eid)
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
        raise ValueError("The recipient address changed. Update the Wire-Out routing details before sending.")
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
        charge_cents=?,currency=?,next_check=?,last_error=NULL,updated_at=? WHERE id=?""",
               (remote_id, status, completed, amount, charge, currency, int(time.time()) + CHECK_INTERVAL, pos.now_iso(), row["id"]))
    if row["entity_id"] is not None:
        db.execute("UPDATE orders SET fsn_number=?,fsn_id=?,fsn_status=? WHERE entity_id=?",
                   (remote_id, remote_id, status or "Sent", row["entity_id"]))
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


def send(pos, eid, digest):
    with closing(pos.get_db()) as db:
        draft = row_for(db, eid)
        if not draft:
            return fsn_orders.error("This order has no Wire-Out draft.", 404)
        if draft["state"] == "sent":
            return {"ok": True, "remote_id": draft["remote_id"]}
        if draft["state"] != "ready":
            return fsn_orders.error("Verify the existing FSN send before trying again.", 409)
        try:
            preview, _ = prepare(db, draft)
        except ValueError as exc:
            return fsn_orders.error(str(exc), 409)
    if digest != preview["digest"]:
        return fsn_orders.error("The Wire-Out details changed. Review the order again.", 409)
    try:
        client = send_client(pos, draft, for_send=True)
        if draft["routing"] == "florist":
            check_florist(client, pos, draft, preview["fill_cents"])
    except (ValueError, fsn.ConfigurationError, fsn.ResponseError) as exc:
        return fsn_orders.error(str(exc), 409)

    attempt = secrets.token_hex(16)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = row_for(db, eid)
        if not row or row["state"] != "ready":
            return fsn_orders.error("Another send is already recorded for this order.", 409)
        try:
            current, params = prepare(db, row)
        except ValueError as exc:
            return fsn_orders.error(str(exc), 409)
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
    address = json.loads(draft["address"])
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
    if not remote_id and (body.get("not_sent") is not True or not reason):
        return fsn_orders.error("Enter the verified FSN order number or document why the prior send did not occur.")
    with closing(pos.get_db()) as db:
        previous = row_for(db, eid)
        if not previous or state_for(previous) != "uncertain":
            return fsn_orders.error("This order is not awaiting verification.", 409)
    order = None
    if remote_id:
        try:
            order = order_record(send_client(pos, previous), remote_id)
            if not recovery_matches(previous, order):
                return fsn_orders.error("The FSN order does not match the submitted relay.", 409)
        except (fsn.ConfigurationError, fsn.ResponseError) as exc:
            return fsn_orders.error(str(exc), 409)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = row_for(db, eid)
        if not current or current["attempt"] != previous["attempt"] or state_for(current) != "uncertain":
            return fsn_orders.error("The send status changed. Reload the order.", 409)
        if order:
            if db.execute("SELECT 1 FROM wire_out_orders WHERE provider=? AND environment=? AND remote_id=?",
                          (current["provider"], current["environment"], remote_id)).fetchone():
                return fsn_orders.error("That FSN number is already linked to another POS order.", 409)
            return record_sent(pos, db, current, remote_id, order, json.loads(previous["submitted_preview"])["fill_cents"])
        db.execute("""UPDATE wire_out_orders SET state='ready',attempt=NULL,attempt_at=NULL,submitted_preview=NULL,
            last_error=NULL,updated_at=? WHERE id=?""", (pos.now_iso(), current["id"]))
        pos.audit(db, "wire_out_orders", eid, "verified_not_sent", None, reason)
    return {"ok": True}


def refresh_status(pos, client, row):
    order = order_record(client, row["remote_id"])
    status, completed, charge, currency = remote_fields(order)
    with closing(pos.get_rw()) as db, db:
        db.execute("""UPDATE wire_out_orders SET remote_status=coalesce(?,remote_status),completed_on=coalesce(?,completed_on),
            charge_cents=coalesce(?,charge_cents),currency=coalesce(?,currency),next_check=?,updated_at=?
            WHERE id=? AND remote_id=?""", (status, completed, charge, currency,
                    int(time.time()) + CHECK_INTERVAL, pos.now_iso(), row["id"], row["remote_id"]))
        if row["entity_id"] is not None and status:
            db.execute("UPDATE orders SET fsn_status=? WHERE entity_id=? AND fsn_id=?",
                       (status, row["entity_id"], row["remote_id"]))


def poll(pos, client):
    with closing(pos.get_db()) as db:
        due = db.execute("""SELECT * FROM wire_out_orders WHERE provider='fsn' AND environment=? AND state='sent'
            AND next_check<=? AND (coalesce(remote_status,'') NOT IN ('Complete','Cancelled') OR charge_cents IS NULL)
            ORDER BY next_check,id LIMIT 2""", (client.environment, int(time.time()))).fetchall()
    for row in due:
        try:
            refresh_status(pos, client, row)
        except (fsn.ConfigurationError, fsn.ResponseError):
            with closing(pos.get_rw()) as db, db:
                db.execute("UPDATE wire_out_orders SET next_check=? WHERE id=?",
                           (int(time.time()) + CHECK_INTERVAL, row["id"]))


def install(pos):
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
                return fsn_orders.error(str(exc), 409)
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
                return fsn_orders.error(str(exc), 409)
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
            return fsn_orders.error(str(exc), 409)
        return {"ok": True}
