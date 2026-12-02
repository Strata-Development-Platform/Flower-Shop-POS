from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from src.init_clean import initialize


class CleanInstallTest(unittest.TestCase):
    def test_initialize_new_database_and_never_replace_existing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "pos.sqlite"
            initialize(path)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 0)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            with self.assertRaises(FileExistsError):
                initialize(path)

    def test_optional_sample_contains_only_fictional_records(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sample.sqlite"
            initialize(path, sample=True)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT email FROM customers WHERE customer_id=1").fetchone()[0], "customer@example.invalid")
                self.assertEqual(db.execute("SELECT count(*) FROM catalog").fetchone()[0], 6)
                self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 9)

    def test_setup_login_backup_and_restart_in_isolated_process(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            database = root / "pos.sqlite"
            initialize(database, sample=True)
            env = {**os.environ, "POS_DB": str(database), "POS_SECRET": str(root / "secret"),
                   "POS_HASH": str(root / "hash"), "POS_INITIAL_PASSWORD_FILE": str(root / "initial")}
            script = r'''
import os, sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app
database = Path(os.environ["POS_DB"])
initial = Path(os.environ["POS_INITIAL_PASSWORD_FILE"])
with TestClient(app, base_url="https://pos.example.test", follow_redirects=False) as client:
    assert client.get("/setup/network").status_code == 200
    password = initial.read_text().strip()
    assert client.post("/setup/network", data={"username": "admin", "password": password, "access_mode": "https"}).status_code == 303
    assert client.post("/login", data={"username": "admin", "password": password}).headers["location"] == "/password/change"
    assert client.post("/password/change", data={"current_password": password, "password": "Test password 12345", "confirmation": "Test password 12345"}).status_code == 303
    for endpoint in ("/api/orders", "/api/search?q=Sample", "/api/shortcuts", "/api/cms/pages", "/api/email-campaigns",
                     "/api/delivery-charges", "/api/pos-users", "/api/reports/accounts-receivable", "/api/reports/payment-types",
                     "/api/reports/imported-payments", "/api/reports/mileage", "/api/collections", "/api/production",
                     "/api/deliveries?date=2026-01-01", "/api/proposals", "/api/proposal/1/sections", "/api/timeclock/dashboard",
                     "/api/timeclock/settings", "/api/gift-cards", "/api/galleries", "/api/feedback",
                     "/api/settings/terminal-printers", "/print/proposal/1/contract"):
        response = client.get(endpoint)
        assert response.status_code == 200, (endpoint, response.status_code, response.text)
    cards = "/api/gift-cards"
    auto_request = {"amount": "25.00", "recipient": "Issue retry buyer", "request_key": "a" * 32}
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post(cards, json=auto_request), range(2)))
    assert all(response.status_code == 200 for response in responses), [r.text for r in responses]
    original_card = responses[0].json()
    assert responses[1].json() == original_card, [r.text for r in responses]
    assert client.post(cards, json={**auto_request, "amount": "26.00"}).status_code == 409
    assert client.post(cards, json={**auto_request, "request_key": "invalid"}).status_code == 400
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(*),sum(balance) FROM gift_cards WHERE recipient='Issue retry buyer'").fetchone() == (1, 25)
    issued = client.post(cards, json={"code": "CHANGE-TEST", "amount": "0.30"})
    assert issued.status_code == 200, issued.text
    card_id = issued.json()["id"]
    duplicate = client.post(cards, json={"code": "CHANGE-TEST", "amount": "99"})
    assert duplicate.status_code == 409 and "already in use" in duplicate.json()["error"], duplicate.text
    redeem = f"{cards}/{card_id}/redeem"
    first = {"amount": "0.10", "request_key": "1" * 32}
    assert client.post(redeem, json={"amount": "0.10"}).status_code == 400
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: client.post(redeem, json=first).json(), range(2)))
    assert results == [{"ok": True, "balance": 0.20}] * 2, results
    assert client.post(redeem, json={**first, "amount": "0.20"}).status_code == 409
    assert client.post(f"{cards}/1/redeem", json=first).status_code == 409
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT amount,balance FROM gift_cards WHERE id=?", (card_id,)).fetchone() == (0.30, 0.20)
        db.execute("UPDATE gift_cards SET balance=? WHERE id=?", (0.30 - 0.10, card_id))
    final = client.post(redeem, json={"amount": "0.20", "request_key": "2" * 32})
    assert final.json() == {"ok": True, "balance": 0}, final.text
    assert client.post(redeem, json=first).json() == {"ok": True, "balance": 0.20}
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT balance FROM gift_cards WHERE id=?", (card_id,)).fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM audit_log WHERE tbl='gift_cards' AND field='redeem'").fetchone()[0] == 2
backup = database.with_name("backup.sqlite")
with sqlite3.connect(database) as source, sqlite3.connect(backup) as target:
    source.backup(target)
with sqlite3.connect(backup) as restored:
    assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert restored.execute("SELECT count(*) FROM customers").fetchone()[0] == 4
    assert restored.execute("PRAGMA foreign_key_check").fetchall() == []
    restored.execute("DROP TABLE checkout_refunds")
with TestClient(app, base_url="https://pos.example.test", follow_redirects=False) as client:
    assert client.post("/login", data={"username": "admin", "password": "Test password 12345"}).status_code == 303
    assert client.get("/api/orders").status_code == 200
'''
            subprocess.run([sys.executable, "-c", script], env=env, check=True, timeout=30)
            restored_env = {**env, "POS_DB": str(root / "backup.sqlite")}
            restored_script = r'''
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app, base_url="https://pos.example.test", follow_redirects=False) as client:
    assert client.post("/login", data={"username": "admin", "password": "Test password 12345"}).status_code == 303
    assert client.get("/api/orders").status_code == 200
import sqlite3, os
with sqlite3.connect(os.environ["POS_DB"]) as db:
    assert db.execute("SELECT count(*) FROM checkout_refunds").fetchone()[0] == 0
    assert db.execute("SELECT sum(amount) FROM payments").fetchone()[0] == 219
'''
            subprocess.run([sys.executable, "-c", restored_script], env=restored_env, check=True, timeout=30)

    def test_demo_requires_reserved_database_and_blocks_integrations_and_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            database = root / "demo.sqlite"
            initialize(database, demo=True)
            normal = initialize(root / "normal.sqlite", sample=True)
            env = {**os.environ, "POS_DEMO": "1", "POS_DB": str(database),
                   "POS_SECRET": str(root / "secret"), "POS_HASH": str(root / "hash"),
                   "POS_INITIAL_PASSWORD_FILE": str(root / "initial")}
            script = r'''
import os
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app, base_url="https://demo.example.test", follow_redirects=False) as client:
    assert "Open demo" in client.get("/login").text
    assert client.post("/demo/start").status_code == 303
    assert "Fictional data" in client.get("/").text
    assert client.get("/api/staff/session").json()["admin"] is False
    assert client.get("/api/orders").json()["total"] == 7
    assert client.get("/api/collections").json()["total_amount"] == 199
    assert client.get("/print/1/ticket?format=current").status_code == 200
    assert client.get("/print/1/invoice?format=original").status_code == 403
    for path in ("/api/orders", "/api/order/1/refund", "/api/terminal-print/jobs",
                 "/api/settings/smtp-test", "/api/delivery/quote", "/login"):
        assert client.post(path, json={}).status_code == 403, path
    assert client.get("/api/admin/staff").status_code == 403
    assert client.post("/logout").status_code == 303
assert not Path(os.environ["POS_INITIAL_PASSWORD_FILE"]).exists()
'''
            subprocess.run([sys.executable, "-c", script], env=env, check=True, timeout=30)
            rejected = '''
from fastapi.testclient import TestClient
from app.main import app
with TestClient(app, base_url="https://demo.example.test") as client:
    assert client.get("/login").status_code == 503
'''
            for settings in ({"POS_DB": str(normal)}, {"POS_DEMO": "0"}):
                subprocess.run([sys.executable, "-c", rejected], env={**env, **settings}, check=True, timeout=30)
