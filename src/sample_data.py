"""Fictional practice data shared by the sample installation and public demo."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image

from app import address_shortcuts, db_schema, imported_payments, financials, payment_types, receipt_printing, terminal_print_profiles


def seed(db):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    tomorrow = today + timedelta(days=1)
    yesterday = today - timedelta(days=1)
    due = today + timedelta(days=30)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.executemany("INSERT INTO settings(key,value,label,kind) VALUES (?,?,?,'text')", [
        ("shop_name", "Sample Flower Shop", "Shop name"),
        ("shop_addr1", "1 Example Street", "Shop address"),
        ("shop_addr2", "Example City, SC 00000", "Shop address line 2"),
        ("shop_phone", "803-555-0140", "Shop phone"),
    ])
    db_schema.initialize(db)
    db_schema.ensure_proposal_items(db)
    db.execute("INSERT INTO locations(id,code,name) VALUES (2,'STUDIO','Sample Design Studio')")
    db.execute("INSERT INTO registers(id,location_id,name) VALUES (2,2,'Studio counter')")
    db.executemany("INSERT INTO staff_accounts(id,username,name,password_hash,company_role) VALUES (?,?,?,'disabled',?)", [
        (101, "sample-manager", "Morgan Sample", None), (102, "sample-cashier", "Riley Sample", None),
        (103, "sample-designer", "Casey Sample", None), (104, "sample-driver", "Jamie Sample", None),
        (105, "sample-bookkeeper", "Taylor Sample", "bookkeeper"),
        (106, "sample-contractor", "Jordan Sample", None),
    ])
    db.executemany("INSERT INTO staff_locations VALUES (?, ?, ?)", [
        (101, 1, "manager"), (101, 2, "manager"), (101, 1, "time_approve"),
        (102, 1, "sales"), (102, 1, "time_self"), (103, 2, "designer"),
        (104, 1, "driver"), (106, 2, "timeclock_only"),
    ])
    db.execute("INSERT INTO order_designers(name,name_key,is_default) VALUES ('Casey Sample','casey sample',1)")
    db.executemany("INSERT INTO catalog(sku,name,price,cost,category) VALUES (?,?,?,?,?)", [
        ("DEMO-ROSE", "Sample rose arrangement", 49, 20, "Arrangements"),
        ("DEMO-PLANT", "Sample green plant", 35, 14, "Plants"),
        ("DEMO-BOUQUET", "Sample seasonal bouquet", 60, 26, "Arrangements"),
        ("DEMO-SYMPATHY", "Sample sympathy arrangement", 85, 36, "Sympathy"),
        ("DEMO-CENTERPIECE", "Sample centerpiece", 95, 38, "Events"),
        ("DEMO-ADDON", "Sample ribbon", 10, 2, "Add-ons"),
    ])
    customers = [
        (1, "Sample Customer", "customer@example.invalid", "803-555-0101", ""),
        (2, "Sample Company", "company@example.invalid", "803-555-0102", "Sample Company"),
        (3, "Sample Recipient", "recipient@example.invalid", "803-555-0103", ""),
        (4, "Sample Event Client", "events@example.invalid", "803-555-0104", ""),
    ]
    db.executemany("""INSERT INTO customers(customer_id,name,email,phone,company,street,city,state,zip,country,source)
        VALUES (?,?,?,?,?,'1 Example Street','Example City','SC','00000','US','clone')""", customers)
    orders = [
        (1, "1001", "Out for Delivery", "Phone / Delivery", 1, "DEMO-ROSE", 49, "cash", 49, tomorrow),
        (2, "1002", "In Progress", "Walk-In / Taken", 2, "DEMO-PLANT", 35, "house_account", 0, today),
        (3, "1003", "Order Received", "In-Store Pickup", 3, "DEMO-BOUQUET", 60, "credit_card", 60, today),
        (4, "1004", "In Progress", "Phone / Delivery", 3, "DEMO-SYMPATHY", 85, "check", 85, tomorrow),
        (5, "1005", "In Progress", "Phone / Delivery", 1, "DEMO-CENTERPIECE", 95, None, 0, tomorrow),
        (6, "1006", "Cancelled", "In-Store Pickup", 1, "DEMO-ADDON", 10, "cash", 10, yesterday),
        (7, "1007", "Taken/Delivered", "Phone / Delivery", 4, "DEMO-BOUQUET", 60, None, 0, yesterday),
        (8, "1008", "In Progress", "Phone / Delivery", 2, "DEMO-PLANT", 35, None, 0, tomorrow),
        (9, "1009-HA", "Taken/Delivered", "Phone / Delivery", 1, "DEMO-ADDON", 10, "check", 10, yesterday),
    ]
    for eid, ref, status, kind, customer, sku, amount, method, paid, day in orders:
        _, buyer, email, _, _ = customers[customer - 1]
        pickup = "Pickup" in kind
        location = 2 if eid in (5, 8) else 1
        fields = {
            "entity_id": eid, "increment_id": ref, "status": "processing", "detail_status": status, "created_at": timestamp,
            "delivery_date": day.isoformat(), "delivery_date_disp": day.isoformat(), "pickup_time": "14:30" if pickup else None,
            "order_type": kind, "customer_id": customer, "customer_name": buyer, "customer_email": email,
            "billing_name": buyer, "billing_addr_raw": "1 Example Street\nExample City, SC 00000",
            "shipping_name": None if pickup else "Sample Recipient",
            "shipping_addr_raw": None if pickup else "2 Example Avenue\nExample City, SC 00000",
            "card_message": "Thinking of you", "delivery_instructions": None if pickup else "Leave at the sample reception desk.",
            "occasion": "Sympathy" if eid == 4 else "Birthday", "design_notes": "Use the sample seasonal palette.",
            "subtotal": amount, "grand_total": amount, "base_grand_total": amount, "tax": 0, "total_paid": paid,
            "payment_method": method, "payment_method_print": "House Account" if eid in (2, 9) else method,
            "house_account_due_date": due.isoformat() if eid == 2 else None, "source": "archive" if eid == 9 else "clone",
            "selling_location_id": location, "fulfillment_location_id": location, "register_id": location, "is_draft": int(eid == 5),
        }
        db.execute(f"INSERT INTO orders({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})", tuple(fields.values()))
        db.execute("""INSERT INTO order_items(entity_id,line_no,name,sku,qty,price,subtotal,row_total,category,source)
            SELECT ?,1,name,sku,1,price,price,price,category,? FROM catalog WHERE sku=?""",
            (eid, "archive" if eid == 9 else "clone", sku))
        if paid:
            db.execute("INSERT INTO payments(entity_id,method,amount,source,collection_location_id,register_id) VALUES (?,?,?,?,?,?)",
                       (eid, method, paid, "archive" if eid == 9 else "clone", location, location))
        db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,'Note','Fictional practice order.','sample','clone')",
                   (eid, timestamp))
    db.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,new) VALUES (?,'sample','orders','1','status','Out for Delivery')", (timestamp,))
    db.execute("UPDATE orders SET total_refunded=10 WHERE entity_id=6")
    db.execute("""INSERT INTO checkout_refunds(request_key,payment_id,location_id,register_id,staff_id,cents,reason,posted_at)
        SELECT 'sample-checkout-refund',id,1,1,101,1000,'Sample refund',? FROM payments WHERE entity_id=6""", (timestamp,))
    payment = db.execute("""INSERT INTO payments(entity_id,method,amount,source,collection_location_id,register_id)
        VALUES (2,'check',5,'pos-collection',1,1)""").lastrowid
    db.execute("""INSERT INTO invoice_collections(id,request_key,entity_id,payment_id,location_id,staff_id,cents,method,collected_at,register_id)
        VALUES (1,'sample-account-payment',2,?,1,101,500,'check',?,1)""", (payment, timestamp))
    db.execute("INSERT INTO collection_receipts VALUES (1,'pending')")
    receipt_printing.create_intent(db, 1)
    db.executemany("INSERT INTO delivery_assignments(entity_id,driver_id,outcome,note,updated_at,actual_miles) VALUES (?,104,?,?,?,?)", [
        (1, "assigned", "Sample active stop", timestamp, None),
        (7, "delivered", "Sample completed stop", timestamp, 4.5),
    ])
    db.execute("UPDATE orders SET estimated_round_trip_miles=5 WHERE entity_id=7")
    image = BytesIO()
    Image.new("RGB", (64, 48), "#739375").save(image, format="PNG")
    proof = image.getvalue()
    db.execute("""INSERT INTO delivery_log_proof(entity_id,driver_id,delivered_at,recipient,note,photo)
        VALUES (7,104,?,'Sample Recipient','Fictional delivery proof',?)""", (timestamp, proof))
    db.execute("""INSERT INTO standing_orders(customer_id,customer_name,description,frequency,next_date,price,notes,created_at)
        VALUES (2,'Sample Company','Weekly lobby flowers','weekly',?,'49','Sample standing order',?)""", (today.isoformat(),timestamp))
    db.execute("""INSERT INTO proposals(entity_id,title,notes,status,payment_status,primary_customer_id,location_name,event_date,
        person_firstname,person_lastname,subtotal,grand_total,total_paid_amount,base_currency_code,location_id,source)
        VALUES (1,'Sample reception flowers','Fictional reception proposal',0,0,4,'Example Hall',?,
                'Sample','Event Client',285,285,75,'USD',1,'clone')""", ((today+timedelta(days=21)).isoformat(),))
    db.execute("INSERT INTO proposal_sections(id,proposal_id,name) VALUES (1,1,'Reception')")
    db.execute("""INSERT INTO proposal_items(proposal_id,section_id,name,qty,price,row_total,description)
        VALUES (1,1,'Sample centerpiece',3,95,285,'Seasonal colors')""")
    db.execute("""INSERT INTO proposal_payments(proposal_id,amount,method,paid_on,notes,created_at)
        VALUES (1,75,'check',?,'Fictional deposit',?)""", (today.isoformat(),timestamp))
    db.execute("""INSERT INTO proposal_images(proposal_id,title,caption,include_in_contract,content_type,image)
        VALUES (1,'Sample color swatch','Fictional event palette',1,'image/png',?)""", (proof,))
    address_shortcuts.add(db, {"company":"Example Hall","street":"2 Example Avenue","city":"Example City","state":"SC","postcode":"00000"})
    db.execute("INSERT INTO shortcut_messages(entity_id,message,status) VALUES(1,'Happy Birthday!',1)")
    db.execute("INSERT INTO shortcut_products(entity_id,description,product_category,status) VALUES(1,'Sample ribbon','Add-ons',1)")
    db.execute("INSERT INTO delivery_charge_zip(dest_zip,price,status,zone) VALUES ('00000','8','1','Sample zone')")
    db.execute("INSERT INTO reporting_categories(entity_id,name,status) VALUES (1,'Sample seasonal sales',1)")
    db.execute("INSERT INTO email_campaigns(entity_id,name,status,subject,emails_sent) VALUES (1,'Sample spring preview','Draft','Fictional campaign',0)")
    db.execute("INSERT INTO gift_cards(code,amount,balance,recipient,purchaser,created_at) VALUES ('DEMO-GIFT-0001',50,35,'Sample Recipient','Sample Customer',?)", (timestamp,))
    db.execute("INSERT INTO galleries(name,description,created_at) VALUES ('Sample Collections','Fictional design gallery',?)", (timestamp,))
    gallery_image = Path(__file__).resolve().parents[1] / "app/static/flowers/counter.webp"
    db.execute("INSERT INTO gallery_images(gallery_id,name,path,source,created_at) VALUES (1,'Sample arrangement',?,'clone',?)",
               (str(gallery_image), timestamp))
    db.execute("""INSERT INTO billing_invoices(number,date,description,status,currency,subtotal,tax,total,
        amount_paid,amount_due,closed,lines) VALUES ('SAMPLE-VENDOR-1',?,'Fictional supplies','Open','USD',30,0,30,10,20,0,'[]')""",
        (today.isoformat(),))
    vendor_id = db.execute("INSERT INTO vendors(name,name_key,contact,created_at,updated_at) VALUES('Sample Floral Supplies','sample floral supplies','Sample supplier',?,?)",
                           (timestamp, timestamp)).lastrowid
    db.execute("""INSERT INTO vendor_invoices(vendor_id,location_id,number,number_key,invoice_date,description,total_cents,paid_cents,request_key,created_at,updated_at)
        VALUES(?,1,'SAMPLE-SUPPLIES-1','sample-supplies-1',?,'Fictional supplies, tax and shipping included',3000,1000,'sample-vendor-invoice-0001',?,?)""",
        (vendor_id, today.isoformat(), timestamp, timestamp))
    db.execute("INSERT INTO feedback_messages(customer_name,customer_email,message,created_at) VALUES ('Sample Customer','customer@example.invalid','Sample delivery feedback',?)", (timestamp,))
    db.execute("INSERT INTO cms_pages(title,slug,content,updated_at,updated_by) VALUES ('Sample shop care guide','sample-care','Trim stems and refresh the water.',?,'sample')", (timestamp,))
    payment_types.add(db, "Sample gift certificate")
    terminal_print_profiles.create(db, "Sample Counter")
    seed_timeclock(db, today, yesterday)
    db.execute("UPDATE seq SET next=10 WHERE name='entity_id'")
    db.execute("UPDATE seq SET next=1010 WHERE name='increment_id'")
    db.execute("""UPDATE orders SET order_type='Wire Out',channel_suffix='Wire Out',fsn_number='SAMPLE-WIRE-1',
        wire_out_fee=5,subtotal=30 WHERE entity_id=8""")
    # Imported payment samples exercise the separate archive register.
    archive_day = yesterday.strftime("%b %d, %Y")
    imported_payments.save_snapshot(db, financials.OrderLedger(db), [
        {"Order #": "1009-HA", "Order Date": archive_day, "Transaction Type": "House Account Payment",
         "Grand Total": "10.00", "Payment Method": "Check"},
        {"Order #": "9099", "Order Date": archive_day, "Transaction Type": "Refund",
         "Grand Total": "-5.00", "Payment Method": "Check"},
    ], yesterday.isoformat(), today.isoformat(), "sample-payment-export")


def seed_timeclock(db, today, yesterday):
    db.execute("""INSERT INTO time_schedules VALUES
        (1,'Sample weekly payroll','Sample Flower Shop','America/New_York','US-SC','USD','en-US','weekly',
         ?,15,3,0,'00:00','00:00',12)""", (today.isoformat(),))
    db.executemany("INSERT INTO time_profiles VALUES (?,1,?,?,1)", [
        (102,"employee","hourly"), (106,"contractor","hourly"),
    ])
    db.executemany("INSERT INTO time_profile_terms VALUES (?,0,?,?,1)", [
        (102,"employee","hourly"), (106,"contractor","hourly"),
    ])
    db.executemany("INSERT INTO time_rates(worker,job,unit,amount,currency,starts) VALUES (?,?,'hour',?,'USD',?)", [
        (102,"Counter","18.00",yesterday.isoformat()),
        (106,"Event setup","30.00",yesterday.isoformat()),
    ])
    db.executemany("INSERT INTO time_jobs(worker,name,active) VALUES (?,?,1)", [(102,"Counter"),(106,"Event setup")])
    start = int(datetime.fromisoformat(yesterday.isoformat()+"T09:00:00").replace(
        tzinfo=ZoneInfo("America/New_York")).timestamp())
    db.executemany("""INSERT INTO time_cards(worker,location,schedule,relationship,basis,zone,jurisdiction,
        job,invoice,started,ended) VALUES (?,?,1,?,'hourly','America/New_York','US-SC',?,?,?,?)""", [
        (102,1,"employee","Counter","",start,start+8*3600),
        (106,2,"contractor","Event setup","SAMPLE-001",start,start+3*3600),
    ])
    db.execute("INSERT INTO time_breaks(card,kind,started,ended) VALUES (1,'unpaid',?,?)",
               (start+3*3600,start+3*3600+1800))
