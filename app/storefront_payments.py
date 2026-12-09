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
    from . import staff, gateway_attempts, cardpointe_execution, web_orders, storefront_orders, order_pricing, inventory_reservations
    from .request_payloads import json_object
    from .cardpointe import GatewayUncertain
else:
    import staff, gateway_attempts, cardpointe_execution, web_orders, storefront_orders, order_pricing, inventory_reservations
    from request_payloads import json_object
    from cardpointe import GatewayUncertain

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
    db.execute(web_orders.SCHEMA)
    # All sessions issued before sandbox support were production quotes.
    if "environment" not in {r[1] for r in db.execute("PRAGMA table_info(storefront_payment_sessions)")}:
        db.execute("""ALTER TABLE storefront_payment_sessions ADD COLUMN environment TEXT
            NOT NULL DEFAULT 'production' CHECK(environment IN ('production','uat'))""")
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

def payment_site(pos):
    if environment(pos)=="uat":
        return sandbox_credentials(pos)["site"]
    return pos.cardpointe_activation_status()["site"]

def enabled(pos):
    if pos.DEMO_MODE:
        return False
    if environment(pos)=="uat":
        try:
            sandbox_credentials(pos)
            return True
        except (ValueError,OSError,KeyError):
            return False
    return pos.cardpointe_production_enabled()

def locations(db):
    reg = os.environ.get("POS_CARDPOINTE_STOREFRONT_REGISTER")
    rows = db.execute("""SELECT id,name FROM locations WHERE active=1 AND
        (? IS NULL OR id IN (SELECT location_id FROM registers WHERE id=? AND active=1))
        ORDER BY id""", (reg or None, reg)).fetchall()
    return [dict(r) for r in rows]


def operator(db, location=None):
    choices = locations(db)
    if location is None and len(choices)==1:
        location = choices[0]["id"]
    if str(location) not in {str(r["id"]) for r in choices}:
        raise ValueError("Choose the store for this order.")
    loc = int(location)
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

def server_checkout(pos,db,raw,u,key,route_token=None):
    details=storefront_orders.contacts(raw)

    row=db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    if not row or not row["published"] or not pos.storefront.live_enabled(db):
        raise ValueError("Online ordering is unavailable.")
    today=datetime.now(ZoneInfo(staff.location_time_zone(db,u.location))).date()
    if not today<=date.fromisoformat(details["date"])<=today+timedelta(days=365):
        raise ValueError("Choose a fulfillment date within the next year.")
    items=storefront_orders.catalog_lines(storefront_orders.requested_items(raw),json.loads(row["published"]))
    storefront_orders.validate_stock(db,items)
    settings=pos.read_settings(db,location=u.location)

    body={"request_key":key,"order_type":"Website / Pickup","channel_suffix":"Web",
        "customer_name":details["name"],"customer_email":details["email"],"sender_name":details["name"],
        "sender_phone":details["phone"],"sender_email":details["email"],"sender_address":details["billing_address"],
        "billing_address":details["billing_address"],"delivery_date":details["date"],"pickup_time":details["time"],
        "card_message":details["message"],"delivery_instructions":details["instructions"],"delivery_charge":"0",
        "items":[{"name":i["name"],"sku":i["sku"],"variant":i["variant"],"qty":i["quantity"],
                  "price":f'{i["unit_cents"]//100}.{i["unit_cents"]%100:02d}'} for i in items]}
    if details["fulfillment"]=="delivery":
        body.update(order_type="Website / Delivery",recipient_name=details["recipient"],
                    recipient_phone=details["recipient_phone"],shipping_address=details["address"],
                    delivery_route_quote=route_token)
        route=pos.delivery_routing.checkout_quote(body,settings,pos.SECRET,location=u.location)
        if not route or route["requires_override"] or route["charge"] is None:
            raise ValueError("Send an order request so the shop can confirm delivery.")
        body["delivery_charge"]=route["charge"]
        if route.get("price_zip"):
            body["paid_delivery_zip"]=route["price_zip"]
    priced=pos.checkout_price(body,settings,db)
    body["payment"]={"method":"credit_card","amount":str(priced.before_credit_fee)}
    priced=pos.checkout_price(body,settings,db,require_payment_type=True)
    total=pos.financials.cents(priced.total)
    if not 0<total<=250000 or priced.payment_total!=priced.total:
        raise ValueError("Contact the shop to arrange payment for this order.")
    body["expected_total"]=body["expected_payment_total"]=str(priced.total)
    return body,{"subtotal_cents":pos.financials.cents(priced.subtotal),
        "delivery_cents":pos.financials.cents(priced.delivery),"fee_cents":pos.financials.cents(priced.credit_fee),
        "tax_cents":pos.financials.cents(priced.tax),"amount_cents":total}


def quote_matches_catalog(pos, db, body, *, exclude_hold=None):
    """Check a new authorization against current published products, not client data."""
    row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    if not row or not row["published"] or not pos.storefront.live_enabled(db):
        return False
    published = json.loads(row["published"])
    products = {item["sku"]: item for item in published["products"] if item.get("sku")}
    for line in body.get("items", []):
        product = products.get(line.get("sku"))
        if not product or product["availability"] == "sold-out" or product["order_url"]:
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

def create_quote(pos,raw,client):
    if not enabled(pos):
        return fail("Online payment is not available.",403)
    if not isinstance(raw,dict):
        return fail("Review the checkout details.",400)
    key=secrets.token_hex(16)
    secret=secrets.token_urlsafe(32)
    now=int(time.time())
    client_hash=hashlib.sha256(pos.SECRET+str(client or "unknown").encode()).hexdigest()
    route_token=None
    if raw.get("fulfillment")=="delivery":
        details=storefront_orders.contacts(raw)
        routing=pos.delivery_routing
        with closing(pos.get_rw()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            u=operator(db,raw.get("location_id"))
            settings=pos.read_settings(db,location=u.location)
            if not routing.enabled(settings):
                raise ValueError("Send an order request so the shop can confirm the delivery fee.")
            # Limit paid routing API calls, including failed lookups, before releasing the write lock.
            try:
                reserve_submit(db,"route:"+client_hash,now)
                reserve_submit(db,"route:global:"+str(int(client_hash[:2],16)%8),now)
            except SubmitRateLimited:
                return fail("Too many delivery estimates. Please contact the shop.",429)
        try:
            origin=routing.shop_address(settings)
            destination=routing.address(details["address"])
            distances=routing.driving_distances(pos.google_api_key("routes"),origin,destination)
            prices=routing.prices_for(settings,destination)
            if routing.estimate(prices,*distances)["requires_override"]:
                raise ValueError
            route_token=routing.make_quote(pos.SECRET,prices,origin,destination,distances,location=u.location)
        except (routing.RouteError,ValueError,OSError):
            raise ValueError("Delivery needs shop confirmation. Send an order request instead.") from None
    with closing(pos.get_rw()) as db,db:
        db.execute("BEGIN IMMEDIATE")
        # Bound quote creation and global authorization exposure. No automatic retry.
        if db.execute("SELECT count(*) FROM storefront_payment_sessions WHERE client_hash=? AND created>?",
                      (client_hash,now-900)).fetchone()[0]>=4 or db.execute(
                "SELECT count(*) FROM storefront_payment_sessions WHERE created>?",(now-900,)).fetchone()[0]>=40:
            return fail("Online payment temporarily unavailable. Contact the shop.",429)
        u=operator(db,raw.get("location_id"))
        body,totals=server_checkout(pos,db,raw,u,key,route_token)
        mode=environment(pos)
        if mode=="uat":
            body["delivery_instructions"]="SANDBOX TEST - DO NOT FULFILL. "+body.get("delivery_instructions","")
        frozen=json.dumps(body,sort_keys=True,separators=(",",":"))
        digest=hashlib.sha256(frozen.encode()).hexdigest()
        db.execute("""INSERT INTO storefront_payment_sessions
                   (request_key,secret_hash,client_hash,created,expires,actor,location_id,register_id,
                    digest,checkout,amount_cents,environment) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (key,hashlib.sha256(secret.encode()).hexdigest(),client_hash,now,now+900,
                    u.id,u.location,u.register,digest,frozen,totals["amount_cents"],mode))
        return response({"request_key":key,"secret":secret,"expires":now+900,"sandbox":mode=="uat",**totals})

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

def reserve_submit(db,key,now):
    """Bound repeated public submission/inquiry calls across application processes."""
    if not db.in_transaction:
        raise ValueError("A transaction is required for the payment limit.")
    window=now//900
    db.execute("DELETE FROM storefront_payment_submit_limits WHERE window<?",(window-1,))
    previous=db.execute("SELECT attempts FROM storefront_payment_submit_limits WHERE request_key=? AND window=?",
                        (key,window)).fetchone()
    if previous and previous[0]>=6:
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
        return response(data)


def release_unstarted_stock(pos, key):
    """Never release a hold when an authorization may have been sent."""
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        possible = db.execute("SELECT 1 FROM gateway_payment_attempts WHERE checkout_key=? AND status<>'declined'", (key,)).fetchone()
        hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("card:" + key,)).fetchone()
        if not possible and hold and hold["state"] == "reserved":
            inventory_reservations.settle(db, "card:" + key, "release")

async def submit(pos,request,key,secret,token,expiry):
    if not enabled(pos):
        return fail("Online payment is not available.",403)
    try:
        with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG):
            if not enabled(pos):
                return fail("Online payment is not available.",403)
            with closing(pos.get_rw()) as db,db:
                db.execute("BEGIN IMMEDIATE")
                row=session(db,key,secret)
                mode=row["environment"]
                if mode!=environment(pos):
                    return fail("Payment mode changed. Reload checkout before paying.")
                u=operator(db,row["location_id"])
                if (u.id,u.location,u.register)!=(row["actor"],row["location_id"],row["register_id"]):
                    raise ValueError("Online checkout configuration changed.")
                reserve_submit(db,key,int(time.time()))
                attempt=existing(db,row)
                if not attempt and row["expires"]<int(time.time()):
                    return fail("The quote expired. Review a new order.")
                if not attempt and token and not quote_matches_catalog(pos, db, json.loads(row["checkout"]), exclude_hold="card:" + key):
                    return fail("An item or price changed. Review your cart and request a new quote.",409)
                # Sandbox orders never reserve or consume sellable stock.
                if mode=="production" and not attempt and token:
                    requested = {}
                    for line in json.loads(row["checkout"])["items"]:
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
            body=json.loads(row["checkout"])
            marker=staff.CURRENT.set(u)
            try:
                options=dict(gateway=gateway,actor=str(u.id),token=token,expiry=expiry,ecommerce=True,defer_post=True)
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
        return not pos.DEMO_MODE and storefront.public_request(request) and request.url.scheme=="https"
    def mutation(request):
        return public(request) and request.headers.get("origin")==str(request.base_url).rstrip("/")

    @app.get("/checkout/payment/context")
    async def storefront_payment_context(request: Request):
        if not public(request):
            return fail("Not found.",404)
        stores=[]
        site=""
        try:
            with closing(pos.get_db()) as db:
                if db.execute("SELECT 1 FROM storefront WHERE id=1 AND published IS NOT NULL").fetchone():
                    stores=locations(db)
            if stores and enabled(pos):
                site=payment_site(pos)
        except (ValueError,OSError,sqlite3.Error,KeyError):
            site=""
        return response({"enabled":bool(site),"site":site,"locations":stores,
                         "pickup_only":False,"sandbox":bool(site and site.lower().endswith("-uat"))})

    @app.post("/checkout/payment/quote")
    async def storefront_payment_quote(request: Request):
        if not mutation(request):
            return fail("Same-origin HTTPS required.",403)
        try:
            return await run_in_threadpool(create_quote,pos,await json_object(request,20*1024),
                request.client.host if request.client else None)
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
