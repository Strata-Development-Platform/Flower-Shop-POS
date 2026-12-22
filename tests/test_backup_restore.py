import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from src.init_clean import initialize


class AdminBackupTest(unittest.TestCase):
    def test_admin_can_choose_categories_and_restore_files_and_records(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            environment = {**os.environ, "POS_SECRET": str(root / "secret"),
                           "POS_HASH": str(root / "hash"), "POS_PRINTS": str(root / "originals"),
                           "POS_INITIAL_PASSWORD_FILE": str(root / "initial")}
            source = initialize(root / "source.sqlite", sample=True)
            target = initialize(root / "target.sqlite")
            first_run = r'''
from pathlib import Path
from app.main import app, INITIAL_PASSWORD_FILE
from fastapi.testclient import TestClient
client = TestClient(app, base_url="https://pos.example.test", follow_redirects=False)
password = "Test password 12345"
assert client.get("/api/admin/backup").status_code == 303
assert client.get("/setup/network").status_code == 200
temporary = INITIAL_PASSWORD_FILE.read_text().strip()
assert client.post("/setup/network", data={"username": "admin", "password": temporary, "access_mode": "https"}).status_code == 303
assert client.post("/login", data={"username": "admin", "password": temporary}).status_code == 303
assert client.post("/password/change", data={"current_password": temporary, "password": password, "confirmation": password}).status_code == 303
'''
            source_script = r'''
import gzip
import io
from zipfile import ZipFile
import json
from app import backup_schema, main, staff
from contextlib import closing
from unittest.mock import patch
import os
batch_key = "a" * 32
redemption = {"request_key": "b" * 32, "amount": "5.00"}
assert client.post("/api/gift-cards/1/redeem", json=redemption).json()["balance"] == 30
issue = {"request_key": "c" * 32, "amount": "25", "recipient": "Sample issue replay"}
issued = client.post("/api/gift-cards", json=issue)
assert issued.status_code == 200, issued.text
Path("issued.json").write_text(issued.text)
website = "/api/admin/storefront"
site = {"shop":{"name":"Sample Storefront","website_url":"https://sample.example.test","phone":"8045550101"}}
assert client.put(website, json={"revision":0,"draft":site}).status_code == 200
assert client.post(website + "/publish", json={"revision":1}).status_code == 200
with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
    assert client.post(website + "/activation", json={"revision":2,"enabled":True}).json()["live_enabled"]
main.PRINTS.mkdir()
(main.PRINTS / "9-invoice.html.gz").write_bytes(gzip.compress(b'<link href="print.css"><p>Sample original print</p>'))
(main.PRINTS / "archived-print.css").write_text("p { color: blue; }")
img = (main.APP / "static" / "flowers" / "counter.webp").read_bytes()
assert client.post("/api/settings/shop-logo", content=img).status_code == 200
with closing(main.get_rw()) as db, db:
    db.execute("INSERT INTO dispatch_routes(id,location,day,name,state,driver,created) VALUES(1,1,'2026-12-07','Town','claimed',102,'now')")
    db.execute("INSERT INTO dispatch_items VALUES(9,1,1,'fixture',0)")
    db.execute("INSERT INTO dispatch_attempts(route,entity_id,driver,at,reason) VALUES(1,9,102,'now','Closed')")
    db.execute("UPDATE catalog SET inventory_token='inventory-test-token' WHERE rowid=(SELECT min(rowid) FROM catalog)")
    db.execute("INSERT INTO inventory_consumed_items VALUES('pos:123','sample-sku','inventory-test-token',1)")
    db.execute("UPDATE standing_orders SET frequency='monthly', next_date='2027-02-28', anchor_day=31")
    db.execute("UPDATE orders SET source='archive' WHERE entity_id=9")
    db.execute("INSERT INTO imported_order_cards(entity_id,last_four,brand,expiry) VALUES(9,'0024','Visa','0531')")
    db.execute(backup_schema.OPTIONAL["imported_customer_ids"])
    db.execute("INSERT INTO imported_customer_ids SELECT 301, min(customer_id) FROM customers")
    db.execute("INSERT INTO pos_users(entity_id,name,timeclock_pincode) VALUES (20,'Imported worker','legacy-pin')")
    db.execute("""INSERT INTO time_punch_locations(card,action,latitude,longitude,accuracy,captured,recorded,address,source)
        SELECT id,'in',33.5,-80.8,9.5,started-1,started,'12 Example St','shop' FROM time_cards WHERE id=1
        UNION ALL SELECT id,'out',33.6,-80.9,6.5,ended-1,ended,'48 Example St','shop' FROM time_cards WHERE id=1""")
    worker = staff.new_session(db, 102, 600)
    db.execute("UPDATE settings SET value='Backup shop' WHERE key='shop_name'")
    db.execute("""INSERT INTO gateway_payment_attempts
        (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,retrieval_ref,created_at,updated_at)
        VALUES(?,'test-checkout','stripe','acct_12345678','uat',1000,'1',?,'review','pi_12345678','now','now')""", ('a'*32,'b'*64))
    db.execute("INSERT INTO stripe_test_reader_actions VALUES(?,?,?,?,?,'sending',?,?)",
        ('a'*32,'acct_12345678','tmr_12345678','pi_12345678','1','now','now'))
    db.execute("INSERT INTO stripe_test_terminal_intents VALUES(?,?)",('a'*32,'1'))
    db.execute("INSERT INTO stripe_test_terminal_cancellations VALUES(?,'sending','none',?,?)",('a'*32,'now','now'))
    db.execute("""INSERT INTO gateway_payment_attempts
        (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,retrieval_ref,created_at,updated_at)
        VALUES(?,'test-storefront','stripe','acct_12345678','uat',1000,'1',?,'review',?,'now','now')""",
        ('c'*32,'d'*64,'cs_test_12345678'))
    db.execute('INSERT INTO stripe_test_storefront_sessions VALUES(?,?)',('c'*32,'cs_test_12345678'))
    admin_id = db.execute("SELECT id FROM staff_accounts WHERE username='admin'").fetchone()[0]
    db.execute("INSERT INTO statement_email_requests VALUES (?,?,'approval',?)", (
        batch_key, admin_id, json.dumps({"skipped": [], "sent": [], "failed": [],
                                        "uncertain": [], "not_attempted": [], "queued": []})))
    db.execute("INSERT INTO smtp_email_batches(request_key,relay_key) VALUES (?,'relay')", (batch_key,))
    db.executemany("""INSERT INTO smtp_email_queue(request_key,account_key,state,message)
        VALUES (?,?,?,?)""", [(batch_key, "customer:1", "sent", None),
                             (batch_key, "customer:2", "queued", b"approved email body"),
                             (batch_key, "customer:3", "sending", b"possibly delivered body")])
status = client.get("/api/email/batches/" + batch_key).json()
assert status["sent"] == ["customer:1"] and status["queued"] == ["customer:2", "customer:3"], status
headers = {"Cookie": f"pos_session={worker}"}
for method, route in (("GET", ""), ("GET", "/download?category=records"), ("POST", "/preview"), ("POST", "/restore")):
    with TestClient(app, base_url="https://pos.example.test", follow_redirects=False) as worker_client:
        assert worker_client.request(method, "/api/admin/backup" + route, headers=headers).status_code == 403, route
assert len(client.get("/api/admin/backup").json()["categories"]) == 6
catalog = client.get("/api/admin/backup/download?category=catalog")
assert catalog.status_code == 200, catalog.text[:1000] if catalog.status_code != 200 else ""
with ZipFile(io.BytesIO(catalog.content)) as zipped:
    assert set(json.loads(zipped.read("manifest.json"))["categories"]) == {"catalog"}
    assert "data/orders.jsonl" not in zipped.namelist()
full = client.get("/api/admin/backup/download?category=records&category=settings&category=branding&category=galleries&category=catalog&category=reference")
assert full.status_code == 200, full.text[:1000] if full.status_code != 200 else ""
with ZipFile(io.BytesIO(full.content)) as zipped:
    assert "original/9-invoice.html.gz" in zipped.namelist()
    assert "branding/archived-print.css" in zipped.namelist()
    assert "data/staff_sessions.jsonl" not in zipped.namelist()
    assert "data/terminal_print_devices.jsonl" not in zipped.namelist()
    assert b"argon2" not in zipped.read("data/staff_accounts.jsonl")
    assert b"access_mode" not in zipped.read("data/settings.jsonl")
    assert b"legacy-pin" not in zipped.read("data/pos_users.jsonl")
    assert b"customer:1" in zipped.read("data/statement_email_requests.jsonl")
    assert "data/smtp_email_queue.jsonl" not in zipped.namelist()
    assert b'tmr_12345678' in zipped.read('data/stripe_test_reader_actions.jsonl')
    assert b'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' in zipped.read('data/stripe_test_terminal_intents.jsonl')
    assert b'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' in zipped.read('data/stripe_test_terminal_cancellations.jsonl')
    assert b'cs_test_12345678' in zipped.read('data/stripe_test_storefront_sessions.jsonl')
Path("full.zip").write_bytes(full.content)
Path("catalog.zip").write_bytes(catalog.content)
'''
            target_script = r'''
import io
import json
from zipfile import ZipFile
from app import main, staff, statement_email
from contextlib import closing
base = "/api/admin/backup"
full = Path("full.zip").read_bytes()
catalog = Path("catalog.zip").read_bytes()
def preview(data):
    response = client.post(base + "/preview", content=data, headers={"Content-Type": "application/zip"})
    assert response.status_code == 200, response.text
    return response.json()
def restore(query, data, summary=None):
    return client.post(base + "/restore?" + query, content=data, headers={
        "Content-Type": "application/zip", "X-POS-Restore": "replace",
        "X-POS-Backup-Digest": (summary or preview(data))["digest"],
    })
with closing(main.get_rw()) as db, db:
    db.execute("INSERT INTO settings(key,value,label,kind) VALUES ('shop_name','Target shop','Shop name','text')")
    db.execute("INSERT INTO staff_accounts(id,username,name,password_hash,active) VALUES (102,'local-only','Local employee','disabled',0)")
    db.execute("INSERT INTO seq(name,next) VALUES ('invoice_collection_id',999)")
summary = preview(catalog)
assert [part["id"] for part in summary["categories"]] == ["catalog"]
assert restore("category=galleries", catalog, summary).status_code == 409
assert restore("category=catalog", full, summary).status_code == 409
assert restore("category=catalog", catalog).status_code == 200
assert len(client.get("/api/catalog").json()) == 6
with closing(main.get_db()) as db:
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 0
    assert db.execute("SELECT inventory_token FROM catalog WHERE inventory_token='inventory-test-token'").fetchone()[0] == 'inventory-test-token'
    assert db.execute("SELECT catalog_token FROM inventory_consumed_items WHERE request_key='pos:123'").fetchone()[0] == 'inventory-test-token'
    assert db.execute("SELECT value FROM settings WHERE key='shop_name'").fetchone()[0] == "Target shop"
bad = io.BytesIO()
with ZipFile(io.BytesIO(full)) as original, ZipFile(bad, "w") as corrupt:
    for name in original.namelist():
        data = original.read(name)
        if name == "data/gallery_images.jsonl":
            row = json.loads(data)
            row[-1] = {"bytes": "AA=="}
            data = json.dumps(row).encode() + b"\n"
        corrupt.writestr(name, data)
assert restore("category=branding&category=galleries", bad.getvalue()).status_code in {400, 409}
with closing(main.get_db()) as db:
    assert db.execute("SELECT value FROM settings WHERE key='shop_name'").fetchone()[0] == "Target shop"
assert restore("category=galleries", full).status_code == 200
assert client.get("/api/gallery-image/1").headers["content-type"].startswith("image/")
with closing(main.get_db()) as db:
    assert db.execute("SELECT path, length(backup_data) FROM gallery_images").fetchone()[0] == ""
response = restore("category=records&category=branding&category=settings&category=reference", full)
with closing(main.get_rw()) as db:
    assert db.execute("SELECT status FROM stripe_test_reader_actions WHERE attempt_id=?",('a'*32,)).fetchone()[0] == 'uncertain'
    assert db.execute("SELECT reader_state FROM stripe_test_terminal_cancellations WHERE attempt_id=?",('a'*32,)).fetchone()[0] == 'uncertain'
    assert db.execute("SELECT session_id FROM stripe_test_storefront_sessions WHERE attempt_id=?",('c'*32,)).fetchone()[0] == 'cs_test_12345678'
assert response.status_code == 200, response.text
assert response.json()["email_needs_review"] == 2, response.text
assert client.get("/api/admin/backup").status_code == 303
assert client.post("/login", data={"username": "admin", "password": password}).status_code == 303
assert client.get("/api/admin/backup").status_code == 200
website = "/api/admin/storefront"
assert client.get(website).json()["draft"]["shop"]["name"] == "Sample Storefront"
assert client.get(website).json()["has_published"]
assert not client.get(website).json()["enabled"]
preview = client.get(website + "/preview/")
assert preview.status_code == 200 and b"Sample Storefront" in preview.content
batch_key = "a" * 32
status = client.get("/api/email/batches/" + batch_key).json()
assert status["sent"] == ["customer:1"], status
assert status["held"] == ["customer:2"] and status["queued"] == [], status
assert status["uncertain"] == ["customer:3"], status
assert "Verify delivery" in status["issue"], status
assert statement_email.claim_batch(main, batch_key) is None
replayed = client.post("/api/gift-cards/1/redeem", json={"request_key": "b" * 32, "amount": "5"})
assert replayed.status_code == 200 and replayed.json()["balance"] == 30, replayed.text
issue = {"request_key": "c" * 32, "amount": "25", "recipient": "Sample issue replay"}
issued = client.post("/api/gift-cards", json=issue)
assert issued.status_code == 200 and issued.json() == json.loads(Path("issued.json").read_text()), issued.text
cards = client.get("/api/gift-cards").json()["rows"]
assert next(card for card in cards if card["id"] == 1)["balance"] == 30
assert len([card for card in cards if card["recipient"] == issue["recipient"]]) == 1
assert client.get("/api/settings/shop-logo").content.startswith(b"RIFF")
assert client.get("/api/vendor-billing/vendors").json()[0]["name"] == "Sample Floral Supplies"
vendor_report = client.get("/api/vendor-billing/invoices?period=yearly").json()
assert vendor_report["totals"]["total_cents"] == 3000, vendor_report
assert vendor_report["totals"]["paid_cents"] == 1000
original = client.get("/print/9/invoice?format=original")
assert original.status_code == 200 and "Sample original print" in original.text and "color: blue" in original.text, original.text[:300]
with closing(main.get_db()) as db:
    restored_driver = db.execute("SELECT driver FROM dispatch_routes WHERE name='Town'").fetchone()[0]
    assert restored_driver != 102
    assert db.execute("SELECT driver FROM dispatch_attempts WHERE entity_id=9").fetchone()[0] == restored_driver
    assert db.execute("SELECT route FROM dispatch_items WHERE entity_id=9").fetchone()[0] == 1
    assert db.execute("PRAGMA foreign_key_check").fetchone() is None
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 9
    assert tuple(db.execute("SELECT last_four,brand,expiry FROM imported_order_cards WHERE entity_id=9").fetchone()) == ('0024','Visa','0531')
    assert db.execute("SELECT count(*) FROM imported_payment_activity").fetchone()[0] == 2
    assert db.execute("SELECT source_id FROM imported_customer_ids").fetchone()[0] == 301
    assert db.execute("SELECT timeclock_pincode FROM pos_users WHERE entity_id=20").fetchone()[0] is None
    assert tuple(db.execute("""SELECT g.address,g.accuracy,g.captured=c.started-1,g.recorded=c.started
        FROM time_punch_locations g JOIN time_cards c ON c.id=g.card WHERE g.card=1 AND g.action='in'""").fetchone()) == ("12 Example St",9.5,1,1)
    assert tuple(db.execute("""SELECT g.address,g.accuracy,g.captured=c.ended-1,g.recorded=c.ended
        FROM time_punch_locations g JOIN time_cards c ON c.id=g.card WHERE g.card=1 AND g.action='out'""").fetchone()) == ("48 Example St",6.5,1,1)
    assert db.execute("SELECT next FROM seq WHERE name='invoice_collection_id'").fetchone()[0] == 999
    assert db.execute("SELECT username FROM staff_accounts WHERE id=102").fetchone()[0] == "local-only"
    workers = db.execute("SELECT s.active, s.password_hash FROM time_profiles p JOIN staff_accounts s ON p.worker=s.id").fetchall()
    assert len(workers) == 2 and all(tuple(row) == (0, "disabled") for row in workers)
    assert db.execute("SELECT count(*) FROM audit_log WHERE tbl='backup' AND row_id='restore'").fetchone()[0] >= 1
    schedule = db.execute("SELECT id,next_date,anchor_day FROM standing_orders").fetchone()
    assert tuple(schedule)[1:] == ("2027-02-28", 31)
generated = client.post(f"/api/standing-orders/{schedule['id']}/generate", json={"next_date": schedule["next_date"]})
assert generated.status_code == 200 and generated.json()["next_date"] == "2027-03-31", generated.text
'''
            working = Path.cwd()
            for database, script in ((source, source_script), (target, target_script)):
                subprocess.run([sys.executable, "-c", first_run + script], cwd=root, check=True, timeout=45,
                               env={**environment, "POS_DB": str(database), "PYTHONPATH": str(working)})

    def test_zip_rejects_unexpected_entries_and_missing_category_tables(self):
        from app import backup_restore
        manifest = {"format": backup_restore.FORMAT, "created_at": "2026-01-01T00:00:00+00:00", "categories": {
            "catalog": {"files": [], "tables": {}}}}
        output = io.BytesIO()
        with ZipFile(output, "w") as archive:
            archive.writestr(backup_restore.MANIFEST, json.dumps(manifest))
            archive.writestr("../unexpected.txt", "ignored")
        with ZipFile(output) as archive:
            with self.assertRaises(backup_restore.BackupError):
                backup_restore.read_manifest(archive)
