"""Split tender must preserve one invoice and one ledger entry per confirmed payment."""

import unittest
from unittest.mock import patch
from uuid import uuid4

import test_cardpointe_pos_checkout as cards
from test_retail_register import RegisterFixture


class SplitTest(RegisterFixture, unittest.TestCase):
    def start(self, **options):
        self.setup_register()
        body = self.payload(self.cart(**options), method="split", expected_payment_total="0")
        result = self.post(self.owner, "/api/register/checkout", body)
        self.assertEqual(result, self.post(self.owner, "/api/register/checkout", body))
        self.eid = result["entity_id"]
        self.path = f"/api/orders/{self.eid}/split-quote"
        return self.state()

    def state(self):
        return self.post(self.owner, self.path, {})

    def part(self, method, cents, **extras):
        body = dict(payment=dict(method=method, amount=f"{cents / 100:.2f}"), **extras)
        q = self.post(self.owner, self.path, body)
        return dict(
            **body,
            items=[],
            split_order_id=self.eid,
            split_total=q["total"],
            split_paid=q["paid"],
            split_fee=q["fee"],
            split_fee_tax=q["fee_tax"],
            expected_payment_total=q["charge"] / 100,
            request_key=f"sp{self.eid}_" + uuid4().hex,
        )

    def pay(self, body, code=200):
        r = self.owner.post("/api/orders", json=body)
        self.assertEqual(r.status_code, code, r.text)
        return r.json()

    def test_mixed_tenders_retry_stale_balance_and_cash_change(self):
        state = self.start()
        stale = self.part("credit_card", 100, external_card_confirmed=True)
        cash = self.part("cash", 300, cash_received="10.00", payer="Mary")
        result = self.pay(cash)
        self.assertEqual(result["change_cents"], 700)
        self.assertEqual(result, self.pay(cash))
        self.pay(stale, 409)
        self.pay(dict(cash, payer="Other"), 409)
        self.post(self.owner, self.path, {"payment": {"method": "check", "amount": "1"}}, 409)
        for check in ("0003", "0072"):
            self.pay(self.part("check", 200, check_number=check))
        self.pay(self.part("credit_card", 300), 409)
        self.pay(self.part("credit_card", 300, external_card_confirmed=True))
        self.pay(self.part("credit_card", state["due"] - 1000, external_card_confirmed=True))
        final = self.state()
        self.assertEqual(final["due"], 0)
        self.assertEqual(final["paid"], state["total"])
        self.assertEqual(
            [p["label"] for p in final["payments"]],
            ["Cash", "Check #0003", "Check #0072", "Credit", "Credit"],
        )
        self.post(self.owner, self.path, {"payment": {"method": "cash", "amount": "1"}}, 409)
        with self.main.get_db() as db:
            entries = self.main.financials.OrderLedger(db).entries
            self.assertEqual(entries[self.eid]["paid"], state["total"])
            self.assertEqual(entries[self.eid]["due"], 0)
            self.assertEqual(len(self.main.order_refunds.refundable(db, self.eid, 1)), 5)
            report = self.main.payment_type_report.report(db, self.main.financials.OrderLedger(db), {}, 1)
            values = {row["code"]: row["net_received"] for row in report["summary"]}
            self.assertEqual([values[k] for k in ("cash", "check", "credit_card")], [3, 4, 14.4])
            self.assertNotIn("split", values)

    def test_selected_return_only_credits_the_original_tender(self):
        self.start()
        cash = self.pay(self.part("cash", 600))
        check = self.pay(self.part("check", self.state()["due"], check_number="034"))
        url = f"/api/order/{self.eid}/refund"
        body = dict(
            payment_id=check["payment_id"], cents=200, reason="Partial refund", request_key=uuid4().hex
        )
        self.post(self.owner, url, body)
        self.assertTrue(self.post(self.owner, url, body)["replayed"])
        detail = self.get(self.owner, f"/api/order/{self.eid}")
        refundable = {p["id"]: p for p in detail["checkout_refundable"]}
        self.assertEqual(refundable[cash["payment_id"]]["remaining_cents"], 600)
        self.assertIn("034", refundable[check["payment_id"]]["label"])
        self.assertEqual(refundable[check["payment_id"]]["remaining_cents"], 1340)
        self.post(self.owner, url, dict(body, cents=1341, request_key=uuid4().hex), 409)

    def test_account_group_queues_one_receipt_and_keeps_individual_payments(self):
        self.setup_register()
        self.post(
            self.owner,
            "/api/settings",
            dict(
                auto_email_receipts="1",
                smtp_enabled="1",
                smtp_host="smtp.example.test",
                smtp_from_address="shop@example.test",
                credit_card_fee_enabled="1",
                credit_card_fee_rate="3",
            ),
        )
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
        eid = sale["entity_id"]
        cid = self.get(self.owner, f"/api/order/{eid}")["customer_id"]
        endpoint = f"/api/collections/accounts/{cid}"
        group = "sg_" + uuid4().hex + "_"
        with patch.object(self.main.statement_email, "enqueue_request") as queue:
            for index, method in enumerate(("check", "credit_card")):
                value = 1000 if not index else 1140
                body = dict(
                    method=method,
                    amount=value / 100,
                    request_key=group + ("end_" if index else "add_") + uuid4().hex,
                    invoice_allocations=[dict(entity_id=eid, cents=value)],
                    payer="Family member",
                )
                if index:
                    body.update(waive_credit_card_fee=True, external_card_confirmed=True)
                else:
                    body.update(check_number="0019")
                quote = self.post(self.owner, endpoint + "/quote", body)
                self.assertEqual(quote["total_cents"], value)
                self.post(self.owner, endpoint, dict(body, quote_hash=quote["quote_hash"]))
                self.assertEqual(queue.call_count, index)
            message = queue.call_args.args[-1][0][1]
            self.assertIn("Check #0019", message._pos_pdf_source)
            self.assertIn("$21.40", message._pos_pdf_source)
        self.assertEqual(self.get(self.owner, endpoint)["payable_balance"], 0)

    def test_fee_waiver_and_principal(self):
        self.post(
            self.owner,
            "/api/settings",
            dict(
                credit_card_fee_enabled="1", credit_card_fee_rate="3", tax_credit_card_fee="1", tax_rate="7"
            ),
        )
        self.start()
        card = self.part("credit_card", 1000, external_card_confirmed=True)
        self.assertEqual(card["expected_payment_total"], 10.32)
        self.pay(dict(card, split_fee=0), 409)
        self.pay(card)
        self.assertEqual(self.state()["due"], 1140)
        waived = self.part("credit_card", 1140, external_card_confirmed=True, waive_credit_card_fee=True)
        self.assertEqual(waived["expected_payment_total"], 11.4)
        self.pay(waived)
        self.assertEqual(self.state()["paid"], 2172)

    def test_equal_clover_cards_recovery_and_duplicate_guard(self):
        clover = self.main.clover_cloud
        state = self.start()
        config = clover.Terminal("sandbox", "shop", "serial", "/test-token", "", "")

        def send(body, expected):
            r = self.owner.post(
                "/api/register/clover/sale",
                json=body,
                headers={"origin": str(self.owner.base_url).rstrip("/")},
            )
            self.assertEqual(r.status_code, expected, r.text)
            return r.json()

        with (
            patch.object(clover, "terminal", return_value=config),
            patch.object(
                clover,
                "exchange",
                side_effect=[
                    TimeoutError(),
                    ("approved", "ABCD123456789", "0014", "Visa"),
                    ("declined", None, None, None),
                    ("approved", "BCDE123456789", "0015", "Visa"),
                ],
            ) as exchange,
        ):
            first = self.part("credit_card", state["due"] // 2)
            first["method"] = "credit_card"
            concurrent_cash = self.part("cash", 100)
            send(first, 503)
            self.assertTrue(self.state()["pending"])
            self.assertEqual(
                self.get(self.owner, "/api/register/context")["clover_pending"]["request_key"],
                first["request_key"],
            )
            self.pay(concurrent_cash, 409)
            self.post(self.owner, self.path, dict(payment=dict(method="cash", amount="1")), 409)
            result = send(first, 200)
            self.assertNotIn("pending", self.state())
            self.assertEqual(result, send(first, 200))
            second = dict(self.part("credit_card", self.state()["due"]), method="credit_card")
            send(second, 402)
            self.assertEqual(len(self.state()["payments"]), 1)
            send(dict(second, request_key=f"sp{self.eid}_" + uuid4().hex), 200)
            self.assertEqual(exchange.call_count, 4)
        self.assertEqual(
            [p["label"] for p in self.state()["payments"]],
            ["Credit · Card ending 0014", "Credit · Card ending 0015"],
        )

    def test_one_consolidated_receipt_and_private_payment_copies(self):
        self.start()
        with patch.object(self.main.payment_receipts, "queue") as queue:
            payment = self.pay(self.part("check", 500, check_number="0024", payer="First payer"))
            queue.assert_not_called()
            final = self.part("check", self.state()["due"], check_number="0808", payer="Other payer")
            self.pay(final)
            self.pay(final)
            queue.assert_called_once()
            self.assertEqual(len(queue.call_args.kwargs["tenders"]), 2)
        path = f"/print/{self.eid}/receipt"
        full = self.owner.get(path)
        self.assertIn("Check #0024", full.text)
        self.assertIn("Check #0808", full.text)
        one = self.owner.get(path + "?payment=" + str(payment["payment_id"]))
        self.assertEqual(one.status_code, 200)
        self.assertIn("0024", one.text)
        self.assertNotIn("0808", one.text)
        self.assertNotIn("Other payer", one.text)
        self.assertEqual(self.owner.get(path + "?payment=99999").status_code, 404)
        invoice = self.owner.get(f"/print/{self.eid}/invoice")
        self.assertIn("Check #0808", invoice.text)
        self.assertIn("Check #0024", invoice.text)

    def test_unpaid_remainder_goes_to_linked_buyer_only(self):
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO customers(customer_id,name,source) VALUES(7,'Buyer','clone')")
        opening = self.start(customer_id=7)
        self.post(
            self.owner,
            self.path,
            dict(payment=dict(method="house_account", amount=opening["due"] / 100)),
            409,
        )
        self.pay(self.part("cash", 740))
        amount = self.state()["due"]
        result = self.pay(self.part("house_account", amount))
        self.assertTrue(result["billed"])
        self.assertEqual(self.get(self.owner, "/api/collections/accounts/7")["payable_balance"], amount / 100)
        self.post(self.owner, self.path, {}, 409)
        with self.main.get_db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (self.eid,)).fetchone()[0], 1
            )

            report = self.main.payment_type_report.report(db, self.main.financials.OrderLedger(db), {}, 1)
            billed = next(r for r in report["summary"] if r["code"] == "house_account")
            self.assertEqual(billed["house_billed"], amount / 100)

    def test_proposal_split_rejects_stale_balances(self):
        with self.main.get_rw() as db, db:
            db.execute("""INSERT INTO proposals(entity_id,source,title,grand_total,total_paid_amount,location_id)
                         VALUES(77,'clone','Event',100,0,1)""")
        path = "/api/proposal/77/payments"
        part = dict(amount="25", method="check", check_number="0001", split_due=10000, request_id=uuid4().hex)
        self.post(self.owner, path, part)
        self.post(self.owner, path, part)
        self.post(self.owner, path, dict(part, request_id=uuid4().hex), 409)
        r = self.post(
            self.owner, path, dict(amount="75", method="cash", split_due=7500, request_id=uuid4().hex)
        )
        self.assertEqual(r["total_paid_amount"], 100)

    def test_paper_ticket_preserves_handwritten_tax_and_fee(self):
        from test_quick_ticket import QuickTicketTest

        self.setup_register()
        self.today = self.get(self.owner, "/api/register/context")["today"]
        body = QuickTicketTest.draft(self, method="split", credit_fee="0.60", total="22")
        saved = self.post(
            self.owner,
            "/api/quick-ticket/checkout",
            dict(body, expected_total="22", expected_payment_total="0", request_key=uuid4().hex),
        )
        self.eid = saved["entity_id"]
        self.path = f"/api/orders/{self.eid}/split-quote"
        self.pay(self.part("cash", 1000))
        self.pay(self.part("credit_card", 1200, external_card_confirmed=True))
        detail = self.get(self.owner, f"/api/order/{self.eid}")
        self.assertEqual(
            (detail["grand_total"], detail["tax"], detail["cc_fee"], detail["total_paid"]), (22, 1.4, 0.6, 22)
        )

    def test_order_sale_cannot_cross_location_or_be_charged_twice(self):
        self.start()
        part = self.part("cash", 100)
        self.post(self.owner, "/api/staff/location", {"location_id": self.branch})
        self.post(self.owner, self.path, {}, 403)
        self.pay(part, 409)


class SplitCardTest(cards.PosCheckoutFixture):
    def test_two_cardpointe_charges_with_unique_links_and_exact_retry(self):
        sale = self.order()
        sale.pop("payment")
        result = self.post("/api/orders", dict(sale, payment_method="split", expected_payment_total="0"))
        eid = result["entity_id"]
        self.activate()
        ids = []
        for _ in range(2):
            p = dict(method="credit_card", amount="5.35")
            quote = self.post(f"/api/orders/{eid}/split-quote", dict(payment=p))
            body = dict(
                items=[],
                payment=p,
                split_order_id=eid,
                request_key=f"sp{eid}_" + uuid4().hex,
                split_total=quote["total"],
                split_paid=quote["paid"],
                split_fee=0,
                split_fee_tax=0,
                expected_payment_total="5.35",
            )
            charge = self.submit(body)
            self.assertEqual(charge.status_code, 200, charge.text)
            self.assertEqual(charge.json(), self.submit(body, token=False).json())
            ids.append(self.attempt(body)["ledger_key"])
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(self.gateway.authorize.call_count, 2)
        self.assertEqual(self.post(f"/api/orders/{eid}/split-quote", {})["due"], 0)
        with self.main.get_db() as db:
            self.assertEqual(
                db.execute("SELECT stock_quantity FROM catalog WHERE sku='POS-FLOWERS'").fetchone()[0], 19
            )
        # Reverse the second of two identical amounts. The first authorization stays untouched.
        refund = dict(
            payment_id=int(ids[1].split(":")[1]),
            gateway_refund=True,
            cents=535,
            reason="Second payer",
            request_key=uuid4().hex,
        )
        self.post(f"/api/order/{eid}/refund", refund)
        self.post(f"/api/order/{eid}/refund", refund)
        self.gateway.void.assert_called_once_with(list(self.transactions)[1])
