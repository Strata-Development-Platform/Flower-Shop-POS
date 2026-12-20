"""Exercise the public shop and staff queue together on isolated sample databases."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from src.init_clean import initialize


class DemoStorefrontTest(unittest.TestCase):
    def run_sample(self, script, *, readonly=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = initialize(root / "sample.sqlite", sample=True, demo=readonly)
            if not readonly:
                with sqlite3.connect(db) as con:
                    con.execute("INSERT INTO settings(key,value,label,kind) VALUES ('access_mode','https','Network access','text')")
                    con.execute("""INSERT INTO staff_accounts(username,name,password_hash,company_role)
                                   VALUES ('fixture','Fixture','disabled','owner')""")
            env = dict(os.environ, POS_DB=str(db), POS_DEMO=str(int(readonly)), POS_SECRET=str(root / "secret"),
                       POS_HASH=str(root / "hash"), POS_INITIAL_PASSWORD_FILE=str(root / "initial"))
            subprocess.run([sys.executable, "-c", SETUP + script], check=True, env=env,
                           cwd=Path(__file__).resolve().parents[1])

    def test_public_routes_require_writable_sample_and_demo_hostname(self):
        self.run_sample("""
    home = client.get("/")
    assert home.status_code == 200 and 'Previous theme' in home.text and 'Next theme' in home.text
    assert home.text.count('data-home=') == 5 and 'href="/pos"' in home.text
    assert home.headers["x-robots-tag"] == "noindex, nofollow"
    assert client.get("/robots.txt").text.endswith("Disallow: /\\n")
    assert client.get("/pos").headers["location"] == "/login?next=/pos"
    assert "View the demo storefront" in client.get("/login").text
    assert client.get("/api/web-orders").status_code == 303
    assert client.get("/catalog?theme=velvet").headers["location"] == "/catalog/?theme=velvet"
    assert "Garden Roses" in client.get("/catalog/").text
    assert 'data-storefront-add' in client.get("/products/roses/").text
    assert 'Send demo order to POS' in client.get("/checkout/").text
    assert client.get("/checkout/payment/context").status_code == 404
    assert client.post("/checkout/payment/submit", json={}).status_code == 404
    assert client.post("/checkout/estimate", json={}).status_code == 404
    assert client.get("http://" + host + "/").status_code == 403
    assert client.get("https://other.example.test/").headers["location"] == "/login"
    assert not client.post("https://other.example.test/" + submit.lstrip("/"), json={}).is_success
    with main.get_rw() as db:
        db.execute("DELETE FROM meta WHERE k='sample'")
    assert client.get("/").headers["location"] == "/login"
    assert not client.post(submit, json={}).is_success
    assert "View the demo storefront" not in client.get("/login").text
""")

    def test_readonly_visitor_stays_readonly(self):
        self.run_sample("""
    assert client.get("/").headers["location"] == "/login"
    assert "Open demo" in client.get("/login").text
    assert client.post(submit, json={}).status_code == 403
""", readonly=True)

    def test_checkout_and_staff_decisions(self):
        self.run_sample("""
    with main.get_db() as db:
        day = main.demo_storefront.today(db).isoformat()
        count = db.execute("SELECT count(*) FROM orders").fetchone()[0]
    roses = dict(product="roses", size=-1, variant="", unit_cents=4900, quantity=2)
    body = dict(items=[roses], request_key="a"*32, fulfillment="delivery", date=day,
                amount_cents=11286, message="Thinking of you.", occasion="Birthday",
                email="ignored@example.org", name="ignored", address="ignored", instructions="ignored",
                delivery_charge="0", payment={"method":"cash"}, sender_phone="ignored")
    quote = client.post(estimate, json=body).json()
    assert quote == dict(subtotal_cents=9800, delivery_cents=800, tax_cents=686, fee_cents=0, amount_cents=11286), quote
    assert client.post(submit, json=body, headers={"Origin":"https://other.example.test"}).status_code == 403
    for override in [dict(items=[]), dict(items=[dict(roses, unit_cents=100)]), dict(items=[dict(roses, product="unknown")]),
                     dict(amount_cents=1), dict(date="1999-01-01"), dict(message="ignored"), dict(request_key="bad")]:
        assert client.post(submit, json={**body, **override}).status_code == 400
    with main.get_db() as db:
        assert not db.execute("SELECT 1 FROM storefront_requests").fetchone()
    for _ in range(2):
        result = client.post(submit, json=body)
        assert result.json() == {"reference":"A"*12, "amount_cents":11286}, result.text
    assert client.post(submit, json=dict(body, occasion="Thank You")).status_code == 409
    pickup = dict(body, request_key="b"*32, fulfillment="pickup", time="15:00", amount_cents=10486)
    assert client.post(estimate, json=pickup).json()["delivery_cents"] == 0
    assert client.post(submit, json=pickup).status_code == 200
    with main.get_rw() as db:
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == count
        assert db.execute("SELECT count(*) FROM storefront_requests").fetchone()[0] == 2
        client.cookies.set(main.COOKIE, main.staff.new_session(db, 101, 600))
    assert client.get("/login").headers["location"] == "/pos"
    assert "Bellflower" in client.get("/").text
    assert client.get("/pos?notification=web-orders").status_code == 200
    assert len(client.get("/api/web-orders?alerts=true").json()["rows"]) == 2
    rows = {row["key"]: row for row in client.get("/api/web-orders").json()["rows"]}
    assert rows["a"*32]["status"] == "pending" and rows["a"*32]["source"] == "request"
    details = rows["a"*32]["details"]
    assert details["demo_storefront"] and details["totals"] == quote and "ignored" not in str(details)
    assert not rows["b"*32]["details"]["recipient"]
    review = "/api/web-orders/request/"
    result = client.post(review + "a"*32, json=dict(action="accept"))
    assert result.json()["status"] == "accepted", result.text
    assert client.post(review + "a"*32, json=dict(action="accept")).status_code == 409
    assert client.post(review + "b"*32, json=dict(action="reject", reason="Demo")).is_success
    assert not client.get("/api/web-orders?alerts=true").json()["rows"]
    with main.get_db() as db:
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == count + 1
        order = db.execute("SELECT * FROM orders WHERE entity_id=?", (result.json()["order_id"],)).fetchone()
        assert order["customer_name"] == "Demo Customer" and order["card_message"] == body["message"]
        assert not order["total_paid"] and order["grand_total"] == 112.86 and order["delivery_charge"] == 8
        holds = dict(db.execute("SELECT request_key,state FROM inventory_reservations"))
        assert holds["web:" + "a"*32] == "consumed" and holds["web:" + "b"*32] == "released"
        for table in ("storefront_payment_sessions", "gateway_payment_attempts", "smtp_email_queue", "storefront_reviews"):
            assert not db.execute("SELECT 1 FROM " + table).fetchone(), table
""")


SETUP = """
from fastapi.testclient import TestClient
from app import main
host = "demo-shop.stratadevplatform.com"
estimate, submit = "/checkout/demo/estimate", "/checkout/demo/order"
with TestClient(main.app, base_url="https://" + host, follow_redirects=False) as client:
"""
