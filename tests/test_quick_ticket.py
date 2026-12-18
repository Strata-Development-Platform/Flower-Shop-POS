"""Paper entry must preserve contact links, dates and exact financial evidence."""
from contextlib import closing
from datetime import date, timedelta
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

import test_locations
from app import financials


class QuickTicketTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_locations.LocationTest('runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.main, self.owner = self.fixture.main, self.fixture.owner
        self.post('/api/staff/register', {'register_id': 1})
        self.context = self.get('/api/register/context')
        self.today = self.context['today']

    def post(self, path, body, status=200, client=None):
        return self.fixture.post(client or self.owner, path, body, status)

    def get(self, path, status=200):
        return self.fixture.get(self.owner, path, status)

    def draft(self, **fields):
        return {'order_date': self.today, 'delivery_date': self.today, 'pickup_time': '12:00',
            'fulfillment': 'delivery', 'delivery_charge': '0', 'payment_state': 'unpaid', 'method': 'cash',
            'sender': {'name': 'Quick Buyer', 'street': '10 Buyer Road', 'city': 'Orangeburg', 'state': 'SC', 'zip': '29115', 'phone': '8035550101', 'email': 'buyer@example.test'},
            'recipient': {'name': 'Quick Recipient', 'street': '20 Recipient Road', 'city': 'Orangeburg', 'state': 'SC', 'zip': '29115', 'phone': '8035550102', 'email': 'recipient@example.test'},
            'items': [{'name': 'Custom flowers', 'qty': '2', 'price': '10', 'discount': '0'}],
            'subtotal':'20.00', 'tax':'1.40', 'credit_fee':'0', 'total':'21.40',
            'occasion': 'Birthday', 'card_message': 'Happy birthday!\nLove, everyone', 'paper_number': 'P-123', **fields}

    def payload(self, raw):
        q = self.post('/api/quick-ticket/quote', raw)
        return {**raw, 'expected_total': q['total'], 'expected_payment_total': q['payment_total'],
            'request_key': uuid4().hex}

    def detail(self, eid):
        return self.get(f'/api/order/{eid}')

    def counts(self):
        with closing(self.main.get_db()) as db:
            return {t: db.execute(f'SELECT count(*) FROM {t}').fetchone()[0] for t in ('orders','customers','payments','quick_ticket_entries')}

    def test_paid_cash_keeps_contacts_message_and_change_and_retries_once(self):
        body = self.payload(self.draft(payment_state='paid', payment_confirmed=True, cash_received='30'))
        saved = self.post('/api/quick-ticket/checkout', body)
        detail = self.detail(saved['entity_id'])
        self.assertEqual((detail['grand_total'], detail['financial']['paid'], detail['financial']['due']), (21.4, 21.4, 0))
        self.assertEqual(saved['cash_change_cents'], 860)
        self.assertEqual(detail['card_message'], 'Happy birthday!\nLove, everyone')
        self.assertEqual(detail['occasion'], 'Birthday')
        self.assertIn('8035550102', detail['recipient_text'])
        self.assertNotEqual(detail['customer_id'], saved['recipient_id'])
        before = self.counts()
        self.post('/api/settings', {'tax_rate': '10'})
        self.assertEqual(self.post('/api/quick-ticket/checkout', body), saved)
        self.assertEqual(self.counts(), before)

    def test_house_account_bills_only_payer_and_second_ticket_reuses_both_contacts(self):
        body = self.payload(self.draft(method='house_account', payment_state='house'))
        first = self.post('/api/quick-ticket/checkout', body)
        detail = self.detail(first['entity_id'])
        self.assertEqual(detail['payments'], [])
        self.assertEqual(detail['financial']['due'], 21.4)
        self.assertTrue(detail['financial']['house'])
        url = f"/api/customer/{detail['customer_id']}/profile"
        self.post(url, {'expected_revision':self.get(url)['record_revision'], 'fields':{'attention':'Office'}})
        raw = self.draft(method='house_account', payment_state='house', paper_number='P-124',
            sender={**body['sender'], 'customer_id': detail['customer_id']},
            recipient={**body['recipient'], 'customer_id': first['recipient_id']})
        second = self.post('/api/quick-ticket/checkout', self.payload(raw))
        updated = self.detail(second['entity_id'])
        self.assertIn('Attn: Office', updated['sender_text'])
        self.assertNotIn('Attn: Office', updated['shipping_addr_raw'])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customers').fetchone()[0], 2)
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id IN (?,?)', (first['entity_id'], second['entity_id'])).fetchone()[0], 0)
        payer = self.get(f'/api/collections/accounts/{detail["customer_id"]}')
        self.assertEqual(payer['open_balance'], 42.8)
        recipient = self.get(f'/api/collections/accounts/{first["recipient_id"]}')
        self.assertEqual(recipient['open_balance'], 0)

    def test_manual_card_amounts_are_saved_once_even_when_not_collected_yet(self):
        self.post('/api/settings', {'credit_card_fee_enabled': '1', 'credit_card_fee_rate': '3'})
        for paid in (False, True):
            with self.subTest(paid=paid):
                raw = self.draft(method='credit_card', payment_state='paid' if paid else 'unpaid', payment_confirmed=paid,
                    subtotal='20.00', tax='1.18', credit_fee='0.31', total='21.49',
                    paper_number=f'CARD-{paid}', sender={'name':f'Buyer {paid}','street':'Buyer '+str(paid),'phone':'8035550'+('111' if paid else '222')},
                    recipient={'name':f'Recipient {paid}','street':'Recipient '+str(paid),'phone':'8035550'+('333' if paid else '444')})
                body = self.payload(raw)
                saved = self.post('/api/quick-ticket/checkout', body)
                detail = self.detail(saved['entity_id'])
                self.assertEqual((detail['cc_fee'], detail['tax'], detail['grand_total']), (.31, 1.18, 21.49))
                self.assertEqual(len(detail['payments']), 1 if paid else 0)
                self.assertEqual(detail['financial']['due'], 0 if paid else 21.49)

    def test_paper_totals_survive_rate_changes_and_do_not_require_item_prices(self):
        raw = self.draft(items=[{'name': 'Arrangement'}], method='credit_card',
                         payment_state='paid', payment_confirmed=True,
                         subtotal='34.00', tax='1.13', credit_fee='0', total='35.12')
        with patch.object(self.main, 'checkout_price', side_effect=AssertionError('Repriced paper ticket')):
            body = self.payload(raw)
            self.post('/api/settings', {'credit_card_fee_enabled':'1','credit_card_fee_rate':'3','tax_rate':'10'})
            saved = self.post('/api/quick-ticket/checkout', body)
        detail = self.detail(saved['entity_id'])
        self.assertEqual((detail['subtotal'], detail['tax'], detail['cc_fee'] or 0, detail['grand_total']),
                         (34, 1.13, 0, 35.12))
        self.assertEqual(detail['financial']['paid'], 35.12)
        self.post('/api/quick-ticket/checkout', {**body, 'tax':'1.12'}, 409)

    def test_missing_or_invalid_paper_amounts_do_not_post(self):
        before = self.counts()
        body = self.payload(self.draft())
        for field in ('subtotal', 'tax', 'credit_fee', 'total'):
            for value in (None, '', -1, '0.001', 'NaN', True):
                self.post('/api/quick-ticket/checkout', {**body, field:value}, 400)
        self.assertEqual(self.counts(), before)

    def test_order_and_payment_dates_are_recorded_independently(self):
        day = date.fromisoformat(self.today)
        order_day = (day-timedelta(days=5)).isoformat()
        payment_day = (day-timedelta(days=2)).isoformat()
        saved = self.post('/api/quick-ticket/checkout', self.payload(self.draft(order_date=order_day,
            payment_date=payment_day, payment_state='paid', payment_confirmed=True, method='check', check_number='000123')))
        detail = self.detail(saved['entity_id'])
        self.assertEqual(detail['financial']['business_date'], order_day)
        self.assertEqual(detail['payments'][0]['check_number'], '000123')
        self.assertEqual(financials.date_text(detail['payments'][0]['paid_at'], utc=True), payment_day)
        with closing(self.main.get_db()) as db:
            evidence = db.execute('SELECT * FROM quick_ticket_entries WHERE entity_id=?', (saved['entity_id'],)).fetchone()
            self.assertEqual((evidence['order_day'], evidence['payment_day']), (order_day,payment_day))
            self.assertEqual(financials.date_text(evidence['entered_at'], utc=True), self.today)

    def test_duplicate_paper_number_stops_entire_transaction(self):
        body = self.payload(self.draft())
        self.post('/api/quick-ticket/checkout', body)
        before = self.counts()
        error = self.post('/api/quick-ticket/checkout', {**body,'paper_number':'p-123','request_key':uuid4().hex},400)
        self.assertIn('already entered', error['error'])
        self.assertEqual(self.counts(), before)

    def test_matching_contacts_require_explicit_review_and_same_person_is_created_once(self):
        raw = self.draft()
        raw['recipient'] = raw['sender'].copy()
        first = self.post('/api/quick-ticket/checkout', self.payload(raw))
        self.assertEqual(first['recipient_id'], self.detail(first['entity_id'])['customer_id'])
        self.assertEqual(self.counts()['customers'], 1)
        raw['paper_number'] = 'P-NEW'
        q = self.post('/api/quick-ticket/quote',raw)
        self.assertEqual(q['matches']['sender']['total'],1)
        before = self.counts()
        self.post('/api/quick-ticket/checkout', self.payload(raw),400)
        self.assertEqual(self.counts(),before)
        for role in ('sender','recipient'):raw[role]={**raw[role],'match_token':q['matches'][role]['review_token']}
        self.post('/api/quick-ticket/checkout', self.payload(raw))
        self.assertEqual(self.counts()['customers'],2)

    def test_stale_recipient_edit_rolls_back_order_customer_and_payment(self):
        first = self.post('/api/quick-ticket/checkout', self.payload(self.draft()))
        cid = first['recipient_id']
        selected = next(row for row in self.get('/api/customers/search?q=Quick%20Recipient') if row['customer_id']==cid)
        raw = self.draft(paper_number='P-EDIT',payment_state='paid',payment_confirmed=True,
            recipient={**self.draft()['recipient'],'customer_id':cid,'record_revision':selected['record_revision'],'phone':'8035559999'})
        q = self.post('/api/quick-ticket/quote',raw)
        raw['recipient']['update']=q['updates']['recipient']
        # Reuse the existing buyer so only the tested recipient write can fail.
        raw['sender']['customer_id']=self.detail(first['entity_id'])['customer_id']
        body = self.payload(raw)
        with closing(self.main.get_rw()) as db,db:db.execute("UPDATE customers SET phone='8035558888' WHERE customer_id=?",(cid,))
        before=self.counts()
        self.post('/api/quick-ticket/checkout',body,409)
        self.assertEqual(self.counts(),before)

    def test_confirmed_profile_edit_is_reusable_without_rewriting_earlier_ticket(self):
        first = self.post('/api/quick-ticket/checkout', self.payload(self.draft()))
        cid = first['recipient_id']
        selected = next(row for row in self.get('/api/customers/search?q=Quick%20Recipient') if row['customer_id'] == cid)
        raw = self.draft(paper_number='P-UPDATED',
            sender={**self.draft()['sender'], 'customer_id': self.detail(first['entity_id'])['customer_id']},
            recipient={**self.draft()['recipient'], 'customer_id': cid,
                       'record_revision': selected['record_revision'], 'phone': '8035559999'})
        q = self.post('/api/quick-ticket/quote', raw)
        raw['recipient']['update'] = q['updates']['recipient']
        saved = self.post('/api/quick-ticket/checkout', self.payload(raw))
        self.assertEqual(saved['recipient_id'], cid)
        self.assertIn('8035559999', self.detail(saved['entity_id'])['recipient_text'])
        self.assertIn('8035550102', self.detail(first['entity_id'])['recipient_text'])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT phone FROM customers WHERE customer_id=?', (cid,)).fetchone()[0], '8035559999')

    def test_pickup_without_recipient_has_no_delivery_charge_or_extra_contact(self):
        body = self.payload(self.draft(fulfillment='pickup', recipient={}, delivery_charge='12'))
        saved = self.post('/api/quick-ticket/checkout', body)
        detail = self.detail(saved['entity_id'])
        self.assertIsNone(saved['recipient_id'])
        self.assertEqual(detail['grand_total'], 21.4)
        self.assertEqual(detail['pickup_time'], '12:00')
        self.assertEqual(self.counts()['customers'], 1)

    def test_sales_staff_can_save_manual_delivery_fee_without_route_validation(self):
        self.post('/api/location/settings', {'delivery_distance_enabled': '1',
            'delivery_default': '10', 'delivery_cutoff_miles': '25'})
        self.post('/api/settings', {'tax_delivery': '1', 'credit_card_fee_enabled': '1', 'credit_card_fee_rate': '3'})
        self.owner, _, _ = self.fixture.add_staff('paper-ticket-seller', [(1, 'sales')])
        self.post('/api/staff/register', {'register_id': 1})
        raw = self.draft(delivery_charge='4.25', method='credit_card', payment_state='paid', payment_confirmed=True,
                         credit_fee='0.12', total='25.77', delivery_route_quote='expired-or-invalid-route')
        with patch.object(self.main.delivery_routing, 'checkout_quote', side_effect=AssertionError('Paper intake must not validate routes')):
            q = self.post('/api/quick-ticket/quote', raw)
            self.assertFalse(q['delivery_pending'])
            saved = self.post('/api/quick-ticket/checkout', self.payload(raw))
        detail = self.detail(saved['entity_id'])
        self.assertEqual(detail['delivery_charge'], 4.25)
        self.assertEqual(detail['grand_total'], float(q['total']))
        self.assertEqual(detail['financial']['due'], 0)
        self.assertEqual(len(detail['payments']), 1)
        self.assertGreater(detail['cc_fee'], 0)
        self.assertIsNone(detail['estimated_round_trip_miles'])
        with closing(self.main.get_db()) as db:
            audit = db.execute("SELECT new FROM audit_log WHERE tbl='orders' AND row_id=? AND field='delivery_fee_override'", (str(saved['entity_id']),)).fetchone()
            self.assertEqual(audit['new'], '4.25')

    def test_manual_delivery_fee_accepts_zero_and_rejects_invalid_amounts(self):
        self.post('/api/location/settings', {'delivery_distance_enabled': '1'})
        saved = self.post('/api/quick-ticket/checkout', self.payload(self.draft(delivery_charge='0')))
        self.assertEqual(self.detail(saved['entity_id'])['delivery_charge'], 0)
        before = self.counts()
        for amount in ('', None, '-1', 'NaN', 'Infinity', {}):
            with self.subTest(amount=amount):
                raw = self.draft(delivery_charge=amount, paper_number='BAD-FEE')
                self.post('/api/quick-ticket/quote', raw, 400)
                self.post('/api/quick-ticket/checkout', {**raw, 'expected_total': '0',
                    'expected_payment_total': '0', 'payment_base': '0', 'request_key': uuid4().hex}, 400)
        self.assertEqual(self.counts(), before)

    def test_bad_tender_unconfirmed_payment_future_date_and_tampered_total_do_not_write(self):
        before = self.counts()
        for change in ({'payment_state':'paid'}, {'method':'house_account'}, {'order_date':'9999-01-01'},
                       {'items':[{'name':'Bad','qty':0,'price':10}]}):
            raw=self.draft(**change)
            response=self.owner.post('/api/quick-ticket/quote',json=raw)
            if response.status_code==200:self.post('/api/quick-ticket/checkout',self.payload(raw),400)
            else:self.assertEqual(response.status_code,400,response.text)
        body=self.payload(self.draft())
        self.post('/api/quick-ticket/checkout',{**body,'expected_total':'0'},409)
        self.assertEqual(self.counts(),before)
        driver,_,_=self.fixture.add_staff('quick-driver',[(1,'driver')])
        for path in ('quote','checkout'):self.post('/api/quick-ticket/'+path,body,403,client=driver)

    def test_records_backup_roundtrip_preserves_paper_reference_and_recipient_link(self):
        # The compact API fixture omits reference tables; a full installation
        # includes these before producing a business-record backup.
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        saved=self.post('/api/quick-ticket/checkout',self.payload(self.draft()))
        response=self.owner.get('/api/admin/backup/download?category=records')
        self.assertEqual(response.status_code,200)
        with ZipFile(io.BytesIO(response.content)) as archive:
            rows=[json.loads(row) for row in archive.read('data/quick_ticket_entries.jsonl').splitlines()]
        with closing(self.main.get_db()) as db:
            columns=[row['name'] for row in db.execute('PRAGMA table_info(quick_ticket_entries)')]
        restored=dict(zip(columns,rows[0]))
        self.assertEqual(restored['paper_number'],'P-123')
        self.assertEqual(restored['recipient_id'],saved['recipient_id'])
        preview = self.owner.post('/api/admin/backup/preview', content=response.content,
                                  headers={'Content-Type': 'application/zip'})
        self.assertEqual(preview.status_code, 200, preview.text)
        restored_response = self.owner.post('/api/admin/backup/restore?category=records', content=response.content,
            headers={'Content-Type': 'application/zip', 'X-POS-Restore': 'replace',
                     'X-POS-Backup-Digest': preview.json()['digest']})
        self.assertEqual(restored_response.status_code, 200, restored_response.text)
        with closing(self.main.get_db()) as db:
            self.assertIsNone(db.execute('PRAGMA foreign_key_check').fetchone())
            self.assertEqual(dict(db.execute('SELECT * FROM quick_ticket_entries').fetchone()), restored)
