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
main.PRINTS.mkdir()
(main.PRINTS / "9-invoice.html.gz").write_bytes(gzip.compress(b'<link href="print.css"><p>Sample original print</p>'))
(main.PRINTS / "archived-print.css").write_text("p { color: blue; }")
img = (main.APP / "static" / "flowers" / "counter.webp").read_bytes()
assert client.post("/api/settings/shop-logo", content=img).status_code == 200
with closing(main.get_rw()) as db, db:
    db.execute("UPDATE orders SET source='archive' WHERE entity_id=9")
    db.execute(backup_schema.OPTIONAL["imported_customer_ids"])
    db.execute("INSERT INTO imported_customer_ids SELECT 301, min(customer_id) FROM customers")
    db.execute("INSERT INTO pos_users(entity_id,name,timeclock_pincode) VALUES (20,'Imported worker','legacy-pin')")
    worker = staff.new_session(db, 102, 600)
    db.execute("UPDATE settings SET value='Backup shop' WHERE key='shop_name'")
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
Path("full.zip").write_bytes(full.content)
Path("catalog.zip").write_bytes(catalog.content)
'''
            target_script = r'''
import io
import json
from zipfile import ZipFile
from app import main, staff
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
assert response.status_code == 200, response.text
assert client.get("/api/admin/backup").status_code == 303
assert client.post("/login", data={"username": "admin", "password": password}).status_code == 303
assert client.get("/api/admin/backup").status_code == 200
assert client.get("/api/settings/shop-logo").content.startswith(b"RIFF")
assert client.get("/api/vendor-billing/vendors").json()[0]["name"] == "Sample Floral Supplies"
vendor_report = client.get("/api/vendor-billing/invoices?period=yearly").json()
assert vendor_report["totals"]["total_cents"] == 3000, vendor_report
assert vendor_report["totals"]["paid_cents"] == 1000
original = client.get("/print/9/invoice?format=original")
assert original.status_code == 200 and "Sample original print" in original.text and "color: blue" in original.text, original.text[:300]
with closing(main.get_db()) as db:
    assert db.execute("PRAGMA foreign_key_check").fetchone() is None
    assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == 9
    assert db.execute("SELECT count(*) FROM imported_payment_activity").fetchone()[0] == 2
    assert db.execute("SELECT source_id FROM imported_customer_ids").fetchone()[0] == 301
    assert db.execute("SELECT timeclock_pincode FROM pos_users WHERE entity_id=20").fetchone()[0] is None
    assert db.execute("SELECT next FROM seq WHERE name='invoice_collection_id'").fetchone()[0] == 999
    assert db.execute("SELECT username FROM staff_accounts WHERE id=102").fetchone()[0] == "local-only"
    workers = db.execute("SELECT s.active, s.password_hash FROM time_profiles p JOIN staff_accounts s ON p.worker=s.id").fetchall()
    assert len(workers) == 2 and all(tuple(row) == (0, "disabled") for row in workers)
    assert db.execute("SELECT count(*) FROM audit_log WHERE tbl='backup' AND row_id='restore'").fetchone()[0] >= 1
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
