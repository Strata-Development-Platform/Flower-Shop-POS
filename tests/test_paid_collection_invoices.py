"""Collectors can offer only the invoices settled by their own payment."""
from contextlib import closing, nullcontext
from io import BytesIO
from uuid import uuid4
import unittest
from unittest.mock import Mock, patch
from pypdf import PdfReader

import test_email_print_pdf
from app import financials


class PaidCollectionInvoicesTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_email_print_pdf.EmailPrintPdfTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        self.eid, self.key = self.pos.eid, self.pos.key

    def post(self, path, body, status=200, client=None):
        return self.pos.pos.post(client or self.owner,path,body,status)

    def get(self, path, status=200, client=None):
        return self.pos.pos.get(client or self.owner,path,status)

    def collect(self, eid=None, amount='26.40', client=None):
        return self.post(f'/api/collections/{eid or self.eid}',{'method':'cash','amount':amount,'request_key':uuid4().hex},client=client)

    def endpoint(self, collection):
        return f"/api/collections/receipt/{collection['collection_id']}/paid-invoices"

    def test_partial_payment_does_not_offer_paid_invoice_and_settled_invoice_is_stamped_with_local_date(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE locations SET settings=? WHERE id=1", ('{"display_time_zone":"America/New_York"}',))
        with patch.object(self.main,'now_iso',return_value='2026-11-24T02:00:00+00:00'):
            partial = self.collect(amount='10')
            self.assertEqual(self.get(self.endpoint(partial))['invoice_ids'],[])
            final = self.collect(amount='16.40')
        options = self.get(self.endpoint(final))
        self.assertEqual(options['invoice_ids'],[self.eid])
        self.assertEqual(options['invoices'][0]['paid_on'],'2026-11-23')
        printed = self.owner.get(f'/print/{self.eid}/invoice').text
        self.assertIn('class="paid-stamp"',printed)
        self.assertIn('<strong>PAID</strong>',printed)
        self.assertIn('Paid on 2026-11-23',printed)
        scope = {'document':'paid_invoices','account_key':self.key,'invoice_ids':options['invoice_ids']}
        preview = self.post(self.endpoint(final)+'/preview',scope)
        self.assertEqual(preview['rows'][0]['paid_on'],'2026-11-23')
        relay = Mock()
        payload = {**scope,'digest':preview['digest'],'request_key':uuid4().hex}
        with patch.object(self.main.smtp_relay,'connected',return_value=nullcontext(relay)):
            self.post(self.endpoint(final)+'/send',payload)
            self.post(self.endpoint(final)+'/send',payload)
        relay.send_message.assert_called_once()
        message = relay.send_message.call_args.args[0]
        attachment = next(message.iter_attachments())
        text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(attachment.get_payload(decode=True))).pages)
        self.assertIn('PAID',text)
        self.assertIn('2026-11-23',text)

    def test_account_payment_offers_only_fully_paid_allocations_and_batches_them_in_one_email(self):
        cid = int(self.key.split(':')[1])
        second = self.pos.order(customer_id=cid,new_customer=None)
        third = self.pos.order(customer_id=cid,new_customer=None)
        endpoint = f'/api/collections/accounts/{cid}'
        body = {'method':'cash','amount':'60'}
        quote = self.post(endpoint+'/quote',body)
        result = self.post(endpoint,{**body,'request_key':uuid4().hex,'quote_hash':quote['quote_hash']})
        options = self.get(self.endpoint(result))
        self.assertEqual(options['invoice_ids'],[self.eid,second])
        self.assertNotIn(third,options['invoice_ids'])
        scope = {'document':'paid_invoices','account_key':self.key,'invoice_ids':options['invoice_ids']}
        preview = self.post(self.endpoint(result)+'/preview',scope)
        relay = Mock()
        with patch.object(self.main.smtp_relay,'connected',return_value=nullcontext(relay)):
            outcome = self.post(self.endpoint(result)+'/send',{**scope,'digest':preview['digest'],'request_key':uuid4().hex})
        self.assertEqual(outcome['sent'],[self.key])
        relay.send_message.assert_called_once()
        message = relay.send_message.call_args.args[0]
        attachments = list(message.iter_attachments())
        self.assertEqual({part.get_filename() for part in attachments},{f'invoice-{self.eid}.pdf',f'invoice-{second}.pdf'})
        self.assertIn('paid invoice copies',message.get_body(preferencelist=('plain',)).get_content())
        for part in attachments:
            pdf = PdfReader(BytesIO(part.get_payload(decode=True)))
            self.assertIn('PAID','\n'.join(page.extract_text() for page in pdf.pages))
        self.assertNotIn('paid-stamp', self.owner.get(f'/print/{third}/invoice').text.split('</style>')[1])
        self.post(self.endpoint(result)+'/preview',{**scope,'invoice_ids':[third]},409)

    def test_collection_email_scope_does_not_grant_company_receivables_or_other_collectors_access(self):
        cashier, _, _ = self.pos.pos.add_staff('copy-cashier',[(1,'sales'),(1,'collect')])
        self.post('/api/staff/register',{'register_id':1},client=cashier)
        result = self.collect(client=cashier)
        endpoint = self.endpoint(result)
        options = self.get(endpoint,client=cashier)
        scope = {'document':'paid_invoices','account_key':self.key,'invoice_ids':options['invoice_ids']}
        self.post('/api/receivables/email/preview',scope,403,client=cashier)
        self.post(endpoint+'/preview',scope,client=cashier)
        self.get(endpoint,404)
        self.post(endpoint+'/preview',scope,404)
        self.post(endpoint+'/preview',{**scope,'account_keys':[self.key]},409,client=cashier)
        self.post(endpoint+'/preview',{**scope,'document':'ledger'},409,client=cashier)
        unrelated = self.pos.order()
        self.post(endpoint+'/preview',{**scope,'invoice_ids':[unrelated]},409,client=cashier)

    def test_refunds_after_email_preview_prevent_sending_a_stale_paid_copy(self):
        result = self.collect()
        endpoint = self.endpoint(result)
        scope = {'document':'paid_invoices','account_key':self.key,'invoice_ids':[self.eid]}
        preview = self.post(endpoint+'/preview',scope)
        self.post(f'/api/collections/{self.eid}/adjustments',{'kind':'refund','collection_id':result['collection_id'],
            'amount':'5','reason':'Returned flowers','request_key':uuid4().hex})
        with patch.object(self.main.smtp_relay,'connected') as connect:
            self.post(endpoint+'/send',{**scope,'digest':preview['digest'],'request_key':uuid4().hex},409)
            connect.assert_not_called()
        self.assertNotIn('<strong>PAID</strong>', self.owner.get(f'/print/{self.eid}/invoice').text)


if __name__ == '__main__':
    unittest.main()
