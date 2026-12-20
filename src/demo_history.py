"""Fictional repeat buyers and three months of completed local sales for Bellflower only."""
from datetime import datetime, timedelta, timezone
from functools import cache
from random import Random
from zoneinfo import ZoneInfo

from app import address_shortcuts, demo, demo_customers, demo_proof, order_numbers

ZONE = ZoneInfo("America/New_York")
COMPANIES = ("Meadow & Pine Realty", "Firefly Books", "Oakbend Design Studio", "Cypress Inn",
             "Bellflower Dental", "Bluebird Accounting", "Riverbend Pediatrics", "Fern Hill Bakery")
CARDS = {
    "Birthday": "Happy birthday! Hope your day is full of good surprises.",
    "Sympathy and Funeral": "Our hearts are with you and your family.",
    "Get Well": "Wishing you a little more strength each day.",
    "Thank You": "Thank you for going out of your way to help.",
    "Thinking of You": "You were on my mind this morning. Sending a hug.",
    "Anniversary": "Here's to another year of adventures together.",
    "Congratulations": "You worked so hard for this. We're proud of you!",
    "Love": "Still my favorite part of every day.",
    "New Baby": "Welcome to the world, little one!",
    "I'm Sorry": "I'm sorry. I hope we can talk soon.",
}


def seed(db, published):
    if not demo.live_sample(db):
        raise ValueError("Fictional history requires an isolated demo shop.")
    rng = Random(42)
    today = datetime.now(ZONE).date()
    generation = demo.generation(db)
    sites = demo_customers.addresses(generation)
    buyers = []
    for cid in range(5, demo_customers.CUSTOMER_COUNT + 1):
        name, email, phone, place = demo_customers.contact(generation, cid)
        company = COMPANIES[cid - 5] if cid - 5 < len(COMPANIES) else ""
        since = (today - timedelta(days=rng.randint(100, 1200))).isoformat()
        db.execute("""INSERT INTO customers(customer_id,name,email,phone,company,since,source)
                      VALUES(?,?,?,?,?,?,'clone')""", (cid, name, email, phone, company, since))
        buyers.append((cid, name, email, phone, place.raw))

    # Include the four original practice accounts and nine scenarios in this shop only.
    db.executemany("""UPDATE customers SET street=?,city=?,state='SC',zip=?,country='US',billing_raw=?,shipping_raw=?
                      WHERE customer_id=?""",
                   [(p.street, p.city, p.postal, p.raw, p.raw, cid) for cid, p in enumerate(sites, 1)])
    db.execute("""INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip)
                  SELECT 'customer',customer_id,'customer_default',billing_raw,street,city,state,zip FROM customers""")
    db.execute("""UPDATE orders SET billing_addr_raw=(SELECT billing_raw FROM customers c
                  WHERE c.customer_id=orders.customer_id)""")
    db.execute("""UPDATE orders SET shipping_name=NULL,shipping_addr_raw=NULL,delivery_instructions=NULL
                  WHERE order_type='Walk-In / Taken'""")
    stops = db.execute("SELECT entity_id FROM orders WHERE shipping_addr_raw IS NOT NULL ORDER BY entity_id").fetchall()
    for eid, in stops:
        _, name, _, phone, address = rng.choice(buyers)
        db.execute("UPDATE orders SET shipping_name=?,shipping_addr_raw=?,recipient_text=? WHERE entity_id=?",
                   (name, address, "\n".join((name, address, phone)), eid))

    venue = sites[3]  # The reception proposal's event client.
    address_shortcuts.update(db, -1, dict(company="Example Hall", street=venue.street, city=venue.city,
                                          region="SC", postcode=venue.postal))
    db.execute("UPDATE shortcut_addresses SET geocode_lat=?,geocode_lng=? WHERE entity_id=-1",
               (venue.latitude, venue.longitude))
    db.execute("DELETE FROM delivery_charge_zip WHERE dest_zip='00000'")
    db.executemany("""INSERT INTO delivery_charge_zip(dest_zip,price,status,zone,source)
                      VALUES (?,'8','1','Orangeburg area','clone')""",
                   [(z,) for z in sorted({p.postal for p in demo_customers.destinations().values()})])

    flowers = [item for item in published["products"] if not item["checkout_addon"]]
    gifts = [item for item in published["products"] if item["checkout_addon"]]
    recipes = dict(db.execute("SELECT sku,recipe FROM catalog"))
    eid = 9
    for days in range(90, 0, -1):
        day = today - timedelta(days=days)
        if day.weekday() == 6:
            continue
        for minute in sorted(rng.sample(range(9 * 60, 17 * 60), rng.randint(8, 18))):
            eid += 1
            placed = datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=ZONE)
            stamp = placed.astimezone(timezone.utc).isoformat(timespec="seconds")
            buyer, recipient = rng.sample(buyers, 2)
            cid, name, email, phone, billing = buyer
            product = rng.choice(flowers)
            occasion = product["collection"]
            card = CARDS.get(occasion, "Sending a little sunshine your way.")
            delivery = occasion == "Sympathy and Funeral" or rng.random() < .62
            fee = 800 if delivery else 0
            website = rng.random() < .28
            kind = ("Website / Delivery" if website else "Phone / Delivery") if delivery else (
                "Website / Pickup" if website else rng.choice(["In-Store Pickup", "Walk-In / Taken"]))
            channel = "Web" if website else "PU" if not delivery else ""
            ref = str(1000 + eid) + ("-" + channel if channel else "")
            method = "credit_card" if website else rng.choice(["cash", "credit_card", "credit_card", "check"])
            tender = {"credit_card": "Credit", "cash": "Cash", "check": "Check"}[method]
            items = [product]
            if occasion != "Sympathy and Funeral" and rng.random() < .23:
                items.append(rng.choice(gifts))
            lines = []
            subtotal = 0
            for i, item in enumerate(items, 1):
                option = rng.choice(item["sizes"][:1] if i > 1 else item["sizes"])
                price = int(option["price"].replace(".", ""))
                subtotal += price
                lines.append((eid, i, item["title"], item["sku"], item["collection"], option["name"],
                              recipes[item["sku"]], price / 100, price / 100, price / 100))
            tax = (subtotal * 7 + 50) // 100
            total = (subtotal + fee + tax) / 100
            db.execute("""INSERT INTO orders(entity_id,increment_id,channel_suffix,status,detail_status,
                created_at,updated_at,delivery_date,delivery_date_disp,order_type,customer_id,customer_name,
                customer_email,billing_name,billing_addr_raw,sender_email,sender_phone_cell,shipping_name,
                shipping_addr_raw,recipient_text,card_message,occasion,designer,employee,subtotal,delivery_charge,
                tax,grand_total,base_grand_total,total_paid,payment_method,payment_method_print,currency,
                selling_location_id,fulfillment_location_id,register_id,source)
                VALUES(?,?,?,'closed','Taken/Delivered',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'Casey Sample',
                       'Riley Sample',?,?,?,?,?,?,?,?,'USD',1,1,1,'clone')""",
                       (eid, ref, channel, stamp, stamp, day.isoformat(), day.isoformat(), kind, cid, name,
                        email, name, billing, email, phone, recipient[1] if delivery else None,
                        recipient[4] if delivery else None, "\n".join((recipient[1], recipient[4], recipient[3])) if delivery else None,
                        card, occasion, subtotal / 100, fee / 100, tax / 100, total, total, total, method, tender))
            db.executemany("""INSERT INTO order_items(entity_id,line_no,name,sku,category,variant,recipe,qty,
                            price,subtotal,row_total,source) VALUES(?,?,?,?,?,?,?,1,?,?,?,'clone')""", lines)
            db.execute("""INSERT INTO payments(entity_id,method,paid_at,amount,source,collection_location_id,register_id)
                          VALUES(?,?,?,?,'clone',1,1)""", (eid, method, stamp, total))
    # Keep pending tickets, completed stops and their reports on the same route.
    places = demo_customers.destinations()
    routes = db.execute("SELECT entity_id,shipping_addr_raw FROM orders WHERE order_type LIKE '% / Delivery'").fetchall()
    db.executemany("UPDATE orders SET estimated_round_trip_miles=? WHERE entity_id=?",
                   [(places[address].round_trip, eid) for eid, address in routes])
    order_numbers.advance_sequences(db)
    seed_deliveries(db, published)


def seed_deliveries(db, published):
    """Give the driver a route to try today and the shop a populated delivery calendar."""
    if not demo.live_sample(db):
        raise ValueError("Delivery examples require a disposable shop.")
    now = datetime.now(ZONE).replace(microsecond=0)
    today = now.date().isoformat()
    photos = {item["sku"]: item["photo"] for item in published["products"] if not item["checkout_addon"]}

    @cache
    def photo(name):
        if not name:
            return demo_proof.doorstep()
        return demo_proof.jpeg(db.execute("SELECT data FROM storefront_photos WHERE name=?", (name,)).fetchone()[0])

    rows = db.execute("""SELECT o.entity_id,o.delivery_date,o.created_at,o.shipping_name,i.sku,o.shipping_addr_raw
                         FROM orders o JOIN order_items i ON i.entity_id=o.entity_id AND i.line_no=1
                         WHERE o.order_type LIKE '% / Delivery' AND o.detail_status='Taken/Delivered'
                         ORDER BY o.entity_id DESC""").fetchall()
    places = demo_customers.destinations()
    for index, (eid, day, created, recipient, sku, address) in enumerate(rows):
        driver = 102 if index % 3 == 1 else 104
        pending = index < 4
        if index < 7:
            day = today
            db.execute("""UPDATE orders SET delivery_date=?,delivery_date_disp=?,status=?,detail_status=?
                          WHERE entity_id=?""", (day, day, "processing" if pending else "closed",
                          "Out for Delivery" if pending else "Taken/Delivered", eid))
            delivered = max(now.replace(hour=0, minute=0, second=0), now - timedelta(minutes=12*(index-3)))
        elif eid in (7, 9):
            delivered = datetime.fromisoformat(day + "T14:15:00").replace(tzinfo=ZONE)
        else:
            delivered = datetime.fromisoformat(created) + timedelta(minutes=45 + eid % 95)
        stamp = (now if pending else delivered).astimezone(timezone.utc).isoformat()
        place = places[address]
        note = None if pending else ("Handed to the recipient at the front door." if eid % 2
                                     else "Delivered to the recipient at reception.")
        db.execute("UPDATE orders SET updated_at=? WHERE entity_id=?", (stamp, eid))
        db.execute("""INSERT OR REPLACE INTO delivery_assignments
                      (entity_id,driver_id,outcome,note,updated_at,actual_miles) VALUES (?,?,?,?,?,?)""",
                   (eid, driver, "assigned" if pending else "delivered", note, stamp, None if pending else place.outbound))
        if pending:
            continue
        db.execute("""INSERT OR REPLACE INTO delivery_log_proof
                      (entity_id,driver_id,delivered_at,recipient,note,photo,signature) VALUES (?,?,?,?,?,?,?)""",
                   (eid, driver, stamp, recipient, note, photo(photos.get(sku)), demo_proof.signature(eid % 16)))
        demo_proof.location(db, eid, driver, stamp, place)
