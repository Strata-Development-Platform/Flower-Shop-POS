"""Signed-in review and public checkout use a disposable shop, local queue and mock gateway."""

import json
import unittest
from datetime import date, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from test_retail_register import RegisterFixture


class RequestTest(RegisterFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.setup_register()
        self.visitor = self.client()
        self.origin = str(self.owner.base_url).rstrip("/")
        self.links = self.main.payment_requests
        self.gateway = Mock(merchant_id="123456")
        self.evidence = {}

        def authorize(**values):
            ref = str(len(self.evidence) + 1).zfill(12)
            self.evidence[ref] = dict(
                merchid="123456",
                retref=ref,
                respstat="A",
                setlstat="Accepted",
                orderid=values["order_id"],
                amount=f"{values['cents'] / 100:.2f}",
            )
            return self.evidence[ref]

        self.gateway.authorize.side_effect = authorize
        self.gateway.inquire.side_effect = self.evidence.get
        self.enterContext(
            patch.object(self.main, "CARDPOINTE_CONFIG", Path(self.main.DB).with_name("gateway"))
        )
        self.enterContext(patch.object(self.main, "production_gateway", return_value=self.gateway))
        self.enabled = self.enterContext(
            patch.object(self.main, "cardpointe_storefront_enabled", return_value=True)
        )
        self.enterContext(
            patch.object(
                self.main,
                "cardpointe_storefront_activation_status",
                return_value={"site": "fixture", "merchant_id": "123456"},
            )
        )
        self.enterContext(patch.object(self.main.statement_email, "dispatch"))
        self.post(
            self.owner,
            "/api/settings",
            dict(
                smtp_enabled="1",
                smtp_host="smtp.example.test",
                smtp_from_address="shop@example.test",
                credit_card_fee_enabled="1",
                credit_card_fee_rate="3",
            ),
        )
        self.config = dict(
            action="settings", origin=self.origin, enabled=True, days=30, partial=True, statements=False
        )
        self.manage(self.config)

    def manage(self, body, code=200):
        return self.post(self.owner, "/api/payment-requests", body, code)

    def account(self):
        sale = self.post(
            self.owner,
            "/api/orders",
            dict(
                charge_to_house_account=True,
                delivery_charge="0",
                new_customer=dict(name="Family", email="client@example.test"),
                items=[dict(name="Flowers", price="20")],
            ),
        )
        self.cid = self.get(self.owner, f"/api/order/{sale['entity_id']}")["customer_id"]
        self.path = "/api/receivables/email"
        self.scope = dict(account_keys=["customer:" + str(self.cid)])
        return sale["entity_id"]

    def proposal(self, applies=True):
        with self.main.get_rw() as db, db:
            db.execute("""INSERT INTO proposals(entity_id,source,type,title,grand_total,total_paid_amount,location_id,status)
                VALUES(77,'clone','event','Wedding',100,0,1,102)""")
            row = db.execute("SELECT * FROM proposals WHERE entity_id=77").fetchone()
            contract = self.main.proposal_contract(db, row)
            contract["customer"].update(company="", email="client@example.test", name="Client")
            contract.update(
                terms="Fixture terms",
                deposit=self.main.proposal_contracts.deposit_terms(
                    dict(kind="deposit", amount="25.00", apply_to_total=applies)
                ),
            )
            self.main.proposal_contracts.save_contract(db, 77, contract)
        self.path = "/api/proposal/77/email"
        self.scope = {}

    def email(self, **options):
        body = dict(**self.scope, payment_request=options)
        preview = self.post(self.owner, self.path + "/preview", body)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM payment_requests").fetchone()[0], 0)
        key = uuid4().hex
        payload = dict(**body, digest=preview["digest"], request_key=key)
        self.post(self.owner, self.path + "/send", payload)
        self.post(self.owner, self.path + "/send", payload)
        with self.main.get_db() as db:
            self.r = dict(db.execute("SELECT * FROM payment_requests ORDER BY due").fetchone())
            self.msg = BytesParser(policy=policy.default).parsebytes(
                db.execute("SELECT message FROM smtp_email_queue WHERE request_key=?", (key,)).fetchone()[0]
            )
            self.secret = self.links.token(self.main, self.r)
            if self.r["state"] == "active":
                self.assertIn(self.secret, self.msg.get_body(("plain",)).get_content())

    def public(self, action="open", code=200, **body):
        res = self.visitor.post(
            "/api/pay-request",
            headers={"origin": self.origin},
            json=dict(secret=self.secret, action=action, **body),
        )
        self.assertEqual(res.status_code, code, res.text[:500])
        return res.json()

    def prepare(self, amount, selected=None):
        data = dict(amount=amount, selected=selected)
        quote = self.public("quote", **data)
        return dict(
            **data,
            review=quote["review"],
            key="link_" + uuid4().hex,
            token="9111111111111111",
            expiry="0129",
            billing=dict(
                name="Client",
                address="10 Test Drive",
                city="Sample",
                region="SC",
                postal="29115",
                country="US",
            ),
        )

    def test_account_partial_replay_and_live_balance(self):
        eid = self.account()
        self.email(partial=True)
        self.assertIn("statement", self.r["document"].lower())
        self.assertEqual(self.public()["due"], 2140)
        body = self.prepare(1000, [eid])
        result = self.public("pay", **body)
        self.assertEqual(result["total"], 1032)
        self.assertEqual(result, self.public("pay", **body))
        self.assertEqual(self.gateway.authorize.call_count, 1)
        self.assertTrue(self.gateway.authorize.call_args.kwargs["ecommerce"])
        self.assertEqual(self.public()["due"], 1140)
        stale = self.prepare(1140)
        path = f"/api/collections/accounts/{self.cid}"
        cash = dict(method="cash", amount="5", request_key=uuid4().hex)
        q = self.post(self.owner, path + "/quote", cash)
        self.post(self.owner, path, dict(**cash, quote_hash=q["quote_hash"]))
        self.public("pay", 409, **stale)
        self.assertEqual(self.public()["due"], 640)
        self.assertEqual(self.gateway.authorize.call_count, 1)
        self.public("pay", **self.prepare(640))
        self.assertEqual(self.get(self.owner, path)["payable_balance"], 0)
        self.assertEqual(self.public()["due"], 0)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM smtp_email_queue").fetchone()[0], 3)
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM gateway_payment_attempts WHERE ledger_key LIKE 'account:%'"
                ).fetchone()[0],
                2,
            )

    def test_deposit_requires_signature_and_credits_principal_only(self):
        self.proposal()
        self.email(kind="deposit", accept=True)
        self.assertTrue(self.public()["accept"])
        body = self.prepare(2500)
        self.public("pay", 409, **body)
        self.assertFalse(self.gateway.authorize.called)
        result = self.public("pay", signer="Jane Customer", agree=True, **body)
        self.assertEqual(result["total"], 2575)
        with self.main.get_db() as db:
            self.assertEqual(
                tuple(
                    db.execute("SELECT total_paid_amount,status FROM proposals WHERE entity_id=77").fetchone()
                ),
                (25, 100),
            )
            self.assertEqual(db.execute("SELECT signer FROM request_payments").fetchone()[0], "Jane Customer")
            events = list(self.main.payment_type_report.proposal_activity(db, None, None, 1))
            self.assertEqual([row[5] for row in events if row[1] == "Proposal 77"], [2575])
        self.assertEqual(self.public()["due"], 0)

    def test_separate_deposit_waiver_and_revision_check(self):
        self.proposal(False)
        self.email(kind="deposit", waive=True)
        result = self.public("pay", **self.prepare(2500))
        self.assertEqual(result["total"], 2500)
        with self.main.get_db() as db:
            self.assertEqual(
                db.execute("SELECT total_paid_amount FROM proposals WHERE entity_id=77").fetchone()[0], 0
            )

    def test_private_contribution_and_cancellation(self):
        self.proposal()
        self.scope["recipient_email"] = "payer@example.test"
        self.email(private=True, cents=1000)
        self.assertFalse(self.r["document"])
        self.assertEqual(self.public()["due"], 1000)
        self.public("document", 409)
        self.public("quote", 409, amount=999)
        self.manage(dict(id=self.r["id"], action="cancel"))
        self.public(code=409)

    def test_schedule_is_queued_once_and_never_autocharges(self):
        self.proposal()
        day = date.fromisoformat(self.get(self.owner, "/api/payment-requests")["today"])
        self.email(schedule=[dict(date=(day + timedelta(days=i)).isoformat(), cents=4000) for i in (1, 2)])
        self.public(code=409)
        with patch.object(self.links, "today", return_value=day + timedelta(days=1)):
            self.links.tick(self.main)
            self.links.tick(self.main)
            self.assertEqual(self.public()["due"], 4000)
            with self.main.get_db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM smtp_email_queue").fetchone()[0], 2)
        self.assertFalse(self.gateway.authorize.called)

    def test_permissions_disabled_identity_and_stale_document(self):
        self.proposal()
        self.email()
        self.enabled.return_value = False
        self.public(code=409)
        self.enabled.return_value = True
        self.assertEqual(
            self.visitor.post("/api/pay-request", json={"secret": self.secret, "action": "open"}).status_code,
            403,
        )
        original = self.secret
        self.secret = self.secret[:-1] + ("f" if self.secret[-1] != "f" else "1")
        self.public(code=409)
        self.secret = original
        with self.main.get_rw() as db, db:
            db.execute("UPDATE proposals SET grand_total=80 WHERE entity_id=77")
        self.public(code=409)
        self.assertFalse(self.gateway.authorize.called)

    def test_interrupted_submission_prevents_parallel_collection_and_verifies_once(self):
        self.account()
        self.email(partial=True)
        body = self.prepare(700)
        self.gateway.inquire.side_effect = self.main.cardpointe.GatewayUncertain()
        self.assertEqual(self.public("pay", **body)["status"], "pending")
        self.assertEqual(self.public("pay", **body)["status"], "pending")
        self.assertTrue(self.public()["pending"])
        self.public("quote", 409, amount=700)
        self.post(
            self.owner, f"/api/collections/accounts/{self.cid}/quote", dict(amount="1", method="cash"), 409
        )
        self.manage(dict(action="cancel", id=self.r["id"]), 409)
        self.gateway.inquire.side_effect = self.evidence.get
        self.assertEqual(self.manage(dict(action="verify", id=self.r["id"]))["status"], "paid")
        self.assertEqual(self.public()["due"], 1440)
        self.assertEqual(self.gateway.authorize.call_count, 1)
        self.assertEqual(self.public("pay", **body)["status"], "paid")

    def test_declined_payment_can_be_replaced_and_no_old_reference_charges(self):
        self.proposal()
        self.email()
        body = self.prepare(10000)
        self.gateway.inquire.side_effect = lambda ref: dict(
            self.evidence[ref], respstat="C", setlstat="Declined"
        )
        self.assertEqual(self.public("pay", **body)["status"], "declined")
        self.assertEqual(self.public("pay", **body)["status"], "declined")
        self.gateway.inquire.side_effect = self.evidence.get
        self.assertEqual(self.public("pay", **self.prepare(10000))["status"], "paid")
        self.assertEqual(self.gateway.authorize.call_count, 2)

    def test_closed_by_other_payment_waiver_expiration_and_unauthorized_controls(self):
        self.account()
        self.email(partial=True, waive=True)
        self.assertEqual(self.public("quote", amount=2140)["total"], 2140)
        sales, _, _ = self.add_staff("paylinksales", [(1, "sales")])
        self.post(sales, "/api/payment-requests", self.config, 409)
        self.post(sales, "/api/payment-requests", dict(action="copy", id=self.r["id"]), 409)
        self.manage(dict(action="resend", id=self.r["id"]), 409)
        with self.main.get_rw() as db, db:
            db.execute("UPDATE smtp_email_queue SET state='sent'")
        self.manage(dict(action="resend", id=self.r["id"]))
        with patch.object(
            self.links, "today", return_value=date.fromisoformat(self.r["expires"]) + timedelta(days=1)
        ):
            self.public(code=409)
        path = f"/api/collections/accounts/{self.cid}"
        cash = dict(method="cash", amount="21.40", request_key=uuid4().hex)
        q = self.post(self.owner, path + "/quote", cash)
        self.post(self.owner, path, dict(**cash, quote_hash=q["quote_hash"]))
        self.assertEqual(self.public()["due"], 0)
        self.public("quote", 409, amount=1)
        self.assertFalse(self.gateway.authorize.called)

    def test_batch_creates_distinct_links_and_blocks_mutated_preview(self):
        self.account()
        self.post(
            self.owner,
            "/api/orders",
            dict(
                charge_to_house_account=True,
                delivery_charge="0",
                new_customer=dict(name="Other", email="other@example.test", phone="8035559998"),
                items=[dict(name="Lilies", price="60")],
            ),
        )
        self.scope = dict(all_open=True, include_unpaid_invoices=True)
        body = dict(**self.scope, payment_request={"waive": True})
        q = self.post(self.owner, self.path + "/preview", body)
        self.post(
            self.owner,
            self.path + "/send",
            dict(**self.scope, payment_request={"waive": False}, request_key=uuid4().hex, digest=q["digest"]),
            409,
        )
        self.email(partial=True)
        with self.main.get_db() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM payment_requests")]
            self.assertEqual(len(rows), 2)
            self.assertNotEqual(self.links.token(self.main, rows[0]), self.links.token(self.main, rows[1]))
            self.assertEqual(
                sum(bool(json.loads(x[0])[2]) for x in db.execute("SELECT documents FROM smtp_email_queue")),
                2,
            )

    def test_new_invoices_are_never_charged_through_an_older_link(self):
        eid = self.account()
        self.email(partial=True)
        new = self.post(
            self.owner,
            "/api/orders",
            dict(
                charge_to_house_account=True,
                delivery_charge="0",
                customer_id=self.cid,
                items=[dict(name="Lilies", price="30")],
            ),
        )
        self.assertEqual([i["entity_id"] for i in self.public()["invoices"]], [eid])
        self.public("quote", 409, amount=500, selected=[new["entity_id"]])
        self.assertFalse(self.gateway.authorize.called)
