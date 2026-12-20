"""Use the published storefront and normal checkout pricing without authorizing a card."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool

if __package__:
    from . import demo, inventory_reservations, staff, storefront_orders, storefront_payments, web_order_products
    from .request_payloads import json_object
else:
    import demo, inventory_reservations, staff, storefront_orders, storefront_payments, web_order_products
    from request_payloads import json_object

SAMPLE = dict(name="Sample Customer", email="customer@example.invalid", phone="803-555-0101",
              billing_street="1 Example Street", billing_city="Example City", billing_state="SC",
              billing_postal="00000", billing_country="US", billing_unit="",
              recipient="Sample Recipient", recipient_phone="803-555-0103",
              recipient_street="3 Example Way", recipient_city="Example City", recipient_state="SC",
              recipient_postal="00000", recipient_country="US", recipient_unit="",
              instructions="Fictional demo order. Do not fulfill or contact the customer.")
MESSAGES = ("Thinking of you.", "Happy birthday!", "Thank you for everything.", "With deepest sympathy.", "With love.")


def context(db, stores):
    today = datetime.now(ZoneInfo(staff.location_time_zone(db, 1))).date()
    return dict(enabled=bool(stores), demo=True, locations=stores, generation=demo.generation(db),
                sample=SAMPLE, messages=MESSAGES, today=today.isoformat())


def submit(pos, raw, client):
    key = raw.get("request_key")
    if not isinstance(key, str) or not storefront_orders.KEY.fullmatch(key):
        raise ValueError("Reload the demo checkout.")
    message = raw.get("message", "")
    if message not in ("", *MESSAGES):
        raise ValueError("Choose a sample card message.")
    # Never persist visitor-supplied identities, contact details, free text or payment data.
    order = {**SAMPLE, **{k: raw.get(k, "") for k in ("items", "fulfillment", "date", "time", "occasion")},
             "billing_address": "1 Example Street, Example City, SC 00000",
             "address": "3 Example Way, Example City, SC 00000", "message": message}
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not pos.LIVE_DEMO or not demo.live_sample(db) or demo.generation(db) != raw.get("generation"):
            return storefront_orders.fail("The demo has reset. Reload checkout before ordering.", 409)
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
        receipt.update(totals, shop=shop["shop_name"], shop_phone=shop["shop_phone"], shop_address=shop["shop_addr1"],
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
    payload = json.dumps(details, sort_keys=True)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    previous = db.execute("SELECT digest,created_at FROM storefront_requests WHERE request_key=?", (key,)).fetchone()
    if previous:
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
