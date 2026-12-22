"""Local incoming orders for the disposable demo. Never used by the FSN poller."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta
import json
from random import Random
import sqlite3
from uuid import uuid4
from zoneinfo import ZoneInfo

from starlette.concurrency import run_in_threadpool

if __package__:
    from . import demo, demo_checkout, fsn_orders, staff, storefront_payments, web_order_products
else:
    import demo, demo_checkout, fsn_orders, staff, storefront_payments, web_order_products

MESSAGES = {
    "Birthday": "Happy birthday! Save a piece of cake for me.",
    "Anniversary": "Every year with you is my favorite one yet.",
    "Thank You": "Thank you for taking such good care of us.",
    "Get Well": "Wishing you a little more strength every day.",
    "Congratulations": "We knew you could do it. We're so proud of you!",
}
INSTRUCTIONS = ("Please ring the bell and leave with the front desk if needed.",
                "Use the side entrance by the blue planters.", "Please deliver after noon.")


def schedule(rng):
    """Start with both queues populated, then stagger further arrivals within the hour."""
    times = []
    for channel in ("fsn", "web"):
        count = rng.randint(2, 5)
        times.append((0, channel, 0))
        for n in range(1, count):
            times.append((int(3600 * (n + rng.uniform(-.2, .2)) / count), channel, n))
    return sorted(times)


def prepare(pos):
    if not pos.LIVE_DEMO:
        return []
    with closing(pos.get_db()) as db:
        if not demo.live_sample(db):
            return []
        generation = demo.generation(db)
        rng = Random(generation)
        # Snapshot only the seed contacts before a visitor can edit the POS.
        people = [dict(row) for row in db.execute("""SELECT name,phone,email,street AS address,city,state,zip,billing_raw
                      FROM customers WHERE customer_id BETWEEN 5 AND 180 ORDER BY customer_id""")]
        catalog = json.loads(db.execute("SELECT published FROM storefront WHERE id=1").fetchone()[0])["products"]
    products = [p for p in catalog if p["collection"] in MESSAGES]
    rng.shuffle(products)
    people = rng.sample(people, 20)
    extras = [p for p in catalog if p["checkout_addon"]]
    jobs = []
    seen = set()
    for delay, channel, index in schedule(rng):
        product = products.pop()
        while product["photo"] in seen:
            product = products.pop()
        seen.add(product["photo"])
        items = [(product, rng.randrange(3))]
        if index % 2 == 0:
            items.append((rng.choice(extras), 0))
        jobs.append((delay, (generation, channel, index, people.pop(), people.pop(), items, rng.choice(INSTRUCTIONS))))
    return jobs


def wire(db, sender, recipient, items, today, due, index, instructions, stamp):
    """Build the same normalized inbox record as an incoming florist or website order."""
    lines, total = [], 800
    for item, size in items:
        option = item["sizes"][size]
        total += int(option["price"].replace(".", ""))
        # The FSN reference screen numbers Premium before Deluxe.
        prices = {str(i): item["sizes"][n]["price"] for i, n in enumerate([0, 2, 1], 1)}
        lines.append(dict(name=item["title"], description=option["name"], price=option["price"],
                          fsnProductData=dict(id=item["sku"], name=item["title"], description=item["description"],
                                              recipe=web_order_products.catalog_recipe(db, item["sku"]), prices=prices)))
    occasion = items[0][0]["collection"]
    details = fsn_orders.order_details(dict(
        type="R" if index % 2 == 0 else "W", status="Pending", currency="USD", sender=sender,
        recipient=recipient, dateDelivery=due, datePlaced=today, products=lines, occasion=occasion,
        cardMessage=MESSAGES[occasion], addInfo=instructions, orderSplit="80", deliveryCharge="8.00",
        orderValue=f"{total / 100:.2f}", payOut=f"{total * .008:.2f}"))
    key = str(uuid4().int % 10**14 + 10**14)
    for line, (item, _) in zip(details["items"], items):
        line["is_addon"] = item["checkout_addon"]
        line["product"]["image_url"] = "/assets/" + item["photo"]
    db.execute("""INSERT INTO fsn_orders(environment,order_id,details,received_at)
                  VALUES('development',?,?,?)""", (key, json.dumps(details), stamp))
    for n, (item, _) in enumerate(items, 1):
        db.execute("""INSERT INTO fsn_inbox_images(environment,order_id,line_no,source_url,mime,data)
                      SELECT 'development',?,?,?,mime,data FROM storefront_photos WHERE name=?""",
                   (key, n, "/assets/" + item["photo"], item["photo"]))


def arrive(pos, generation, channel, index, sender, recipient, items, instructions):
    if not pos.LIVE_DEMO:
        return
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not demo.live_sample(db) or demo.generation(db) != generation:
            return
        today = datetime.now(ZoneInfo(staff.location_time_zone(db, 1))).date()
        due = (today + timedelta(days=index % 3)).isoformat()
        if channel == "fsn":
            wire(db, sender, recipient, items, today.isoformat(), due, index, instructions, pos.now_iso())
            return
        occasion = items[0][0]["collection"]
        order = dict(name=sender["name"], email=sender["email"], phone=sender["phone"],
                     billing_address=sender["billing_raw"], billing_street=sender["address"],
                     billing_city=sender["city"], billing_state=sender["state"], billing_postal=sender["zip"],
                     billing_country="US", recipient=recipient["name"], recipient_phone=recipient["phone"],
                     address=recipient["billing_raw"], date=due, time="14:30", occasion=occasion,
                     fulfillment="pickup" if index % 2 else "delivery", instructions=instructions,
                     message=MESSAGES[occasion], items=[])
        for item, size in items:
            option = item["sizes"][size]
            order["items"].append(dict(product=item["slug"], quantity=1, size=size, variant=option["name"],
                                       unit_cents=pos.financials.cents(option["price"])))
        key = uuid4().hex
        seller = storefront_payments.operator(db, "1")
        body, totals = storefront_payments.server_checkout(pos, db, order, seller, key)
        demo_checkout.queue(pos, db, order, seller, key, body, totals, "scheduled-demo")


def start(pos):
    jobs = prepare(pos)
    for delay, args in jobs:
        if delay == 0:
            arrive(pos, *args)
    return [(delay, args) for delay, args in jobs if delay]


async def run(pos, jobs):
    loop = asyncio.get_running_loop()
    started = loop.time()
    for delay, args in jobs:
        await asyncio.sleep(max(0, started + delay - loop.time()))
        try:
            await run_in_threadpool(arrive, pos, *args)
        except (ValueError, sqlite3.Error):
            pos.LOGGER.exception("Could not add an incoming demo order")
