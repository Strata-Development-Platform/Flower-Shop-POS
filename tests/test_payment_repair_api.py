"""Signed-in production safeguards for the administrator repair screen."""
from contextlib import closing
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import json
import sqlite3
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import test_locations
from app import backup_schema, payment_details as details, payment_repair_api as api


class PaymentRepairApiTest(unittest.TestCase):
    def setUp(self):
        self.pos=test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main,self.owner=self.pos.main,self.pos.owner
        self.root=Path(self.main.DB).parent/"repair-backups"
        self.enterContext(patch.dict("os.environ",{"POS_PAYMENT_REPAIR_BACKUPS":str(self.root)}))
        self.eid=700001
        self.reference="9000000001 (House Account)"
        with closing(self.main.get_rw()) as db,db:
            db.execute("INSERT INTO customers(customer_id,name,source) VALUES(700001,'Example Buyer','archive')")
            db.execute("""INSERT INTO orders(entity_id,increment_id,customer_id,customer_name,created_at,
                grand_total,total_paid,tax,source) VALUES(700001,'9000000001-HA',700001,'Example Buyer',
                '2026-10-29 17:00:00',100,100,0,'archive')""")
            db.execute("""INSERT INTO payments(id,entity_id,method,amount,source,raw)
                VALUES(700001,700001,'online',100,'archive','Captured amount of $100.00.')""")
            db.execute(backup_schema.OPTIONAL["imported_payment_activity"])
            db.execute(backup_schema.OPTIONAL["imported_payment_snapshot"])
            db.execute("INSERT INTO imported_payment_snapshot VALUES(1,'2026-11-01','2026-11-20','snapshot')")
            db.execute("""INSERT INTO imported_payment_activity VALUES(1,?,'2026-11-17',
                'House Account Payment',10000,?,700001,'Check / Money order','{}',0)""",('b'*64,self.reference))
            evidence={"format":"floranext-payment-evidence-v1","coverage":"selected-records","payments":[{
                "source_event_id":None,"account_source_id":"source-account-12","paid_on":"2026-11-17",
                "amount":"100.00","method":"Check / Money order","check_number":"0077",
                "evidence_reference":"Authorized complete source account statement",
                "allocations":[{"order_reference":self.reference,"amount":"100.00"}]}]}
            review={"mode":"single-receipt-statement","source_account_id":"source-account-12",
                "order_reference":self.reference,"payment_rows":1,"paid_invoice_rows":1,"all_pages_checked":True,
                "note":"Compared the entire source statement with its one receipt and paid invoice, including amount, date, method and check number."}
            plan=details.prepare(db,evidence,review)
            self.packet={"reviewed_sha256":details.digest(plan),"plan":plan}

    def post(self,path,body,status=200,client=None):
        return self.pos.post(client or self.owner,api.ROOT+path,body,status)

    def preview(self):
        return self.post("/preview",{"packet":self.packet})

    def apply(self,preview=None,status=200):
        preview=self.preview() if preview is None else preview
        return self.post("/apply",{"packet":self.packet,"preview_token":preview["preview_token"]},status)

    def files(self):
        return list(self.root.glob("*.sqlite"))

    def fingerprint(self):
        with closing(self.main.get_db()) as db:
            return details.financial_digest(db)

    def repair_count(self):
        with closing(self.main.get_db()) as db:
            return db.execute("SELECT count(*) FROM payment_detail_repairs").fetchone()[0] if details.exists(db,"payment_detail_repairs") else 0

    def test_preview_is_read_only_and_displays_the_exact_existing_payment(self):
        before=self.fingerprint()
        preview=self.preview()
        self.assertEqual((preview["invoice"],preview["amount"],preview["verified"]["check_number"]),('9000000001-HA',100,'0077'))
        self.assertEqual(preview["original"]["method_label"],"Unclassified payment")
        self.assertEqual(self.fingerprint(),before)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_apply_creates_valid_private_backup_and_retry_does_not_duplicate_anything(self):
        before=self.fingerprint()
        preview=self.preview()
        result=self.apply(preview)
        self.assertEqual(result["status"],"applied")
        self.assertEqual(self.fingerprint(),before)
        self.assertEqual(self.apply(preview)["status"],"already_applied")
        self.assertEqual((self.repair_count(),len(self.files())),(1,1))
        self.assertEqual(self.preview()["status"],"already_applied")
        self.assertEqual(self.files()[0].stat().st_mode & 0o777,0o600)
        self.assertEqual(self.root.stat().st_mode & 0o777,0o700)
        response=self.owner.get(result["backup_url"])
        self.assertEqual(response.status_code,200)
        self.assertIn("no-store",response.headers["cache-control"])
        path=Path(self.main.DB).parent/"download.sqlite"
        path.write_bytes(response.content)
        with closing(sqlite3.connect(path)) as copy:
            copy.row_factory=sqlite3.Row
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertEqual(details.financial_digest(copy),before)
            self.assertFalse(details.exists(copy,"payment_detail_repairs"))
        history=self.pos.get(self.owner,api.ROOT)["rows"]
        self.assertEqual((len(history),history[0]["status"],history[0]["check_number"]),(1,"Applied","0077"))
        order=self.pos.get(self.owner,f"/api/order/{self.eid}")
        self.assertEqual((order["payments"][0]["business_date"],order["payments"][0]["check_number"]),("2026-11-17","0077"))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE tbl='payment_detail_repairs'").fetchone()[0],1)

    def test_reverse_requires_its_own_preview_and_preserves_newer_pos_payments(self):
        preview=self.preview()
        result=self.apply(preview)
        body={"repair_key":result["repair_key"]}
        reverse=self.post("/reverse/preview",body)
        self.post("/reverse",{**body,"state_sha256":reverse["state_sha256"],"preview_token":preview["preview_token"]},409)
        with closing(self.main.get_rw()) as db,db:
            db.execute("INSERT INTO orders(entity_id,increment_id,total_paid,source) VALUES(700002,'new-pos-order',25,'clone')")
            db.execute("INSERT INTO payments(entity_id,method,amount,source) VALUES(700002,'cash',25,'clone')")
        before=self.fingerprint()
        request={**body,"state_sha256":reverse["state_sha256"],"preview_token":reverse["preview_token"]}
        self.assertEqual(self.post("/reverse",request)["status"],"reversed")
        self.assertEqual(self.post("/reverse",request)["status"],"already_reversed")
        self.assertEqual(self.fingerprint(),before)
        self.assertEqual(len(self.files()),2)
        self.assertEqual(self.pos.get(self.owner,api.ROOT)["rows"][0]["status"],"Reversed")

    def test_apply_requires_a_signed_unexpired_preview(self):
        self.post("/apply",{"packet":self.packet,"preview_token":"invented"},409)
        with patch.object(api,"TOKEN_SECONDS",-1):
            expired=self.preview()
        self.apply(expired,409)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_preview_cannot_be_reused_by_another_administrator_or_session(self):
        preview=self.preview()
        other,_,_=self.pos.add_staff("other-repair-admin",[],company="admin")
        self.post("/apply",{"packet":self.packet,"preview_token":preview["preview_token"]},409,other)
        with closing(self.main.get_rw()) as db,db:
            owner_id=db.execute("SELECT id FROM staff_accounts WHERE company_role='owner'").fetchone()[0]
            token=self.main.staff.new_session(db,owner_id,600)
        with self.pos.client() as fresh_session:
            response=fresh_session.post(api.ROOT+"/apply",json={"packet":self.packet,"preview_token":preview["preview_token"]},
                headers={"Cookie":f"{self.main.COOKIE}={token}"})
            self.assertEqual(response.status_code,409)
        self.assertEqual(self.repair_count(),0)

    def test_busy_database_aborts_without_a_repair_or_retained_partial_backup(self):
        preview=self.preview()
        with closing(sqlite3.connect(self.main.DB)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.apply(preview,409)
            writer.rollback()
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_cashier_bookkeeper_anonymous_and_demo_cannot_access_repairs_or_backups(self):
        cashier,_,_=self.pos.add_staff("repair-cashier",[(1,"sales")])
        bookkeeper,_,_=self.pos.add_staff("repair-bookkeeper",[],company="bookkeeper")
        for client in (cashier,bookkeeper):
            self.pos.get(client,api.ROOT,403)
            self.pos.get(client,api.ROOT+"/backups/"+'0'*32,403)
            for path in ("/preview","/apply","/reverse/preview","/reverse"):
                self.post(path,{},403,client)
        with self.pos.client() as anonymous:
            self.assertEqual(anonymous.get(api.ROOT).status_code,303)
        with closing(self.main.get_rw()) as db,db:
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('demo','1')")
        with patch.object(self.main,"DEMO_MODE",True):
            self.pos.get(self.owner,api.ROOT,403)
            self.post("/preview",{"packet":self.packet},403)

    def test_changed_plan_and_stale_records_require_new_review(self):
        preview=self.preview()
        changed=deepcopy(self.packet)
        changed["plan"]["evidence"]["payments"][0]["check_number"]="9999"
        changed["reviewed_sha256"]=details.digest(changed["plan"])
        self.post("/apply",{"packet":changed,"preview_token":preview["preview_token"]},409)
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE payments SET note='Staff checked this payment' WHERE id=700001")
        self.apply(preview,409)
        self.post("/preview",{"packet":self.packet},409)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_change_during_backup_is_rechecked_under_the_write_lock(self):
        preview=self.preview()
        original=api.create_backup
        def change_during_backup(db,pos):
            result=original(db,pos)
            db.execute("UPDATE payments SET note='Newer staff note' WHERE id=700001")
            db.commit()
            return result
        with patch.object(api,"create_backup",change_during_backup):
            self.apply(preview,409)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT note FROM payments WHERE id=700001").fetchone()[0],"Newer staff note")

    def test_admin_revoked_during_backup_cannot_commit(self):
        preview=self.preview()
        original=api.create_backup
        def revoke(db,pos):
            result=original(db,pos)
            db.execute("UPDATE staff_accounts SET company_role='bookkeeper' WHERE company_role='owner'")
            db.commit()
            return result
        with patch.object(api,"create_backup",revoke):
            self.apply(preview,403)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_backup_or_backup_registry_failure_never_leaves_a_partial_repair(self):
        preview=self.preview()
        before=self.fingerprint()
        with patch.object(api,"create_backup",side_effect=OSError("disk full")):
            self.apply(preview,500)
        with patch.object(api,"BACKUPS","CREATE TABLE broken SQL"):
            self.apply(preview,500)
        self.assertEqual(self.fingerprint(),before)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_backup_registration_cannot_change_financial_records(self):
        preview=self.preview()
        with closing(self.main.get_rw()) as db,db:
            db.execute(api.BACKUPS)
            db.execute("""CREATE TRIGGER disallowed_side_effect AFTER INSERT ON payment_repair_backups
                BEGIN UPDATE orders SET total_paid=999 WHERE entity_id=700001; END""")
        before=self.fingerprint()
        self.apply(preview,409)
        self.assertEqual(self.fingerprint(),before)
        self.assertEqual((self.repair_count(),len(self.files())),(0,0))

    def test_backup_download_rejects_changed_files_and_symlinks(self):
        result=self.apply()
        path=self.files()[0]
        original=path.read_bytes()
        path.write_bytes(b"changed")
        self.assertEqual(self.owner.get(result["backup_url"]).status_code,404)
        path.unlink()
        path.symlink_to(self.main.DB)
        self.assertEqual(self.owner.get(result["backup_url"]).status_code,404)
        self.assertTrue(original.startswith(b"SQLite format 3"))

    def test_stale_metadata_can_be_reviewed_and_reversed_without_trusting_its_saved_plan(self):
        result=self.apply()
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE payment_detail_repairs SET reviewed_plan='damaged source plan'")
        self.assertEqual(self.pos.get(self.owner,api.ROOT)["rows"][0]["status"],"Needs review")
        preview=self.post("/reverse/preview",{"repair_key":result["repair_key"]})
        self.assertEqual(self.post("/reverse",{k:preview[k] for k in ("repair_key","state_sha256","preview_token")})["status"],"reversed")

    def test_malformed_oversized_and_cross_origin_requests_are_rejected(self):
        for packet in ({},[],{"plan":{}}, {"plan":{"evidence":[],"review":{}},"reviewed_sha256":"bad"}):
            self.post("/preview",{"packet":packet},409)
        response=self.owner.post(api.ROOT+"/preview",content=b'x'*(api.MAX_REQUEST+1),headers={"Content-Type":"application/json"})
        self.assertEqual(response.status_code,413)
        response=self.owner.post(api.ROOT+"/preview",json={"packet":self.packet},headers={"Origin":"https://unrelated.example"})
        self.assertEqual(response.status_code,403)

    def test_business_backup_retains_repair_metadata_without_host_download_references(self):
        self.apply()
        response=self.owner.get("/api/admin/backup/download?category=records")
        self.assertEqual(response.status_code,200)
        with ZipFile(BytesIO(response.content)) as archive:
            manifest=json.loads(archive.read("manifest.json"))
            tables=manifest["categories"]["records"]["tables"]
            self.assertEqual(tables["payment_detail_repairs"]["rows"],1)
            self.assertNotIn("payment_repair_backups",tables)
