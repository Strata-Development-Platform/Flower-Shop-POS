"""Capture storefront requests for staff review before they become shop orders."""
from contextlib import closing
import os
import json
from pathlib import Path
import re
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import customer_email, demo_customers, order_intake, staff, inventory_reservations
    from .request_payloads import json_object
    from .storefront_pages import online_orderable, price_choices
else:
    import customer_email
    import demo_customers
    import order_intake
    import staff
    import inventory_reservations
    from request_payloads import json_object
    from storefront_pages import online_orderable, price_choices


SCHEMA = """CREATE TABLE IF NOT EXISTS storefront_requests (
    request_key TEXT PRIMARY KEY, digest TEXT NOT NULL, client_hash TEXT NOT NULL,
    created_at TEXT NOT NULL, details TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new'
        CHECK(status IN ('new','draft','closed')), order_id INTEGER)"""
ASSET = Path(__file__).resolve().parent / "static" / "storefront-cart.js"
KEY = re.compile(r"[a-f0-9]{32}")
EMAIL = re.compile(r"[^\s@]{1,64}@[^\s@.]+(?:\.[^\s@.]+)+")
MAX_ITEMS = 15
MAX_QUANTITY = 25


def migrate(db):
    if __package__:
        from . import storefront_payments
    else:
        import storefront_payments
    storefront_payments.migrate(db)
    db.execute(SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS storefront_requests_client ON storefront_requests(client_hash,created_at)")
    db.execute("CREATE INDEX IF NOT EXISTS storefront_requests_status ON storefront_requests(status,created_at)")


class CheckoutConflict(ValueError):
    pass


def fail(error, status=400):
    return JSONResponse({"error": str(error)}, status)


def read_text(raw, key, limit, label, *, required=False):
    value = raw.get(key, "")
    value = value.strip() if isinstance(value, str) else None
    if value is None or len(value) > limit or "\0" in value or required and not value:
        raise ValueError(f"Enter {label}. Use up to {limit} characters.")
    return value


def contacts(body):
    details = {}
    for key, limit, label, required in (
        ("name", 120, "your name", True), ("email", 254, "your email", True),
        ("phone", 40, "your phone", True), ("billing_address", 500, "your address", True),
        ("recipient", 120, "the recipient’s name", False), ("recipient_phone", 40, "the recipient’s phone", False),
        ("address", 700, "the delivery address", False), ("message", 500, "the card message", False),
        ("instructions", 500, "delivery or pickup notes", False),
        ("occasion", 80, "an occasion", False),
    ):
        details[key] = read_text(body, key, limit, label, required=required)
    if details["occasion"] and details["occasion"] not in order_intake.OCCASION_CHOICES:
        raise ValueError("Choose an occasion from the list.")
    if not EMAIL.fullmatch(details["email"]) or customer_email.is_placeholder(details["email"]):
        raise ValueError("Enter a working email address.")
    details["fulfillment"] = read_text(body, "fulfillment", 10, "pickup or delivery", required=True)
    details["date"] = order_intake.validate_fulfillment_date(body.get("date"))
    details["time"] = read_text(body, "time", 5, "a pickup time")
    if details["fulfillment"] == "delivery":
        if not all(details[key] for key in ("recipient", "recipient_phone", "address")):
            raise ValueError("Enter the delivery address, recipient name, and recipient phone.")
        details["time"] = ""
    elif details["fulfillment"] == "pickup":
        order_intake.validate_pickup(details["date"], details["time"])
        details["recipient"] = details["recipient_phone"] = details["address"] = ""
    else:
        raise ValueError("Choose pickup or delivery.")
    return details


def requested_items(body):
    raw = body.get("items")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ITEMS:
        raise ValueError(f"Choose up to {MAX_ITEMS} arrangements.")
    items = []
    seen = set()
    for line in raw:
        if not isinstance(line, dict):
            raise ValueError("Review the items in your cart.")
        slug = read_text(line, "product", 90, "a product", required=True)
        size = line.get("size")
        quantity, price = line.get("quantity"), line.get("unit_cents")
        if (type(size) is not int or not -1 <= size <= 11 or type(quantity) is not int or not 1 <= quantity <= MAX_QUANTITY
                or type(price) is not int or not 0 <= price <= 100_000_000 or (slug, size) in seen):
            raise ValueError("Review the sizes, quantities, and prices in your cart.")
        seen.add((slug, size))
        variant = read_text(line, "variant", 80, "the selected size")
        items.append((slug, size, variant, quantity, price))
    return items


def catalog_lines(items, published):
    products = {item["slug"]: item for item in published["products"]}
    result = []
    for slug, index, quoted_variant, quantity, quoted in items:
        product = products.get(slug)
        if not product or not online_orderable(product):
            raise CheckoutConflict("An arrangement in your cart is no longer offered here. Remove it and browse the latest flowers.")
        if index == -1:
            variant, price = "", product["price_cents"]
        else:
            choice = next((row for row in price_choices(product) if row[0] == index), None)
            if choice is None:
                raise CheckoutConflict("A size in your cart has changed. Remove it and add the current arrangement.")
            _, variant, price = choice
        if variant != quoted_variant:
            raise CheckoutConflict("A size in your cart has changed. Remove it and add the current arrangement.")
        if price is None or price != quoted:
            raise CheckoutConflict("A price has changed. Remove the item and add it again to see the current price.")
        result.append({"name": product["title"], "sku": product["sku"], "variant": variant, "quantity": quantity,
                       "unit_cents": price, "photo": product.get("photo", ""),
                       "is_addon": product.get("checkout_addon") is True, "product_slug": slug})
    return result


def validate_stock(db, lines, *, exclude_hold=None):
    quantities = {}
    for line in lines:
        sku = line["sku"]
        quantities[sku] = quantities.get(sku, 0) + line["quantity"]
    for sku, quantity in quantities.items():
        row = db.execute("SELECT stock_quantity,stock_status,disabled FROM catalog WHERE sku=?", (sku,)).fetchone()
        held = db.execute("""SELECT coalesce(sum(l.quantity),0) FROM inventory_reservation_lines l
            JOIN inventory_reservations r ON r.request_key=l.request_key
            WHERE l.sku=? AND r.state='reserved' AND r.request_key<>?""", (sku, exclude_hold or "")).fetchone()[0]
        if (row is None or row["disabled"] or row["stock_status"] == "out-of-stock" or
                (row["stock_quantity"] not in (None, -1) and quantity > row["stock_quantity"] - held)):
            raise CheckoutConflict("An item in your cart is no longer available in that quantity. Please contact the shop.")


def locations(db, *, include_hidden=False):
    reg = os.environ.get("POS_CARDPOINTE_STOREFRONT_REGISTER")
    rows = db.execute("""SELECT id,name FROM locations WHERE active=1 AND
        (? OR coalesce(json_extract(settings, '$.storefront_selectable'), 1)) AND
        (? IS NULL OR id IN (SELECT location_id FROM registers WHERE id=? AND active=1))
        ORDER BY id""", (include_hidden, reg or None, reg)).fetchall()
    return [dict(r) for r in rows]


def checkout_location(db, location, *, include_hidden=False):
    choices = locations(db, include_hidden=include_hidden)
    if not choices:
        raise ValueError("No store is currently accepting website orders.")
    if location is None and len(choices)==1:
        location = choices[0]["id"]
    if str(location) not in {str(r["id"]) for r in choices}:
        raise ValueError("Choose the store for this order.")
    return int(location)


def queue(pos, status):
    with closing(pos.get_db()) as db:
        rows = db.execute("""SELECT request_key,details,created_at,status,order_id FROM storefront_requests
            WHERE status=? ORDER BY created_at DESC, request_key LIMIT 100""", (status,)).fetchall()
        return {"rows": [{**dict(row), "details": json.loads(row["details"]),
                          "stock_held": bool(db.execute("SELECT 1 FROM inventory_reservations r JOIN inventory_reservation_lines l ON l.request_key=r.request_key WHERE r.request_key=? AND r.state='reserved' LIMIT 1", ("web:" + row["request_key"],)).fetchone())} for row in rows]}


def card_holds(pos):
    with closing(pos.get_db()) as db:
        rows = db.execute("""SELECT r.request_key,r.created_at,
            (SELECT a.status FROM gateway_payment_attempts a WHERE a.checkout_key=substr(r.request_key,6)
             ORDER BY a.created_at DESC LIMIT 1) AS payment_status,
            EXISTS (SELECT 1 FROM gateway_payment_attempts a WHERE a.checkout_key=substr(r.request_key,6)
                    AND a.status<>'declined') AS unsafe_attempt
            FROM inventory_reservations r WHERE r.state='reserved' AND r.request_key LIKE 'card:%'
            AND EXISTS (SELECT 1 FROM inventory_reservation_lines l WHERE l.request_key=r.request_key)
            ORDER BY r.created_at LIMIT 100""").fetchall()
        return {"rows": [{"reference": row["request_key"][5:], "created_at": row["created_at"],
                          "payment_status": ("unresolved" if row["unsafe_attempt"] and row["payment_status"] == "declined" else row["payment_status"]) or "not started",
                          "can_release": not bool(row["unsafe_attempt"])}
                         for row in rows]}


def release_card_hold(pos, key):
    with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG):
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("card:" + key,)).fetchone()
            if not hold or hold["state"] != "reserved":
                raise ValueError("This stock hold is no longer active.")
            if db.execute("SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=? AND status<>'declined'", (key,)).fetchone():
                raise ValueError("The payment is unresolved. Reconcile it before releasing stock.")
            inventory_reservations.settle(db, "card:" + key, "release")
            pos.audit(db, "inventory_reservations", "card:" + key, "released_by_admin", "reserved", "released")
            return {"ok": True}


def review(pos, key, action, reason=""):
    user = staff.CURRENT.get()
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM storefront_requests WHERE request_key=?", (key,)).fetchone()
        if not row:
            return fail("Order request was not found.", 404)
        info=json.loads(row["details"])
        if info.get("location_id") and info["location_id"]!=user.location and not (user.admin and action in ("close","reject")):
            return fail("Select the requested store before reviewing this order.",403)
        if row["status"] != "new":
            if action == "draft" and row["status"] == "draft":
                return {"order_id":row["order_id"]}
            if action == "close" and row["status"] == "closed":
                return {"ok":True}
            return fail("This request has already been reviewed.", 409)
        if action in ("close","reject"):
            hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("web:" + key,)).fetchone()
            if hold and hold["state"] == "reserved":
                inventory_reservations.settle(db, "web:" + key, "release")
            db.execute("UPDATE storefront_requests SET status='closed' WHERE request_key=?", (key,))
            pos.audit(db, "storefront_requests", key, "closed", "new", "closed")
            if action=="reject":
                db.execute("INSERT INTO web_order_decisions VALUES('request',?,'rejected',?,?,?,NULL,?)",
                           (key,staff.actor(),reason,pos.now_iso(),info.get("location_id") or user.location))
            return {"ok":True}
        if user.location is None:
            return fail("Select the selling location before creating the POS draft.", 409)
        info = json.loads(row["details"])
        delivery = info["fulfillment"] == "delivery"
        body = {"order_type": "Website / Delivery" if delivery else "Website / Pickup",
                "customer_name": info["name"], "customer_email": info["email"],
                "sender_name": info["name"], "sender_phone": info["phone"],
                "sender_email": info["email"], "sender_address": info["billing_address"],
                "billing_address": info["billing_address"], "recipient_name": info["recipient"],
                "recipient_phone": info["recipient_phone"], "shipping_address": info["address"],
                "delivery_date": info["date"], "pickup_time": info["time"], "channel_suffix": "Web",
                "delivery_instructions": info["instructions"], "card_message": info["message"], "occasion": info.get("occasion", ""), "delivery_charge": "0",
                "items": [{"name":line["name"], "sku":line["sku"], "variant":line["variant"],
                           "recipe":line.get("recipe", ""),
                           "qty":line["quantity"], "price":f"{line['unit_cents'] / 100:.2f}"} for line in info["items"]]}
        route = {}
        if getattr(pos, "LIVE_DEMO", False) and info.get("demo"):
            body["delivery_charge"] = info["delivery_charge"]
            body["expected_total"] = f"{info['web_order_totals']['amount_cents'] / 100:.2f}"
            fields = demo_customers.order_fields(db, info["email"], info["billing_address"], info["address"])
            body["customer_id"] = fields["customer_id"]
            route["estimated_round_trip_miles"] = fields["estimated_round_trip_miles"]
        result = pos.insert_order(db, body, require_payment_type=False, **route)
        if isinstance(result, Response):
            db.rollback()
            return result
        order_id = result["entity_id"]
        if action=="accept":
            inventory_reservations.settle(db,"web:"+key,"consume")
            for item in info["items"]:
                product=db.execute(f"SELECT {pos.CATALOG_FIELDS} FROM catalog WHERE sku=?",(item["sku"],)).fetchone()
                if product:
                    pos.storefront.catalog_changed(db,product,dict(product))
            db.execute("UPDATE storefront_requests SET status='closed',order_id=? WHERE request_key=?",(order_id,key))
            db.execute("INSERT INTO web_order_decisions VALUES('request',?,'accepted',?,'',?,?,?)",
                       (key,staff.actor(),pos.now_iso(),order_id,user.location))
            pos.audit(db,"storefront_requests",key,"accepted",None,order_id)
            return {"status":"accepted","order_id":order_id}
        db.execute("UPDATE orders SET is_draft=1 WHERE entity_id=?", (order_id,))
        pos.save_version(db, order_id, staff.actor(), "website request draft")
        db.execute("UPDATE storefront_requests SET status='draft',order_id=? WHERE request_key=?", (order_id, key))
        pos.audit(db, "storefront_requests", key, "draft", None, order_id)
        return {"order_id":order_id, "order_number":result["increment_id"]}


def install(pos, storefront):
    base = "/api/admin/storefront/requests"

    def allowed():
        user = staff.CURRENT.get()
        return not pos.DEMO_MODE and user and user.admin and not user.must_change_password

    @pos.app.get("/api/admin/storefront/stock-holds")
    async def list_card_stock_holds(request: Request):
        if not allowed():
            return fail("Sign in as an administrator to review stock holds.", 403)
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(card_holds, pos)

    @pos.app.post("/api/admin/storefront/stock-holds/{key}/release")
    async def release_card_stock_hold(key: str, request: Request):
        if not allowed():
            return fail("Sign in as an administrator to review stock holds.", 403)
        if denied := await pos.guard(request):
            return denied
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
            return fail("Choose a valid payment reference.")
        try:
            return await run_in_threadpool(release_card_hold, pos, key)
        except (ValueError, OSError, sqlite3.Error) as exc:
            return fail(str(exc) if isinstance(exc, ValueError) else "The payment or stock hold is busy. Try again.", 409)

    @pos.app.post("/checkout/")
    async def submit_website_order(request: Request):
        if not storefront.public_request(request):
            return Response(status_code=404)
        if getattr(pos, "LIVE_DEMO", False):
            if __package__:
                from . import demo_checkout
            else:
                import demo_checkout
            return await demo_checkout.checkout(pos, request)
        return fail("Online orders require payment. Refresh checkout to review and pay.", 410)

    @pos.app.get(base)
    async def website_requests(status: str = "new"):
        if not allowed():
            return fail("Sign in as an administrator to review website orders.", 403)
        if status not in {"new", "draft", "closed"}:
            return fail("Choose a request status.")
        return await run_in_threadpool(queue, pos, status)

    @pos.app.post(base + "/{key}")
    async def review_website_request(key: str, request: Request):
        if not allowed():
            return fail("Sign in as an administrator to review website orders.", 403)
        body = await json_object(request)
        action = body.get("action")
        if not KEY.fullmatch(key) or action not in ("draft", "close"):
            return fail("Choose an order request and a review action.")
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(review, pos, key, action)
