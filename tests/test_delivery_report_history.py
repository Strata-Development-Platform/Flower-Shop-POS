"""Chronological report navigation and audited administrator-only removal."""
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from pypdf import PdfReader
import unittest
from uuid import uuid4

import test_delivery_report_print as layout


class DeliveryReportHistoryTests(unittest.TestCase):
    for name in ('setUp','client','sign_in_temporary','change_temporary_password','post','get','add_staff','seed_report'):
        locals()[name]=getattr(layout.DeliveryReportPrintTests,name)
    image=staticmethod(layout.DeliveryReportPrintTests.image)

    def paper(self, driver, day, clock='14:35'):
        with self.main.get_rw() as db:
            return db.execute('''INSERT INTO delivery_log_paper(location_id,driver_id,created_by,request_key,
                delivery_day,delivery_time,recorded_at,destination) VALUES(1,?,?,?,? ,?,'2026-11-20T19:35:00+00:00','Paper recipient')''',
                (driver,driver,uuid4().hex,day,clock)).lastrowid

    def test_month_counts_pdf_and_customer_report_email(self):
        url = self.seed_report()
        with self.main.get_rw() as db:
            driver = db.execute("SELECT driver_id FROM delivery_log_proof WHERE entity_id=1").fetchone()[0]
            db.execute("UPDATE customers SET email='buyer@example.test' WHERE customer_id=(SELECT customer_id FROM orders WHERE entity_id=1)")
            db.execute("UPDATE orders SET customer_email='buyer@example.test' WHERE entity_id=1")
        paper = self.paper(driver, "2026-11-20")
        self.paper(driver, "2026-12-01")
        history = "/api/delivery-history?calendar=true&date="
        self.assertEqual(self.get(self.owner, history + "2026-11-01")["days"], {"2026-11-20": 2})
        self.assertEqual(self.get(self.owner, history + "2026-12-01")["days"], {"2026-12-01": 1})
        self.assertEqual(self.get(self.owner, history + "2026-11-20&q=Taylor")["days"], {"2026-11-20": 1})
        pdf = self.owner.get(url + "?format=pdf")
        self.assertEqual(pdf.headers["content-type"], "application/pdf")
        page = PdfReader(BytesIO(pdf.content)).pages[0]
        self.assertIn("Taylor Example", page.extract_text())
        self.assertEqual(len(page.images), 3)
        self.assertNotIn("Open actual ticket", page.extract_text())
        self.post(self.owner, "/api/settings", {"smtp_enabled":"1", "smtp_host":"smtp.example.test",
                                                "smtp_from_address":"shop@example.test"})
        reader, _, _ = self.add_staff("calendar-reader", [(1, "timeclock_only")])
        self.post(reader, url + "/email/preview", {}, 403)
        self.post(self.owner, f"/api/delivery-history/report/paper/{paper}/email/preview", {}, 400)
        other_shop, _, _ = self.add_staff("other-shop-sales", [(self.branch, "sales")])
        self.post(other_shop, url + "/email/preview", {}, 400)
        self.post(self.owner, url + "/email/preview", {"recipient_email":"elsewhere@example.test"}, 400)
        preview = self.post(self.owner, url + "/email/preview", {})
        self.assertEqual(preview["rows"][0]["email"], "buyer@example.test")
        body = {"digest": preview["digest"], "request_key": uuid4().hex}
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            self.assertTrue(self.post(self.owner, url + "/email/send", body)["sent"])
            self.post(self.owner, url + "/email/send", body)
        relay.send_message.assert_called_once()
        message = relay.send_message.call_args.args[0]
        self.assertEqual(str(message["To"]), "buyer@example.test")
        attachment, = message.iter_attachments()
        emailed = PdfReader(BytesIO(attachment.get_content())).pages[0]
        self.assertEqual(emailed.extract_text(), page.extract_text())
        self.assertEqual([img.data for img in emailed.images], [img.data for img in page.images])

    def test_navigation_spans_dates_and_has_stable_ties_and_no_staff_delete_control(self):
        url=self.seed_report()
        with self.main.get_db() as db:
            driver=db.execute('SELECT driver_id FROM delivery_log_proof WHERE entity_id=1').fetchone()[0]
        older=self.paper(driver,'2026-11-19')
        newer=self.paper(driver,'2026-11-21')
        tied=self.paper(driver,'2026-11-20')
        response=self.owner.get(url)
        self.assertIn(f'href="/api/delivery-history/report/paper/{older}" aria-label="Previous delivery"',response.text)
        self.assertIn(f'href="/api/delivery-history/report/paper/{tied}" aria-label="Next delivery"',response.text)
        self.assertIn('Delete delivery report',response.text)
        first=self.owner.get(f'/api/delivery-history/report/paper/{older}').text
        last=self.owner.get(f'/api/delivery-history/report/paper/{newer}').text
        self.assertIn('aria-disabled="true"',first)
        self.assertIn('aria-disabled="true"',last)
        worker,_,_=self.add_staff('history-reader',[(self.branch,'timeclock_only')])
        staff_report=worker.get(url)
        self.assertEqual(staff_report.status_code,200)
        self.assertIn('Previous delivery',staff_report.text)
        self.assertNotIn('Delete delivery report',staff_report.text)
        self.assertEqual(worker.request('DELETE','/api/admin/delivery-history/order/1',json={'confirmed':True}).status_code,403)

    def test_delete_hides_report_and_proof_preserves_order_completion_and_survives_restore(self):
        url=self.seed_report()
        with self.main.get_rw() as db:
            driver=db.execute('SELECT driver_id FROM delivery_log_proof WHERE entity_id=1').fetchone()[0]
            db.execute("UPDATE orders SET detail_status='Taken/Delivered',order_type='Phone / Delivery',delivery_date='2026-11-20' WHERE entity_id=1")
            db.execute("INSERT INTO delivery_assignments(entity_id,driver_id,outcome,updated_at) VALUES(1,?,'delivered','2026-11-20T19:35:00+00:00')",(driver,))
            before=tuple(db.execute('SELECT * FROM orders WHERE entity_id=1').fetchone())
            proof=tuple(db.execute('SELECT * FROM delivery_log_proof WHERE entity_id=1').fetchone())
        endpoint='/api/admin/delivery-history/order/1'
        self.assertEqual(self.owner.request('DELETE',endpoint,json={}).status_code,409)
        self.assertEqual(self.owner.get(url).status_code,200)
        self.assertEqual(self.owner.put(f'/api/admin/delivery-log/codes/{driver}',json={'code':'DeleteCode1'}).status_code,200)
        phone=self.client()
        self.post(phone,'/delivery-log/api/session',{'code':'DeleteCode1'})
        self.assertEqual(self.owner.request('DELETE',endpoint,json={'confirmed':True}).status_code,200)
        self.assertEqual(self.owner.get(url).status_code,404)
        self.assertEqual(self.owner.get('/api/delivery-history/ticket/order/1').status_code,404)
        for path in ('/api/delivery-history/proof/order/1/photo','/api/order/1/delivery-proof/photo',
                     '/api/delivery-history/proof/order/1/signature'):
            self.assertEqual(self.owner.get(path).status_code,404,path)
        self.assertEqual(phone.get('/delivery-log/api/proof/order/1/photo').status_code,404)
        stops=self.get(phone,'/delivery-log/api/stops?date=2026-11-20')['rows']
        self.assertEqual(stops[0]['outcome'],'delivered')
        self.assertFalse(stops[0]['has_photo'])
        self.assertFalse(stops[0]['can_add_proof'])
        self.assertEqual(self.get(self.owner,'/api/delivery-history?date=2026-11-20')['rows'],[])
        with self.main.get_db() as db:
            self.assertEqual(tuple(db.execute('SELECT * FROM orders WHERE entity_id=1').fetchone()),before)
            self.assertEqual(tuple(db.execute('SELECT * FROM delivery_log_proof WHERE entity_id=1').fetchone()),proof)
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id=1').fetchone()[0],1)
            from app import delivery_log
            self.assertIsNone(delivery_log.delivery_record(db,1))
        with self.main.get_rw() as db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        backup=self.owner.get('/api/admin/backup/download?category=records')
        headers={'Content-Type':'application/zip'}
        preview=self.owner.post('/api/admin/backup/preview',content=backup.content,headers=headers)
        self.assertEqual(preview.status_code,200,preview.text)
        restored=self.owner.post('/api/admin/backup/restore?category=records',content=backup.content,
            headers={**headers,'X-POS-Restore':'replace','X-POS-Backup-Digest':preview.json()['digest']})
        self.assertEqual(restored.status_code,200,restored.text)
        self.owner.post('/login',data={'username':'admin','password':'owner password long'})
        self.assertEqual(self.owner.get(url).status_code,404)
        self.assertEqual(self.owner.get('/api/order/1').status_code,200)
        with self.main.get_db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM delivery_log_report_removals').fetchone()[0],1)

    def test_deleting_linked_paper_report_does_not_reveal_underlying_order_report(self):
        url=self.seed_report(maximum=True)
        record_id=int(url.rsplit('/',1)[1])
        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET order_type='Phone / Delivery',delivery_date='2026-11-20',detail_status='Taken/Delivered' WHERE entity_id=1")
        link=f'/api/admin/delivery-history/paper/{record_id}/order'
        self.assertEqual(self.owner.put(link,json={'entity_id':1}).status_code,200)
        self.assertEqual(self.owner.get('/api/delivery-history/report/order/1').status_code,200)
        self.assertEqual(self.owner.request('DELETE','/api/admin/delivery-history/order/1',json={'confirmed':True}).status_code,200)
        self.assertEqual(self.owner.get(url).status_code,404)
        self.assertEqual(self.owner.get('/api/delivery-history/report/order/1').status_code,404)
        self.assertEqual(self.owner.put(link,json={'entity_id':None}).status_code,200)
        self.assertEqual(self.owner.get('/api/delivery-history/report/order/1').status_code,404)
        self.assertEqual(self.get(self.owner,'/api/delivery-history?unlinked=true')['rows'],[])
        self.assertEqual(self.owner.get('/print/1/ticket').status_code,200)
