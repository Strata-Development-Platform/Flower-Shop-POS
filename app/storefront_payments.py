"""Public checkout, using a dedicated selling identity and native ledger.
Approved payments wait for staff review before posting.
Never persist a payment token, card number or raw processor response.
"""
from contextlib import closing
from datetime import date,datetime,timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import sys
from zoneinfo import ZoneInfo
from fastapi import Request
from fastapi.responses import JSONResponse,Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import storefront_schedule, storefront_marketing
    from . import staff, gateway_attempts, cardpointe_execution, web_orders, storefront_orders, order_pricing, inventory_reservations, address_suggestions, web_order_products
    from .request_payloads import json_object
    from .cardpointe import GatewayUncertain, validate_billing
else:
    import storefront_schedule, storefront_marketing
    import staff, gateway_attempts, cardpointe_execution, web_orders, storefront_orders, order_pricing, inventory_reservations, address_suggestions, web_order_products
    from request_payloads import json_object
    from cardpointe import GatewayUncertain, validate_billing

SCHEMA="""CREATE TABLE IF NOT EXISTS storefront_payment_sessions (
    request_key TEXT PRIMARY KEY, secret_hash TEXT NOT NULL, client_hash TEXT NOT NULL,
    created INTEGER NOT NULL, expires INTEGER NOT NULL, actor INTEGER NOT NULL,
    location_id INTEGER NOT NULL, register_id INTEGER NOT NULL, digest TEXT NOT NULL,
    checkout TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents>0)
)"""
SUBMIT_LIMIT_SCHEMA="""CREATE TABLE IF NOT EXISTS storefront_payment_submit_limits (
    request_key TEXT NOT NULL, window INTEGER NOT NULL, attempts INTEGER NOT NULL,
    PRIMARY KEY (request_key,window)
)"""

class SubmitRateLimited(Exception):
    pass

def migrate(db):
    db.execute(SCHEMA)
    storefront_marketing.migrate(db)
    db.execute(web_orders.SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS web_decisions_by_order ON web_order_decisions(order_id)")
    web_order_products.migrate(db)
    # All sessions issued before sandbox support were production quotes.
    if "environment" not in {r[1] for r in db.execute("PRAGMA table_info(storefront_payment_sessions)")}:
        db.execute("""ALTER TABLE storefront_payment_sessions ADD COLUMN environment TEXT
            NOT NULL DEFAULT 'production' CHECK(environment IN ('production','uat'))""")
    columns = {r[1] for r in db.execute("PRAGMA table_info(storefront_payment_sessions)")}
    for name in ("gateway_site", "gateway_merchant"):
        if name not in columns:
            db.execute(f"ALTER TABLE storefront_payment_sessions ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
    if __package__:
        from . import stripe_storefront_test
    else:
        import stripe_storefront_test
    db.execute(stripe_storefront_test.SCHEMA)
    db.execute(SUBMIT_LIMIT_SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS storefront_payment_client ON storefront_payment_sessions(client_hash,created)")

def response(data,status=200):
    return JSONResponse(data,status,headers={"Cache-Control":"no-store"})

def fail(message,status=409):
    return response({"error":message},status)

def environment(pos):
    return "uat" if getattr(pos,"cardpointe_sandbox_ledger_enabled",lambda:False)() else "production"

def sandbox_credentials(pos):
    credentials=pos.cardpointe_settings.read(pos.CARDPOINTE_CONFIG,"uat")
    if not credentials or not re.fullmatch(r"[A-Za-z0-9-]+-uat",credentials["site"],re.I):
        raise ValueError("Sandbox credentials unavailable.")
    return credentials

def payment_identity(pos, mode=None):
    mode = mode or environment(pos)
    state = sandbox_credentials(pos) if mode == "uat" else pos.cardpointe_storefront_activation_status()
    site, merchant = state.get("site"), state.get("merchant_id")
    if (not isinstance(site, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,63}", site)
            or site.lower().endswith("-uat") != (mode == "uat")
            or not isinstance(merchant, str) or not re.fullmatch(r"[0-9]{1,32}", merchant)):
        raise ValueError("Online payment identity is unavailable.")
    return {"site": site.lower(), "merchant_id": merchant}


def payment_site(pos):
    return payment_identity(pos)["site"]

def enabled(pos):
    if pos.DEMO_MODE:
        return False
    if environment(pos)=="uat":
        try:
            sandbox_credentials(pos)
            return True
        except (ValueError,OSError,KeyError):
            return False
    return getattr(pos, "cardpointe_storefront_enabled", lambda: False)()


def billing_details(raw, *, required):
    """Use the sender's structured billing fields; never infer from delivery."""
    fields = {"address": "street", "address2": "unit", "city": "city",
              "region": "state", "postal": "postal", "country": "country"}
    if not required and not any("billing_" + field in raw for field in fields.values()):
        # Older sandbox fixtures and quotes may predate structured billing.
        return None
    name = raw.get("name", "")
    if not isinstance(name, str) or (name and not name.isprintable()) or len(name.strip()) > 120:
        raise ValueError("Enter a valid cardholder name.")
    # CardPointe's display-name field is limited to 30 characters. Keep the
    # complete sender name on the order; never truncate address or AVS fields.
    billing = {"name": name.strip()[:30]}
    for key, field in fields.items():
        value = raw.get("billing_" + field, "")
        if not isinstance(value, str) or (value and not value.isprintable()):
            raise ValueError("Enter valid cardholder billing details.")
        billing[key] = value.strip()
    country = billing["country"].upper()
    billing["country"] = {"": "US", "USA": "US", "UNITED STATES": "US",
                          "UNITED STATES OF AMERICA": "US", "U.S.": "US", "U.S.A.": "US"}.get(country, country)
    billing["postal"] = re.sub(r"[ -]", "", billing["postal"]).upper()
    return validate_billing(billing)

def operator(db, location=None, *, include_hidden=False):
    loc = storefront_orders.checkout_location(db, location, include_hidden=include_hidden)
    if not os.environ.get("POS_CARDPOINTE_STOREFRONT_STAFF"):
        # An inactive attribution record cannot sign in. Never impersonate a cashier.
        username = "__storefront_system__"
        db.execute("""INSERT OR IGNORE INTO staff_accounts
            (username,name,password_hash,active,must_change_password)
            VALUES (?,'Website','!storefront',0,0)""",(username,))
        identity=db.execute("""SELECT id FROM staff_accounts WHERE username=? AND active=0
            AND password_hash='!storefront' AND company_role IS NULL""",(username,)).fetchone()
        if not identity:
            raise ValueError("Website selling identity needs administrator review.")
        reg=os.environ.get("POS_CARDPOINTE_STOREFRONT_REGISTER")
        if not reg:
            db.execute("INSERT OR IGNORE INTO registers(location_id,name) VALUES (?,'Website')",(loc,))
        register=db.execute("""SELECT id FROM registers WHERE location_id=? AND active=1
            AND CASE WHEN ? IS NULL THEN name='Website' ELSE id=CAST(? AS INTEGER) END""",
            (loc,reg or None,reg)).fetchone()
        if not register:
            raise ValueError("Website register unavailable.")
        return staff.Staff(identity[0],username,"Website",None,loc,register[0],False,{loc:{"sell"}})
    # Preserve existing installations with explicitly assigned selling identities.
    try:
        sid=int(os.environ.get("POS_CARDPOINTE_STOREFRONT_STAFF","0"))
        reg=int(os.environ.get("POS_CARDPOINTE_STOREFRONT_REGISTER") or staff.default_register(db,loc) or 0)
    except ValueError:
        raise ValueError("Online payment register unavailable.") from None
    row=db.execute("""SELECT a.id,a.username,a.name,a.company_role,a.must_change_password,r.location_id
        FROM staff_accounts a JOIN registers r ON r.id=? JOIN locations l ON l.id=r.location_id
        WHERE a.id=? AND a.active=1 AND r.active=1 AND l.active=1""",(reg,sid)).fetchone()
    if not row or row["location_id"]!=loc or row["company_role"] is not None or row["must_change_password"]:
        raise ValueError("Online payment selling identity unavailable.")
    loc=row["location_id"]
    grants=set()
    for grant in db.execute("SELECT grant_name FROM staff_locations WHERE staff_id=? AND location_id=?",(sid,loc)):
        grants.update(staff.ROLE_PERMISSIONS.get(grant[0],{grant[0]}))
    if "sell" not in grants:
        raise ValueError("Online payment selling permission unavailable.")
    # Only the minimum selling capability is available to the public adapter.
    return staff.Staff(sid,row["username"],row["name"],None,loc,reg,False,{loc:{"sell"}})

def published_cart(pos, db, raw):
    row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    if not row or not row["published"] or not pos.storefront.live_enabled(db):
        raise ValueError("Online ordering is unavailable.")
    items = storefront_orders.catalog_lines(storefront_orders.requested_items(raw), json.loads(row["published"]))
    storefront_orders.validate_stock(db, items)
    return [{"name": item["name"], "sku": item["sku"], "variant": item["variant"],
             "recipe": web_order_products.catalog_recipe(db, item["sku"]),
             "photo": item["photo"], "is_addon": item["is_addon"], "product_slug": item["product_slug"],
             "qty": item["quantity"], "price": f'{item["unit_cents"] // 100}.{item["unit_cents"] % 100:02d}'}
            for item in items]


def fulfillment_body(address, route_token=None):
    if not address:
        return {"order_type": "Website / Pickup", "delivery_charge": "0"}
    return {"order_type": "Website / Delivery", "shipping_address": address,
            "delivery_route_quote": route_token}


def price_checkout(pos, db, body, settings, location):
    if body["order_type"] == "Website / Delivery":
        if pos.delivery_routing.storefront_wire_enabled(settings):
            policy = pos.delivery_routing.storefront_wire_quote(body, settings, pos.SECRET, location=location)
            body["storefront_delivery_policy"] = policy
            body["delivery_charge"] = policy["delivery_charge"]
            body["wire_out_fee"] = policy["wire_fee"]
            body.pop("delivery_route_quote", None)
            if policy["wire_out"]:
                body["order_type"] = "Website / Wire Out"
                body["channel_suffix"] = "Web-Wire Out"
        elif pos.delivery_routing.enabled(settings):
            route = pos.delivery_routing.checkout_quote(body, settings, pos.SECRET, location=location)
            if not route or route["requires_override"] or route["charge"] is None:
                raise ValueError("Please call the shop to confirm delivery to this address.")
            body["delivery_charge"] = route["charge"]
            if route.get("price_zip"):
                body["paid_delivery_zip"] = route["price_zip"]
        else:
            body["delivery_charge"] = settings.get("delivery_default", "0")
            body.pop("delivery_route_quote", None)
    priced = pos.checkout_price(body, settings, db)
    body["payment"] = {"method": "credit_card", "amount": str(priced.before_credit_fee)}
    return pos.checkout_price(body, settings, db, require_payment_type=True)


def checkout_totals(pos, priced):
    cents = pos.financials.cents
    totals = {"subtotal_cents": cents(priced.subtotal), "delivery_cents": cents(priced.delivery),
            "fee_cents": cents(priced.credit_fee), "tax_cents": cents(priced.tax),
            "amount_cents": cents(priced.total)}
    if priced.wire_fee:
        totals["wire_fee_cents"] = cents(priced.wire_fee)
    return totals


def server_checkout(pos,db,raw,u,key,route_token=None):
    details=storefront_orders.contacts(raw)
    today=datetime.now(ZoneInfo(staff.location_time_zone(db,u.location))).date()
    if not today<=date.fromisoformat(details["date"])<=today+timedelta(days=365):
        raise ValueError("Choose a fulfillment date within the next year.")

    address = details["address"] if details["fulfillment"] == "delivery" else None
    body={**fulfillment_body(address, route_token), "request_key":key,"channel_suffix":"Web",
        "customer_name":details["name"],"customer_email":details["email"],"sender_name":details["name"],
        "sender_phone":details["phone"],"sender_email":details["email"],"sender_address":details["billing_address"],
        "billing_address":details["billing_address"],"delivery_date":details["date"],"pickup_time":details["time"],
        "card_message":details["message"],"delivery_instructions":details["instructions"],"occasion":details["occasion"],
        "items":published_cart(pos, db, raw)}
    if address:
        body.update(recipient_name=details["recipient"], recipient_phone=details["recipient_phone"])
    billing = billing_details(raw, required=environment(pos) == "production")
    if billing is not None:
        body["gateway_billing"] = billing
    # Keep the authorization context stable if the shop later changes its default.
    body["designer"] = pos.order_designers.checkout_name(db, body)
    settings=pos.read_settings(db,location=u.location)
    priced=price_checkout(pos,db,body,settings,u.location)
    if body.get("storefront_delivery_policy", {}).get("wire_out"):
        fields = pos.wire_out.normalize_address(raw.get("recipient_fields"))
        if pos.wire_out.comparison_address(pos.wire_out.address_label(fields)) != pos.wire_out.comparison_address(address):
            raise ValueError("Review the recipient address before placing this order.")
        country = fields["country"].casefold()
        if country not in {"", "us", "usa", "united states", "united states of america"} or not re.fullmatch(r"[A-Z]{2}", fields["state"].upper()) or not re.fullmatch(r"[0-9]{5}(?:-[0-9]{4})?", fields["postal"]):
            raise ValueError("Enter a valid US recipient address for partner florist delivery.")
        if len(details["recipient"].split()) < 2 or len(pos.wire_out.phone_number(details["recipient_phone"])) != 10:
            raise ValueError("Enter the recipient's first and last name and a 10-digit phone number.")
        body["storefront_wire_out"] = {
            "provider": "fsn", "environment": "development" if environment(pos) == "uat" else "production",
            "routing": "auto", "florist_id": None, "florist_name": None,
            "address": json.dumps(fields, sort_keys=True), "phone": details["recipient_phone"],
        }
    total=pos.financials.cents(priced.total)
    if not 0<total<=250000 or priced.payment_total!=priced.total:
        raise ValueError("Contact the shop to arrange payment for this order.")
    body["expected_total"]=body["expected_payment_total"]=str(priced.total)
    totals=checkout_totals(pos, priced)
    storefront_schedule.record(db, u.location, body, raw)
    body["web_order_totals"]=totals
    return body,totals


def quote_matches_catalog(pos, db, body, *, exclude_hold=None):
    """Check a new authorization against current published products, not client data."""
    row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    if not row or not row["published"] or not pos.storefront.live_enabled(db):
        return False
    published = json.loads(row["published"])
    products = {item["sku"]: item for item in published["products"] if item.get("sku")}
    for line in body.get("items", []):
        product = products.get(line.get("sku"))
        if not product or not storefront_orders.online_orderable(product):
            return False
        variant = line.get("variant") or ""
        cents = pos.financials.cents(line.get("price"))
        if variant:
            if not any(size["name"] == variant and pos.financials.cents(size["price"]) == cents for size in product["sizes"]):
                return False
        elif product["price_cents"] != cents:
            return False
    if not body.get("items"):
        return False
    try:
        storefront_orders.validate_stock(db, [{"sku": line["sku"], "quantity": int(line["qty"])} for line in body["items"]], exclude_hold=exclude_hold)
    except (KeyError, ValueError, TypeError):
        return False
    return True

def checkout_client(pos, client):
    return hashlib.sha256(pos.SECRET + str(client or "unknown").encode()).hexdigest()


def limit_checkout_lookup(pos, scope, client_hash, now, *, per_client=6, per_bucket=6):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        reserve_submit(db, scope + ":" + client_hash, now, limit=per_client)
        reserve_submit(db, scope + ":global:" + str(int(client_hash[:2], 16) % 8), now, limit=per_bucket)


def delivery_route(pos, address, settings, location, client_hash, now, fields=None):
    routing = pos.delivery_routing
    policy = routing.storefront_wire_enabled(settings)
    if not routing.enabled(settings) and not policy:
        raise ValueError("Please call the shop to confirm delivery to this address.")
    try:
        origin = routing.shop_address(settings)
        full, destination = routing.quote_addresses(address, fields)
        prices = routing.storefront_wire_terms(settings, full) if policy else routing.prices_for(settings, full)
        limit_checkout_lookup(pos, "route", client_hash, now)
        distances = routing.driving_distances(pos.google_api_key("routes"), origin, destination)
    except (routing.RouteError, ValueError, OSError):
        raise ValueError("We couldn’t verify delivery. Check the recipient’s address or call the shop.") from None
    if not policy and routing.estimate(prices, *distances)["requires_override"]:
        raise ValueError("This address is outside the online delivery area. Choose pickup or call the shop.")
    return routing.make_quote(pos.SECRET, prices, origin, full, distances, location=location)


def estimate_checkout(pos, raw, client):
    method = raw.get("fulfillment")
    if method not in ("pickup", "delivery"):
        raise ValueError("Choose pickup or delivery.")
    address = (storefront_orders.read_text(raw, "address", 500, "the delivery address", required=True)
               if method == "delivery" else None)
    with closing(pos.get_db()) as db:
        items = published_cart(pos, db, raw)
        location = storefront_orders.checkout_location(db, raw.get("location_id"))
        settings = pos.read_settings(db, location=location)
    token = (delivery_route(pos, address, settings, location, checkout_client(pos, client), int(time.time()),
                            raw.get("recipient_fields"))
             if address and (pos.delivery_routing.enabled(settings) or pos.delivery_routing.storefront_wire_enabled(settings)) else None)
    body = {**fulfillment_body(address, token), "items": items, "channel_suffix": "Web"}
    with closing(pos.get_db()) as db:
        totals = checkout_totals(pos, price_checkout(pos, db, body, settings, location))
    if body.get("storefront_delivery_policy", {}).get("wire_out"):
        totals.update(wire_out=True, wire_fee_cents=totals.get("wire_fee_cents", 0))
    if token:
        totals["delivery_route_quote"] = token
    return totals


def create_quote(pos,raw,client):
    if not enabled(pos):
        return fail("Online payment is not available.",403)
    if not isinstance(raw,dict):
        return fail("Review the checkout details.",400)
    key=secrets.token_hex(16)
    secret=secrets.token_urlsafe(32)
    now=int(time.time())
    client_hash = checkout_client(pos, client)
    route_token = None
    if raw.get("fulfillment") == "delivery":
        details = storefront_orders.contacts(raw)
        with closing(pos.get_db()) as db:
            location = storefront_orders.checkout_location(db, raw.get("location_id"))
            settings = pos.read_settings(db, location=location)
        candidate = raw.get("delivery_route_quote")
        if isinstance(candidate, str):
            try:
                if pos.delivery_routing.storefront_wire_enabled(settings):
                    pos.delivery_routing.storefront_wire_quote(
                        fulfillment_body(details["address"], candidate), settings, pos.SECRET, location=location)
                    route_token = candidate
                else:
                    route = pos.delivery_routing.checkout_quote(
                        fulfillment_body(details["address"], candidate), settings, pos.SECRET, location=location)
                    if route and route["charge"] is not None and not route["requires_override"]:
                        route_token = candidate
            except ValueError:
                # A stale estimate can be recalculated before payment.
                pass
        if route_token is None and (pos.delivery_routing.enabled(settings) or pos.delivery_routing.storefront_wire_enabled(settings)):
            try:
                route_token = delivery_route(pos, details["address"], settings, location, client_hash, now,
                                             raw.get("recipient_fields"))
            except SubmitRateLimited:
                return fail("Too many delivery estimates. Please contact the shop.", 429)
    with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG), closing(pos.get_rw()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        if not enabled(pos):
            return fail("Online payment is not available.",403)
        mode=environment(pos)
        identity=payment_identity(pos,mode)
        # Bound quote creation and global authorization exposure. No automatic retry.
        if db.execute("SELECT count(*) FROM storefront_payment_sessions WHERE client_hash=? AND created>?",
                      (client_hash,now-900)).fetchone()[0]>=4 or db.execute(
                "SELECT count(*) FROM storefront_payment_sessions WHERE created>?",(now-900,)).fetchone()[0]>=40:
            return fail("Online payment temporarily unavailable. Contact the shop.",429)
        u=operator(db,raw.get("location_id"))
        body,totals=server_checkout(pos,db,raw,u,key,route_token)
        web_order_products.retain_photos(db,body)
        if mode=="uat":
            body["delivery_instructions"]="SANDBOX TEST - DO NOT FULFILL. "+body.get("delivery_instructions","")
        frozen=json.dumps(body,sort_keys=True,separators=(",",":"))
        digest=hashlib.sha256(frozen.encode()).hexdigest()
        db.execute("""INSERT INTO storefront_payment_sessions
                   (request_key,secret_hash,client_hash,created,expires,actor,location_id,register_id,
                    digest,checkout,amount_cents,environment,gateway_site,gateway_merchant) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (key,hashlib.sha256(secret.encode()).hexdigest(),client_hash,now,now+900,
                    u.id,u.location,u.register,digest,frozen,totals["amount_cents"],mode,identity["site"],identity["merchant_id"]))
        if mode == "production" and not body.get("storefront_wire_out"):
            storefront_marketing.capture(db, raw, key, u.location, now)
        return response({"request_key":key,"secret":secret,"expires":now+900,"sandbox":mode=="uat",
                         "site":identity["site"],**totals, **({"wire_out": True, "wire_fee_cents": totals.get("wire_fee_cents", 0)} if body.get("storefront_wire_out") else {})})

def session(db,key,secret):
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{32}",key) or not isinstance(secret,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}",secret):
        raise LookupError
    row=db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?",(key,)).fetchone()
    if not row or not hmac.compare_digest(row["secret_hash"],hashlib.sha256(secret.encode()).hexdigest()):
        raise LookupError
    if not hmac.compare_digest(row["digest"],hashlib.sha256(row["checkout"].encode()).hexdigest()):
        raise ValueError("Checkout evidence changed.")
    return dict(row)

def existing(db,row):
    ids=db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=?",(row["request_key"],)).fetchall()
    if len(ids)>1:
        raise ValueError("Ambiguous checkout evidence.")
    attempt=gateway_attempts.get(db,ids[0][0]) if ids else None
    if attempt and (attempt["environment"],attempt["provider"],attempt["actor"],attempt["amount_cents"])!=(
            row["environment"],"cardpointe",str(row["actor"]),row["amount_cents"]):
        raise ValueError("Payment evidence does not match this quote.")
    return attempt

def reserve_submit(db,key,now,*,limit=6):
    """Bound repeated public submission/inquiry calls across application processes."""
    if not db.in_transaction:
        raise ValueError("A transaction is required for the payment limit.")
    window=now//900
    db.execute("DELETE FROM storefront_payment_submit_limits WHERE window<?",(window-1,))
    previous=db.execute("SELECT attempts FROM storefront_payment_submit_limits WHERE request_key=? AND window=?",
                        (key,window)).fetchone()
    if previous and previous[0]>=limit:
        raise SubmitRateLimited
    db.execute("""INSERT INTO storefront_payment_submit_limits(request_key,window,attempts) VALUES(?,?,1)
        ON CONFLICT(request_key,window) DO UPDATE SET attempts=attempts+1""",(key,window))

def posted_confirmation(db,row,attempt):
    """Return only verified order/payment evidence for the holder of the session secret."""
    ledger=attempt.get("ledger_key")
    if attempt["status"]!="posted" or not isinstance(ledger,str) or not re.fullmatch(r"payments:[1-9][0-9]{0,17}",ledger):
        raise ValueError("Posted payment linkage unavailable.")
    checkout=db.execute("""SELECT staff_id,location_id,register_id,response FROM checkout_requests
        WHERE request_key=?""",(row["request_key"],)).fetchone()
    if not checkout or tuple(checkout[:3])!=(row["actor"],row["location_id"],row["register_id"]):
        raise ValueError("Checkout record unavailable.")
    result=json.loads(checkout["response"])
    if not isinstance(result,dict) or type(result.get("entity_id")) is not int or result["entity_id"]<=0:
        raise ValueError("Checkout record unavailable.")
    number=result.get("increment_id")
    if not isinstance(number,str) or not number or len(number)>128:
        raise ValueError("Order reference unavailable.")
    payment=db.execute("""SELECT p.entity_id,p.method,p.amount,p.paid_at,p.collection_location_id,p.register_id,o.increment_id
        FROM payments p JOIN orders o ON o.entity_id=p.entity_id WHERE p.id=?""",(int(ledger[9:]),)).fetchone()
    if not payment:
        raise ValueError("Payment record unavailable.")
    try:
        amount=Decimal(str(payment["amount"]))*100
        if not amount.is_finite():
            raise ValueError("Payment amount unavailable.")
    except InvalidOperation:
        raise ValueError("Payment amount unavailable.") from None
    if (payment["entity_id"],payment["method"],payment["collection_location_id"],payment["register_id"],payment["increment_id"])!=(
        result["entity_id"],"credit_card",row["location_id"],row["register_id"],number) or amount!=row["amount_cents"]:
        raise ValueError("Payment record does not match checkout.")
    return {"order_number":number,"amount_cents":row["amount_cents"],"payment_method":"credit_card"}

def read_status(pos,key,secret):
    release_decline=False
    with closing(pos.get_db()) as db:
        row=session(db,key,secret)
        attempt=existing(db,row)
        status=attempt["status"] if attempt else ("expired" if row["expires"]<int(time.time()) else "ready")
        data={"request_key":key,"sandbox":row["environment"]=="uat","status":status,"amount_cents":row["amount_cents"]}
        if status=="approved":
            data.update(status=web_orders.public_state(db,attempt),reference=key[:12].upper())
        if status=="posted":
            data["reference"]=key[:12].upper()
            data["confirmation"]=posted_confirmation(db,row,attempt)
        if status=="declined" and row["environment"]=="production":
            release_decline=getattr(pos,"cardpointe_storefront_decline_verified",lambda *args,**kwargs:False)(
                db,attempt["id"],checkout_key=key)
    if release_decline:
        release_unstarted_stock(pos,key)
    return response(data)


def receipt_details(pos, db, row):
    """Build a customer receipt from the original authorized quote, never the live cart."""
    attempt = existing(db, row)
    if not attempt or attempt["status"] not in ("approved", "posted"):
        raise LookupError
    if attempt["status"] == "posted":
        confirmation = posted_confirmation(db, row, attempt)
        state, number = "posted", confirmation["order_number"]
    else:
        state, number = web_orders.public_state(db, attempt), None
    if state not in ("awaiting_acceptance", "posted"):
        raise LookupError
    body = json.loads(row["checkout"])
    totals = body["web_order_totals"]
    keys = ("subtotal_cents", "delivery_cents", "fee_cents", "tax_cents") + (("wire_fee_cents",) if "wire_fee_cents" in totals else ()) + ("amount_cents",)
    if any(type(totals.get(k)) is not int or totals[k] < 0 for k in keys):
        raise ValueError("Receipt totals unavailable.")
    if sum(totals[k] for k in keys[:-1]) != totals["amount_cents"] or totals["amount_cents"] != row["amount_cents"]:
        raise ValueError("Receipt totals do not match the payment.")
    items = []
    for line in body["items"]:
        quantity = int(line["qty"])
        unit = pos.financials.cents(Decimal(line["price"]))
        if quantity <= 0 or unit < 0:
            raise ValueError("Receipt item unavailable.")
        items.append({"name": line["name"], "variant": line.get("variant") or "",
                      "quantity": quantity, "unit_cents": unit, "total_cents": unit * quantity})
    if sum(line["total_cents"] for line in items) != totals["subtotal_cents"]:
        raise ValueError("Receipt item totals do not match the payment.")
    settings = pos.read_settings(db, location=row["location_id"])
    location = db.execute("SELECT name FROM locations WHERE id=?", (row["location_id"],)).fetchone()
    sandbox = row["environment"] == "uat"
    card = gateway_attempts.card_display.attempt_label(db, attempt["id"])
    return {**({"card_label": card} if card else {}), "reference": row["request_key"][:12].upper(), "order_number": number,
            "status": state, "sandbox": sandbox, "shop": settings.get("shop_name") or "Flower shop",
            "location": location[0] if location else "",
            "shop_phone": settings.get("shop_phone") or "",
            "shop_address": "\n".join(filter(None, (settings.get("shop_addr1"), settings.get("shop_addr2")))),
            "ordered": datetime.fromtimestamp(row["created"], ZoneInfo(staff.location_time_zone(db, row["location_id"]))).isoformat(timespec="minutes"),
            "name": body["customer_name"], "email": body["customer_email"], "phone": body.get("sender_phone") or "",
            "fulfillment": "delivery" if body["order_type"] in ("Website / Delivery", "Website / Wire Out") else "pickup",
            "wire_out": bool(body.get("storefront_wire_out")),
            "acknowledgments": body.get("acknowledgments"),
            "date": body["delivery_date"], "time": body.get("pickup_time") or "",
            "recipient": body.get("recipient_name") or "", "recipient_phone": body.get("recipient_phone") or "",
            "address": body.get("shipping_address") or "", "message": body.get("card_message") or "",
            "instructions": body.get("delivery_instructions") or "", "occasion": body.get("occasion") or "", "items": items,
            **{k: totals[k] for k in keys}}


def receipt_text(receipt):
    def money(cents):
        return f"${cents / 100:,.2f}"
    rows = [receipt["shop"], "Website order confirmation", "Reference: " + receipt["reference"]]
    if receipt["sandbox"]:
        rows.append("SANDBOX TEST ONLY — no real payment collected.")
    if receipt["order_number"]:
        rows.append("Order: " + receipt["order_number"])
    rows.append("Payment approved; awaiting shop acceptance." if receipt["status"] == "awaiting_acceptance"
                else "Original payment recorded; subsequent adjustments are not reflected here.")
    if receipt.get("card_label"):
        rows.append(receipt["card_label"])
    rows.extend(("Order placed: " + receipt["ordered"], "Store: " + receipt["location"],
                 "Customer: " + receipt["name"], "Email: " + receipt["email"], "Phone: " + receipt["phone"],
                 receipt["fulfillment"].title() + ": " + receipt["date"] + " " + receipt["time"]))
    if receipt["fulfillment"] == "delivery":
        rows.extend(("Recipient: " + receipt["recipient"], "Recipient phone: " + receipt["recipient_phone"],
                     "Delivery address: " + receipt["address"]))
    else:
        rows.append("Pickup address: " + receipt["shop_address"])
    if receipt["occasion"]:
        rows.append("Occasion: " + receipt["occasion"])
    if receipt["message"]:
        rows.append("Card message: " + receipt["message"])
    if receipt["instructions"]:
        rows.append("Instructions: " + receipt["instructions"])
    if receipt.get("wire_out"):
        rows.append("Delivery arranged through a partner florist, subject to shop acceptance.")
    rows.append("")
    for item in receipt["items"]:
        label = item["name"] + (" — " + item["variant"] if item["variant"] else "")
        rows.append(f'{item["quantity"]} × {label} @ {money(item["unit_cents"])} = {money(item["total_cents"])}')
    for label, key in (("Subtotal", "subtotal_cents"), ("Delivery", "delivery_cents"),
                       ("Wire-Out service fee", "wire_fee_cents"), ("Card fee", "fee_cents"), ("Tax", "tax_cents"), ("Original card payment", "amount_cents")):
        if key in receipt:
            rows.append(label + ": " + money(receipt[key]))
    if receipt.get("acknowledgments"):
        saved = receipt["acknowledgments"]
        rows.extend(["", "Order acknowledgments · " + saved["accepted_at"], *saved["policies"].values()])
    rows.extend(("", "Questions? Contact the shop: " + receipt["shop_phone"],
                 "Thank you for your order!"))
    return "\n".join(rows)


def get_receipt(pos, key, secret, *, email=False, client=None):
    # Separate receipt limits cannot consume payment recovery allowances.
    with closing(pos.get_db()) as db:
        row = session(db, key, secret)
        receipt = receipt_details(pos, db, row)
    if not email:
        return response(receipt)
    now = int(time.time())
    limit_checkout_lookup(pos, "receipt-mail", checkout_client(pos, client), now, per_client=4, per_bucket=12)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        reserve_submit(db, "receipt-mail:" + key, now, limit=1)
    if __package__:
        from . import storefront_visitors
    else:
        import storefront_visitors
    # The sender cannot supply or override the original customer address.
    try:
        storefront_visitors.send(pos, receipt["email"], "website order confirmation", receipt_text(receipt))
    except (ValueError, OSError, sqlite3.Error, storefront_visitors.smtplib.SMTPException,
            storefront_visitors.smtp_relay.RelayError):
        return fail("Receipt email could not be sent. Print your receipt or contact the shop.", 503)
    return response({"ok": True})


def release_unstarted_stock(pos, key):
    """Never release a hold when an authorization may have been sent."""
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        possible = db.execute("SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=? AND status<>'declined'", (key,)).fetchone()
        hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("card:" + key,)).fetchone()
        if not possible and hold and hold["state"] == "reserved":
            inventory_reservations.settle(db, "card:" + key, "release")

async def submit(pos,request,key,secret,token,expiry):
    try:
        with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG):
            with closing(pos.get_rw()) as db,db:
                db.execute("BEGIN IMMEDIATE")
                row=session(db,key,secret)
                mode=row["environment"]
                attempt=existing(db,row)
                recovery=False
                if mode=="production" and attempt:
                    allowed=getattr(pos,"cardpointe_storefront_attempt_allowed",lambda *args,**kwargs:False)
                    if not allowed(db,attempt["id"],checkout_key=key):
                        return fail("The original payment needs shop review.",403)
                    recovery=token is None and expiry is None
                if not enabled(pos) and not recovery:
                    return fail("Online payment is not available.",403)
                if mode!=environment(pos) and not recovery:
                    return fail("Payment mode changed. Reload checkout before paying.")
                if not attempt:
                    identity=payment_identity(pos,mode)
                    if (row.get("gateway_site"),row.get("gateway_merchant"))!=(identity["site"],identity["merchant_id"]):
                        return fail("Payment configuration changed. Reload checkout and review a new quote.")
                body=json.loads(row["checkout"])
                billing=body.get("gateway_billing")
                if not attempt and token and (mode=="production" or billing is not None):
                    billing=validate_billing(billing)
                u=operator(db,row["location_id"],include_hidden=bool(attempt))
                if (u.id,u.location,u.register)!=(row["actor"],row["location_id"],row["register_id"]):
                    raise ValueError("Online checkout configuration changed.")
                reserve_submit(db,key,int(time.time()))
                if not attempt and row["expires"]<int(time.time()):
                    return fail("The quote expired. Review a new order.")
                if not attempt and token and not quote_matches_catalog(pos, db, body, exclude_hold="card:" + key):
                    return fail("An item or price changed. Review your cart and request a new quote.",409)
                # Sandbox orders never reserve or consume sellable stock.
                if not attempt and token and "delivery_date" in body:
                    try:
                        storefront_schedule.recheck(db, u.location, body)
                    except ValueError as exc:
                        # No attempt or hold exists. Invalidate this unsubmitted quote before releasing the browser.
                        db.execute("UPDATE storefront_payment_sessions SET expires=0 WHERE request_key=?", (key,))
                        return response({"error":str(exc), "schedule_changed":True, "request_key":key},409)
                if mode=="production" and not attempt and token and not body.get("storefront_wire_out"):
                    requested = {}
                    for line in body["items"]:
                        requested[line["sku"]] = requested.get(line["sku"], 0) + int(line["qty"])
                    if inventory_reservations.reserve(db, "card:" + key, requested) != 'reserved':
                        return fail("The stock hold is closed. Review a new quote.",409)
            if not attempt and row["expires"]<int(time.time()):
                return fail("The quote expired. Review a new order.")
            gateway=pos.cardpointe.CardPointe(**sandbox_credentials(pos)) if mode=="uat" else pos.production_gateway()
            if attempt and attempt["merchant"]!=gateway.merchant_id:
                raise ValueError("Merchant identity changed.")
            if attempt and attempt["status"] in ("sending","uncertain","review"):
                with closing(pos.get_rw()) as db:
                    attempt=gateway_attempts.recover_interrupted_sender(db,attempt["id"])
                    attempt=cardpointe_execution.reconcile(db,gateway,attempt["id"],environment=mode)
                token=expiry=None
            if attempt:
                # No new authorization from an existing public reference, even pending.
                token=expiry=None
                if attempt["status"] in ("approved","posted"):
                    return read_status(pos,key,secret)
                if attempt["status"]=="declined":
                    release_unstarted_stock(pos,key)
                return response({"error":"Payment has not been verified. Contact the shop with this reference.",
                    "status":attempt["status"],"request_key":key},409)
            elif not token:
                return fail("No payment was submitted. Enter a card using the reviewed quote.",400)
            marker=staff.CURRENT.set(u)
            try:
                options=dict(gateway=gateway,actor=str(u.id),token=token,expiry=expiry,ecommerce=True,defer_post=True)
                if billing is not None:
                    options["billing"]=billing
                if mode=="uat":
                    result=await pos.gateway_sandbox_ledger.complete_order(pos,request,body,**options)
                else:
                    result=await pos.gateway_production.complete_order(pos,request,body,staff_guard=False,**options)
            finally:
                staff.CURRENT.reset(marker)
            if isinstance(result,Response):
                release_unstarted_stock(pos, key)
                return response({"error":"Payment outcome needs verification. Keep the original reference.",
                    "request_key":key},409)
            return read_status(pos,key,secret)
    except LookupError:
        return fail("Checkout reference not found.",404)
    except SubmitRateLimited:
        return fail("Too many payment checks. Keep the original reference and contact the shop.",429)
    except (ValueError,OSError,sqlite3.Error,GatewayUncertain):
        return fail("Payment outcome could not be verified. Keep the original reference and contact the shop.")

def install(pos,storefront):
    app=pos.app
    web_orders.install(pos,sys.modules[__name__])
    def public(request):
        demo_read = getattr(pos, "LIVE_DEMO", False) and request.url.path in {
            "/checkout/payment/context", "/checkout/estimate"}
        return (not pos.DEMO_MODE or demo_read) and storefront.public_request(request) and request.url.scheme=="https"
    def mutation(request):
        return public(request) and request.headers.get("origin")==str(request.base_url).rstrip("/")

    @app.get("/checkout/payment/context")
    async def storefront_payment_context(request: Request):
        if not public(request):
            return fail("Not found.",404)
        stores=[]
        schedules={}
        site=""
        try:
            with closing(pos.get_db()) as db:
                if db.execute("SELECT 1 FROM storefront WHERE id=1 AND published IS NOT NULL").fetchone():
                    stores=storefront_orders.locations(db)
                    schedules=storefront_schedule.context(db, stores)
                if getattr(pos, "LIVE_DEMO", False):
                    if __package__:
                        from . import demo_checkout
                    else:
                        import demo_checkout
                    return response({**demo_checkout.context(db, stores, request.query_params.get("demo_recipient")), **schedules})
            if stores and enabled(pos):
                site=payment_site(pos)
        except (ValueError,OSError,sqlite3.Error,KeyError):
            site=""
        return response({"enabled":bool(site),"site":site,"locations":stores,**schedules,
                         "address_suggestions":bool(stores and pos.google_api_key("places")),
                         "pickup_only":False,"sandbox":bool(site and site.lower().endswith("-uat"))})

    @app.post("/checkout/estimate")
    async def storefront_checkout_estimate(request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.", 403)
        try:
            raw = await json_object(request, 20 * 1024)
            client = request.client.host if request.client else None
            return response(await run_in_threadpool(estimate_checkout, pos, raw, client))
        except SubmitRateLimited:
            return fail("Too many delivery estimates. Please contact the shop.", 429)
        except (ValueError, sqlite3.Error, OSError) as exc:
            return fail(str(exc) if isinstance(exc, ValueError) else "Checkout estimate unavailable.", 400)

    @app.post("/checkout/address/{operation}")
    async def storefront_address_lookup(operation: str, request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.", 403)
        handler = {"suggest": address_suggestions.suggest, "resolve": address_suggestions.resolve}.get(operation)
        if handler is None:
            return fail("Address lookup unavailable.", 404)
        key = pos.google_api_key("places")
        if not key:
            return fail("Address suggestions are unavailable.", 503)
        raw = await json_object(request, 2048)
        client = request.client.host if request.client else None

        def lookup():
            with closing(pos.get_db()) as db:
                if not db.execute("SELECT 1 FROM storefront WHERE id=1 AND published IS NOT NULL").fetchone():
                    raise address_suggestions.PlacesError
            limit_checkout_lookup(pos, "places", checkout_client(pos, client), int(time.time()),
                                  per_client=30, per_bucket=90)
            return handler(raw, key)

        try:
            return response(await run_in_threadpool(lookup))
        except ValueError as exc:
            return fail(str(exc), 400)
        except SubmitRateLimited:
            return fail("Address lookup limit reached. Enter the address manually.", 429)
        except (address_suggestions.PlacesError, sqlite3.Error, OSError):
            return fail("Address suggestions are unavailable. Enter the address manually.", 503)

    @app.post("/checkout/payment/quote")
    async def storefront_payment_quote(request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.",403)
        try:
            return await run_in_threadpool(create_quote,pos,await json_object(request,20*1024),
                request.client.host if request.client else None)
        except storefront_schedule.AvailabilityChanged as exc:
            return response({"error":str(exc),"schedule_changed":True},400)
        except (ValueError,sqlite3.Error,OSError) as exc:
            return fail(str(exc) if isinstance(exc,ValueError) else "Quote unavailable.",400)

    @app.post("/checkout/payment/status")
    async def storefront_payment_status(request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.",403)
        body=await json_object(request,4096)
        try:
            return await run_in_threadpool(read_status,pos,body.get("request_key"),body.get("secret"))
        except (ValueError,LookupError,sqlite3.Error):
            return fail("Checkout reference not found or cannot be verified.",404)

    @app.post("/checkout/payment/receipt")
    @app.post("/checkout/payment/receipt-email")
    async def storefront_payment_receipt(request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.", 403)
        body = await json_object(request, 4096)
        if set(body) != {"request_key", "secret"}:
            return fail("Review the receipt request.", 400)
        try:
            return await run_in_threadpool(get_receipt, pos, body["request_key"], body["secret"],
                email=request.url.path.endswith("/receipt-email"),
                client=request.client.host if request.client else None)
        except SubmitRateLimited:
            return fail("Receipt email limit reached. Print your receipt or try again later.", 429)
        except (ValueError, LookupError, sqlite3.Error, KeyError, TypeError, InvalidOperation):
            return fail("Order receipt could not be verified. Contact the shop with your reference.", 404)

    @app.post("/checkout/payment/submit")
    async def storefront_payment_submit(request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.",403)
        body=await json_object(request,4096)
        if set(body)!={"request_key","secret","token","expiry"}:
            return fail("Review the payment request.",400)
        token,expiry=body["token"],body["expiry"]
        if (token is not None or expiry is not None) and (not isinstance(token,str) or not re.fullmatch(r"9[0-9]{15}",token)
                or not isinstance(expiry,str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}",expiry)):
            return fail("Enter the card using secure card entry.",400)
        return await submit(pos,request,body["request_key"],body["secret"],token,expiry)
