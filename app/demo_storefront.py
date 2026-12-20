"""Bellflower storefront for the hourly-reset sample shop. No gateway or visitor integrations."""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import cache
import hashlib
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from jinja2 import Environment, StrictUndefined
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import inventory_reservations, order_occasions, staff, storefront_orders, storefront_pages, storefront_payments
    from .request_payloads import json_object
else:
    import inventory_reservations, order_occasions, staff, storefront_orders, storefront_pages, storefront_payments
    from request_payloads import json_object

HOST = "demo-shop.stratadevplatform.com"
# Keep the public selection independent of staff-created items in the shared demo.
FLOWERS = {
    "roses": ("DEMO-ROSE", "Garden Roses", "Soft garden roses arranged in a clear vase, ready for the table."),
    "bouquet": ("DEMO-BOUQUET", "Seasonal Bouquet", "A hand-tied mix of our freshest blooms, wrapped and tied with ribbon."),
    "plant": ("DEMO-PLANT", "Green Plant", "A leafy houseplant in a simple pot. Happiest in bright, indirect light."),
    "sympathy": ("DEMO-SYMPATHY", "Peaceful Whites", "White blooms and soft greens for a quiet gesture of sympathy."),
    "centerpiece": ("DEMO-CENTERPIECE", "Wedding Centerpiece", "A low arrangement of seasonal flowers for a wedding or dinner table."),
    "ribbon": ("DEMO-ADDON", "Satin Ribbon", "A complementary bow, hand-tied by the florist."),
}
MESSAGES = ("Thinking of you.", "Happy birthday!", "Thank you for everything.", "With deepest sympathy.", "With love.")
CONTACTS = dict(name="Demo Customer", email="customer@example.invalid", phone="803-555-0101",
                billing_address="1 Example Street, Example City, SC 00000", recipient="Sample Recipient",
                recipient_phone="803-555-0103", address="3 Example Way, Example City, SC 00000")
HEADERS = {"Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
                                     "connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"}


def writable_sample(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
                and db.execute("SELECT 1 FROM meta WHERE k='sample' AND v='1'").fetchone()
                and not db.execute("SELECT 1 FROM meta WHERE k='demo' AND v='1'").fetchone())


def products(pos, db):
    skus = [item[0] for item in FLOWERS.values()]
    placeholders = ",".join("?" for _ in skus)
    rows = {r["sku"]: r for r in db.execute(
        f"SELECT sku,price,disabled,stock_status,stock_quantity FROM catalog WHERE sku IN ({placeholders})", skus)}
    result = {}
    for slug, (sku, title, description) in FLOWERS.items():
        row = rows.get(sku)
        cents = pos.financials.cents(row["price"]) if row else None
        available = (row and not row["disabled"] and row["stock_status"] != "out-of-stock"
                     and row["stock_quantity"] != 0 and cents and cents > 0)
        result[slug] = dict(slug=slug, sku=sku, title=title, description=description, price_cents=cents,
                            availability="available" if available else "sold-out", sizes=[], order_url="",
                            addon_products=[] if slug == "ribbon" else ["ribbon"], checkout_addon=slug == "ribbon")
    return result


def today(db):
    return datetime.now(ZoneInfo(staff.location_time_zone(db, 1))).date()


@cache
def template():
    source = Path(__file__).with_name("templates") / "demo-storefront.html"
    return Environment(autoescape=True, undefined=StrictUndefined).from_string(source.read_text(encoding="utf-8"))


def page(pos, path, query=""):
    if path == "/robots.txt":
        return Response("User-agent: *\nDisallow: /\n", media_type="text/plain")
    routes = {"/": "home", "/catalog/": "catalog", "/checkout/": "checkout", "/about/": "about"}
    routes.update({f"/products/{slug}/": slug for slug in FLOWERS if slug != "ribbon"})
    if path + "/" in routes:
        return RedirectResponse(path + "/" + ("?" + query if query else ""), 307)
    if path not in routes:
        return Response(status_code=404)
    with closing(pos.get_db()) as db:
        db.execute("BEGIN")
        if not writable_sample(db):
            return Response(status_code=404)
        items = products(pos, db)
        day = today(db)
    section = routes[path]
    product = items.get(section)
    action = storefront_pages.shop_action(dict(order_url="", phone="", email=""), product, False,
                                         items.values()) if product else ""
    html = template().render(section=section, products=items, item=product, action=action,
                             today=day, last_day=day + timedelta(days=365), contacts=CONTACTS,
                             occasions=order_occasions.OCCASION_CHOICES, messages=MESSAGES,
                             price=storefront_pages.price)
    return HTMLResponse(html, headers=HEADERS)


def order_details(pos, db, raw):
    # Never copy contact, payment, note or price overrides from a public visitor.
    if raw.get("message", "") not in ("", *MESSAGES):
        raise ValueError("Choose a sample card message.")
    info = storefront_orders.contacts({**CONTACTS, **{k: raw.get(k, "") for k in
                                        ("fulfillment", "date", "time", "occasion", "message")}})
    day = today(db)
    if not day <= date.fromisoformat(info["date"]) <= day + timedelta(days=365):
        raise ValueError("Choose a date within the next year.")
    lines = storefront_orders.catalog_lines(storefront_orders.requested_items(raw),
                                            {"products": list(products(pos, db).values())})
    if not any(not line["is_addon"] for line in lines):
        raise ValueError("Add an arrangement or plant first.")
    delivery = info["fulfillment"] == "delivery"
    fee = "8.00" if delivery else "0.00"  # Sample ZIP 00000 in src/sample_data.py.
    body = {"delivery_charge": fee, "items": storefront_orders.request_items(lines)}
    priced = pos.checkout_price(body, pos.read_settings(db, location=1), db)
    return dict(info, demo_storefront=True, location_id=1, items=lines, delivery_charge=fee,
                instructions="Fictional demo order. Do not fulfill or contact the customer.",
                web_order_totals=storefront_payments.checkout_totals(pos, priced))


def checkout(pos, raw, client, submit):
    with closing(pos.get_rw() if submit else pos.get_db()) as db, db:
        db.execute("BEGIN IMMEDIATE" if submit else "BEGIN")
        # Recheck inside the transaction in case the host has replaced the database.
        if pos.DEMO_MODE or not writable_sample(db):
            return Response(status_code=404)
        info = order_details(pos, db, raw)
        totals = info["web_order_totals"]
        if not submit:
            return JSONResponse(totals)
        key = raw.get("request_key")
        if not isinstance(key, str) or not storefront_orders.KEY.fullmatch(key):
            raise ValueError("Refresh checkout and try again.")
        if type(raw.get("amount_cents")) is not int or raw["amount_cents"] != totals["amount_cents"]:
            raise ValueError("Your total changed. Refresh checkout to review it.")
        payload = json.dumps(info, sort_keys=True)
        digest = hashlib.sha256(payload.encode()).hexdigest()
        saved = db.execute("SELECT digest FROM storefront_requests WHERE request_key=?", (key,)).fetchone()
        if saved and saved[0] != digest:
            return storefront_orders.fail("This reference is already in use. Check Web Orders before retrying.", 409)
        if not saved:
            client_hash = storefront_payments.checkout_client(pos, client)
            since = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
            if db.execute("SELECT count(*) FROM storefront_requests WHERE client_hash=? AND created_at>=?",
                          (client_hash, since)).fetchone()[0] >= 10:
                return storefront_orders.fail("Please wait a few minutes before sending more demo orders.", 429)
            inventory_reservations.reserve(db, "web:" + key, {i["sku"]: i["quantity"] for i in info["items"]})
            db.execute("""INSERT INTO storefront_requests(request_key,digest,client_hash,created_at,details)
                          VALUES (?,?,?,?,?)""", (key, digest, client_hash, pos.now_iso(), payload))
        return JSONResponse({"reference": key[:12].upper(), "amount_cents": totals["amount_cents"]})


async def respond(pos, request):
    """Only these public paths exist on the writable demo, even if a visitor enables another website."""
    path = request.url.path
    try:
        if request.method in {"GET", "HEAD"}:
            return await run_in_threadpool(page, pos, path, request.url.query)
        if request.method == "POST" and path in ("/checkout/demo/estimate", "/checkout/demo/order"):
            raw = await json_object(request)
            client = request.client.host if request.client else None
            return await run_in_threadpool(checkout, pos, raw, client, path.endswith("/order"))
        return Response(status_code=404)
    except HTTPException as exc:
        return storefront_orders.fail(exc.detail, exc.status_code)
    except ValueError as exc:
        return storefront_orders.fail(exc)
    except sqlite3.Error:
        return storefront_orders.fail("The demo shop is restarting. Please try again shortly.", 503)
