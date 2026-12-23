"""Use the published storefront and normal checkout pricing without authorizing a card."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
import sqlite3
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool

if __package__:
    from . import demo, demo_customers, inventory_reservations, staff, storefront_orders, storefront_payments, web_order_products
    from .request_payloads import json_object
else:
    import demo, demo_customers, inventory_reservations, staff, storefront_orders, storefront_payments, web_order_products
    from request_payloads import json_object

MESSAGES = ("Thinking of you.", "Happy birthday!", "Thank you for everything.", "With deepest sympathy.", "With love.")


def sample(generation, recipient_id):
    billing = demo_customers.addresses(generation)[0]
    name, _, phone, destination = demo_customers.contact(generation, recipient_id)
    return dict(name="Sample Customer", email="customer@example.invalid", phone="803-555-0101",
                billing_street=billing.street, billing_city=billing.city, billing_state="SC",
                billing_postal=billing.postal, billing_country="US", billing_unit="", billing_address=billing.raw,
                recipient=name, recipient_phone=phone, recipient_street=destination.street, recipient_city=destination.city,
                recipient_state="SC", recipient_postal=destination.postal, recipient_country="US", recipient_unit="",
                address=destination.raw, instructions="Fictional demo order. Do not fulfill or contact the customer.")


def context(db, stores, recipient=None):
    today = datetime.now(ZoneInfo(staff.location_time_zone(db, 1))).date()
    generation = demo.generation(db)
    cid = int(recipient) if recipient and len(recipient) <= 3 and recipient.isdecimal() else 0
    if not 5 <= cid <= demo_customers.CUSTOMER_COUNT:
        cid = 5 + secrets.randbelow(demo_customers.CUSTOMER_COUNT - 4)
    return dict(enabled=bool(stores), demo=True, locations=stores, generation=generation, recipient_id=cid,
                sample=sample(generation, cid), messages=MESSAGES, today=today.isoformat())


def submit(pos, raw, client):
    key = raw.get("request_key")
    if not isinstance(key, str) or not storefront_orders.KEY.fullmatch(key):
        raise ValueError("Reload the demo checkout.")
    message = raw.get("message", "")
    if message not in ("", *MESSAGES):
        raise ValueError("Choose a sample card message.")
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not pos.LIVE_DEMO or not demo.live_sample(db) or demo.generation(db) != raw.get("generation"):
            return storefront_orders.fail("The demo has reset. Reload checkout before ordering.", 409)
        # Rebuild the selected sample. Never persist visitor-supplied contacts or addresses.
        order = sample(raw["generation"], raw.get("recipient_id", 5))
        order.update({k: raw.get(k, "") for k in ("items", "fulfillment", "date", "time", "occasion")})
        order["message"] = message
        order["acknowledgments"] = raw.get("acknowledgments", {})
        seller = storefront_payments.operator(db, raw.get("location_id"))
        body, totals = storefront_payments.server_checkout(pos, db, order, seller, key)
        if type(raw.get("amount_cents")) is not int or raw["amount_cents"] != totals["amount_cents"]:
            raise ValueError("The total changed. Please recalculate it before ordering.")
        queued = queue(pos, db, order, seller, key, body, totals, client)
        if not isinstance(queued, tuple):
            return queued
        details, created = queued
        items = details["items"]
        shop = pos.read_settings(db, location=seller.location)
        receipt = {k: details[k] for k in ("name", "email", "phone", "recipient", "recipient_phone", "address",
                                          "date", "time", "fulfillment", "message", "occasion")}
        receipt.update(totals, acknowledgments=details.get('acknowledgments'), shop=shop["shop_name"], shop_phone=shop["shop_phone"],
                       shop_address=", ".join((shop["shop_addr1"], shop["shop_addr2"])),
                       location=shop["shop_name"], ordered=created, demo=True, reference=key[:12].upper(),
                       items=[dict(name=i["name"], variant=i["variant"], quantity=i["quantity"],
                                   unit_cents=i["unit_cents"], total_cents=i["quantity"] * i["unit_cents"]) for i in items])
        return storefront_payments.response(dict(status="awaiting_acceptance", demo=True, receipt=receipt,
                                                  reference=receipt["reference"], amount_cents=totals["amount_cents"]))


def queue(pos, db, order, seller, key, body, totals, client):
    """Save both generated and visitor orders with their original recipes, photos and stock holds."""
    web_order_products.retain_photos(db, body)
    items = [{**line, "quantity": line["qty"], "unit_cents": pos.financials.cents(line["price"])}
             for line in body["items"]]
    details = dict(storefront_orders.contacts(order), demo=True, location_id=seller.location,
                   delivery_charge=body["delivery_charge"], items=items, web_order_totals=totals)
    if body.get("acknowledgments"):
        details["acknowledgments"] = body["acknowledgments"]
    payload = json.dumps(details, sort_keys=True)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    previous = db.execute("SELECT digest,created_at FROM storefront_requests WHERE request_key=?", (key,)).fetchone()
    if previous:
        if details.get("acknowledgments"):
            saved = json.loads(db.execute("SELECT details FROM storefront_requests WHERE request_key=?", (key,)).fetchone()[0])
            if saved.get("acknowledgments"):
                details["acknowledgments"]["accepted_at"] = saved["acknowledgments"]["accepted_at"]
                digest = hashlib.sha256(json.dumps(details, sort_keys=True).encode()).hexdigest()
        if previous["digest"] != digest:
            return storefront_orders.fail("This reference is already in use. Check Web Orders.", 409)
        created = previous["created_at"]
    else:
        client_hash = storefront_payments.checkout_client(pos, client)
        since = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
        if db.execute("SELECT count(*) FROM storefront_requests WHERE client_hash=? AND created_at>=?",
                      (client_hash, since)).fetchone()[0] >= 10:
            return storefront_orders.fail("Please wait a few minutes before sending more demo orders.", 429)
        quantities = {}
        for item in items:
            quantities[item["sku"]] = quantities.get(item["sku"], 0) + item["quantity"]
        inventory_reservations.reserve(db, "web:" + key, quantities)
        created = pos.now_iso()
        db.execute("""INSERT INTO storefront_requests(request_key,digest,client_hash,created_at,details)
                      VALUES (?,?,?,?,?)""", (key, digest, client_hash, created, payload))
    return details, created


async def checkout(pos, request):
    if request.url.scheme != "https" or request.headers.get("origin") != str(request.base_url).rstrip("/"):
        return storefront_orders.fail("Same-origin HTTPS required.", 403)
    try:
        data = await json_object(request, 20 * 1024)
        return await run_in_threadpool(submit, pos, data, request.client.host if request.client else None)
    except ValueError as exc:
        return storefront_orders.fail(exc)
    except sqlite3.Error:
        return storefront_orders.fail("Demo checkout is unavailable. Refresh and try again.", 503)
