"""Authenticated proposal pricing reviews, subsequent edits and client documents."""
from contextlib import closing
from io import BytesIO
import json
import unittest

from pypdf import PdfReader

import test_locations
from app import print_documents


class ProposalPricingTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.owner = self.pos.owner
        self.api = "/api/proposal/77"
        with closing(self.pos.main.get_rw()) as db, db:
            db.execute("""INSERT INTO proposals(entity_id, source, title, labor, tax_percentage, subtotal,
                tax_amount, grand_total, total_paid_amount, location_id, status, notes)
                VALUES(77, 'floranext', 'Garden party', 10, 7, 95, 6.65, 101.65, 40, 1, 100, 'Staff note')""")
        self.item = self.post("/items", {"name": "Flowers", "qty": 2, "price": "42.75"})["id"]
        self.post("/items", {"name": "Complimentary vase", "price": 0})

    def post(self, suffix, body, status=200):
        return self.pos.post(self.owner, self.api + suffix, body, status)

    def detail(self):
        return self.pos.get(self.owner, self.api)

    def review(self):
        return {"revision": self.detail()["pricing_review"]["revision"], "tax_cents": 598,
                "charges": [{"label": "Delivery & pickup", "amount_cents": 1234},
                            {"label": "<Setup>", "amount_cents": 1766}], "total_cents": 12148}

    def test_review_preserves_quoted_rounding_receipts_and_contract(self):
        original = self.detail()
        self.assertEqual(original["grand_total"], 101.65)
        self.assertEqual(original["pricing_review"]["item_count"], 2)
        self.assertEqual(original["pricing_review"]["subtotal_cents"], 8550)
        data = self.review()
        self.post("/pricing", data)
        self.post("/pricing", data, 409)
        updated = self.detail()
        self.assertEqual((updated["subtotal"], updated["tax_amount"], updated["grand_total"]), (85.5, 5.98, 121.48))
        self.assertEqual((updated["status"], updated["total_paid_amount"], updated["notes"]), (100, 40, "Staff note"))
        self.assertEqual(self.pos.get(self.owner, self.api + "/payments")["rows"], [])
        pricing = updated["contract"]["reviewed_pricing"]
        self.assertEqual(updated["contract"], {**original["contract"], "reviewed_pricing": pricing})
        self.assertEqual(pricing, {"subtotal_cents": 8550, "tax_cents": 598,
                                   "charges": data["charges"], "total_cents": 12148})
        html = self.owner.get("/print/proposal/77/contract").text
        for label, amount in (("Delivery &amp; pickup", "12.34"), ("&lt;Setup&gt;", "17.66"),
                              ("Tax", "5.98"), ("Total", "121.48"), ("Balance", "81.48")):
            self.assertIn(f"<dt>{label}</dt><dd>${amount}</dd>", html)
        self.assertNotIn("<dt>Labor</dt>", html)
        self.assertNotIn("Staff note", html)
        pdf = PdfReader(BytesIO(print_documents.pdf_bytes(html)))
        printed = " ".join(page.extract_text() for page in pdf.pages)
        for part in ("Delivery & pickup", "<Setup>", "$12.34", "$17.66", "$121.48", "$81.48"):
            self.assertIn(part, printed)
        with closing(self.pos.main.get_db()) as db:
            old, new = db.execute("SELECT old,new FROM audit_log WHERE tbl='proposals' AND row_id='77' "
                                  "AND field='reviewed_pricing'").fetchone()
            self.assertEqual(json.loads(old)["total_cents"], 10165)
            self.assertEqual(json.loads(new), pricing)

    def test_totals_follow_item_edits_and_preserve_charges(self):
        data = self.review()
        self.post("/pricing", data)
        self.assertEqual(self.owner.put(self.api, json={"terms": "New terms", "notes": "Updated"}).status_code, 200)
        for key in ("subtotal", "tax_amount", "grand_total", "labor", "total_paid_amount", "tax_percentage"):
            self.assertEqual(self.owner.put(self.api, json={key: 999}).status_code, 409)
        path = f"/items/{self.item}"
        self.post(path, {"description": "New description"})
        self.assertEqual(self.detail()["tax_amount"], 5.98)
        self.post(path, {"price": 50})
        self.assertEqual(self.detail()["grand_total"], 137)
        extra = self.post("/items", {"name": "Ribbon", "price": 1})["id"]
        self.assertEqual(self.detail()["grand_total"], 138.07)
        self.post(f"/items/{extra}/delete", {})
        self.post(path + "/delete", {}, 400)  # Would reduce the total below the paid amount.
        updated = self.detail()
        self.assertEqual(updated["grand_total"], 137)
        self.assertEqual(updated["contract"]["terms"], "New terms")
        self.assertEqual(updated["contract"]["reviewed_pricing"], {
            "subtotal_cents": 10000, "tax_cents": 700, "charges": data["charges"], "total_cents": 13700})
        self.assertEqual(len(self.pos.get(self.owner, self.api + "/sections")["items"]), 2)

    def test_reject_invalid_amounts_labels_and_stale_review(self):
        data = self.review()
        for change in ({"tax_cents": True}, {"tax_cents": -1}, {"tax_cents": 5.75},
                       {"total_cents": 12345}, {"total_cents": 100_000_000}, {"total_paid_amount": 0},
                       {"status": 1}, {"charges": {}}, {"charges": [data["charges"][0]] * 21},
                       {"charges": [{"label": "  ", "amount_cents": 3000}]},
                       {"charges": [{"label": "A\nB", "amount_cents": 3000}]},
                       {"charges": [{"label": "Fee", "amount_cents": 0}]},
                       {"charges": [{"label": "Fee", "amount_cents": 3000.0}]}):
            self.post("/pricing", {**data, **change}, 400)
        self.post(f"/items/{self.item}", {"name": "Design changed"})
        self.post("/pricing", data, 409)
        data = self.review()
        self.post("/payments", {"method": "check", "amount": 60})
        self.post("/pricing", data, 409)
        self.post("/pricing", {**self.review(), "charges": [], "total_cents": 9148}, 400)
        self.assertNotIn("reviewed_pricing", self.detail()["contract"])
        self.assertEqual(self.detail()["grand_total"], 101.65)

    def test_admin_and_location_required(self):
        data = self.review()
        preparer, _, _ = self.pos.add_staff("event-designer", [(1, "events")])
        self.assertNotIn("pricing_review", self.pos.get(preparer, self.api))
        self.pos.post(preparer, self.api + "/pricing", data, 403)
        self.pos.post(self.owner, "/api/staff/location", {"location_id": self.pos.branch})
        self.post("/pricing", data, 403)
        self.pos.get(self.owner, self.api, 403)

    def test_local_recreation_and_no_carryover_to_new_proposals(self):
        draft = {"type": "event", "title": "Recreated event", "new_customer": {"name": "Sample Customer"}}
        pid = self.pos.post(self.owner, "/api/proposals", draft)["entity_id"]
        self.api = f"/api/proposal/{pid}"
        self.assertNotIn("pricing_review", self.detail())
        self.post("/items", {"name": "Flowers", "price": "85.50"})
        self.assertEqual(self.owner.put(self.api, json={"labor": 9}).status_code, 200)
        self.assertNotIn("pricing_review", self.detail())
        self.assertEqual(self.owner.put(self.api, json={"labor": 0, "tax_percentage": 7}).status_code, 200)
        self.post("/pricing", self.review())
        self.assertEqual(self.detail()["grand_total"], 121.48)
        self.post("/items", {"name": "More flowers", "price": "14.50"})
        self.assertEqual(self.detail()["grand_total"], 137)
        self.post("/pricing", {**self.review(), "charges": [], "tax_cents": 700, "total_cents": 10700})
        self.assertEqual(self.detail()["grand_total"], 107)
        next_pid = self.pos.post(self.owner, "/api/proposals", {**draft, **self.detail()["contract"]})["entity_id"]
        self.assertNotIn("reviewed_pricing", self.pos.get(self.owner, f"/api/proposal/{next_pid}")["contract"])

    def test_events_staff_edit_reviewed_fees_without_reentering_total_or_tax(self):
        self.assertNotIn("fee_editor", self.detail())
        self.post("/pricing", self.review())
        designer, _, _ = self.pos.add_staff("fee-designer", [(1,"events")])
        before=self.pos.get(designer,self.api)
        charges=[{"label":"Delivery and Setup","amount_cents":2500},{"label":"Repurposing","amount_cents":1550}]
        change={"fee_revision":before["fee_editor"]["revision"],"service_fees":charges}
        for extra in ({"total_paid_amount":0},{"tax_amount":0},{"service_fees":[{"label":"bad","amount_cents":-5}]}):
            self.assertEqual(designer.put(self.api,json={**change,**extra}).status_code,400)
        saved=designer.put(self.api,json=change)
        self.assertEqual(saved.status_code,200,saved.text)
        self.assertEqual(designer.put(self.api,json=change).status_code,409)
        after=self.detail()
        self.assertEqual((after["grand_total"],after["tax_amount"],after["total_paid_amount"]),(131.98,5.98,40))
        self.assertEqual(after["fee_editor"]["charges"],charges)
        pdf=self.owner.get("/print/proposal/77/contract?format=pdf")
        self.assertEqual(pdf.status_code,200)
        text=" ".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        for value in ("Delivery and Setup","Repurposing","$25.00","$15.50","$131.98","$91.98"):
            self.assertIn(value,text)
        self.post(f"/items/{self.item}",{"price":50})
        self.assertEqual(self.detail()["grand_total"],147.50)
        with closing(self.pos.main.get_db()) as db:
            entry=db.execute("SELECT new FROM audit_log WHERE tbl='proposals' AND field='service_fees' AND row_id='77'").fetchone()
            self.assertEqual(json.loads(entry[0])["charges"],charges)

    def test_native_fees_preserve_taxable_labor_and_block_underpayment_and_stale_edits(self):
        pid=self.pos.post(self.owner,"/api/proposals",{"type":"wedding","title":"Wedding","new_customer":{"name":"Sample Customer"}})["entity_id"]
        self.api=f"/api/proposal/{pid}"
        def submit(charges):
            return self.owner.put(self.api,json={"fee_revision":self.detail()["fee_editor"]["revision"],"service_fees":charges})
        charges=[{"label":"Delivery and Setup","amount_cents":3200}]
        self.assertEqual(submit(charges).status_code,200)
        self.post("/items",{"name":"Flowers","price":90})
        self.assertEqual(self.owner.put(self.api,json={"labor":10,"tax_percentage":7}).status_code,200)
        self.assertEqual(self.detail()["grand_total"],139)
        old=self.detail()["fee_editor"]["revision"]
        charges[0]["amount_cents"]=5500
        self.assertEqual(submit(charges).status_code,200)
        self.assertEqual(self.detail()["grand_total"],162)
        self.assertEqual(submit([]).status_code,200)
        self.assertEqual(self.detail()["grand_total"],107)
        self.assertEqual(submit(charges).status_code,200)
        html=self.owner.get(f"/print/proposal/{pid}/contract").text
        self.assertIn("<dt>Delivery and Setup</dt><dd>$55.00</dd>",html)
        self.assertIn("<dt>Labor</dt><dd>$10.00</dd>",html)
        with closing(self.pos.main.get_rw()) as db,db:
            db.execute("UPDATE proposals SET total_paid_amount=150 WHERE entity_id=?",(pid,))
        self.assertEqual(self.owner.put(self.api,json={"fee_revision":old,"service_fees":[]}).status_code,409)
        self.assertEqual(submit([]).status_code,400)
        self.assertEqual(self.detail()["grand_total"],162)
