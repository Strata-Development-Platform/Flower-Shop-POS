"""Money returns and charge reversals reconcile across guided order removal."""
from contextlib import closing
from pathlib import Path
import json
import unittest
from unittest.mock import patch

import test_locations
from app import financials, receivables, store_credit


class OrderRemovalTest(unittest.TestCase):
    def setUp(self):
        self.pos=test_locations.LocationTest('runTest');self.pos.setUp();self.addCleanup(self.pos.doCleanups)
        self.main,self.owner=self.pos.main,self.pos.owner
        with closing(self.main.get_rw()) as db,db:
            db.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES('tax_rate','0','Tax','text')")

    def order(self,**extra):
        return self.pos.post(self.owner,'/api/orders',{'payment_method':'cash','delivery_charge':0,
            'new_customer':{'name':'Removal Buyer'},'items':[{'name':'Flowers','price':'100'}],**extra})['entity_id']

    def preview(self,eid,client=None):
        return self.pos.post(client or self.owner,f'/api/order/{eid}/removal/preview',{})

    def action(self,eid,body,status=200,client=None):
        return self.pos.post(client or self.owner,f'/api/order/{eid}/removal',body,status)

    def start(self,eid,view=None,client=None,**extra):
        view=view or self.preview(eid,client)
        return self.action(eid,{'action':'start','request_key':f'remove-order-{eid:016d}',
            'digest':view['digest'],'reason':'Customer cancellation',**extra},client=client)

    def finish(self,eid,view):
        for row in view['returns']:
            if row['completed']:continue
            body={'action':'return','request_key':view['workflow_key'],'kind':row['kind'],'payment_id':row['payment_id'],
                'returned':True,'reference':'terminal-refund-123' if row['reference_required'] else ''}
            view=self.action(eid,body)
            replay=self.action(eid,body)
            self.assertEqual(view['digest'],replay['digest'])
        return self.action(eid,{'action':'complete','request_key':view['workflow_key'],'digest':view['digest']})

    def test_removal_restocks_only_explicit_reusable_quantity_once(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO catalog(fn_id,sku,name,price,stock_status,stock_quantity) VALUES('restock','R-1','Reusable vase',50,'in-stock',3)")
        eid=self.order(payment_method='house_account',charge_to_house_account=True,
                       items=[{'sku':'R-1','name':'Reusable vase','price':'50','qty':2}])
        with closing(self.main.get_rw()) as db, db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='R-1'").fetchone()[0],1)
            db.execute("UPDATE catalog SET sku='R-2' WHERE sku='R-1'")
        pending=self.start(eid)
        row=pending['restock_options'][0]
        self.assertEqual((row['sku'],row['quantity']),('R-2',2))
        choice={'reference':row['reference'],'original_sku':row['original_sku'],'quantity':1}
        body={'action':'complete','request_key':pending['workflow_key'],'digest':pending['digest'],'restock':[choice]}
        self.action(eid,{**body,'restock':[{**choice,'quantity':3}]},409)
        self.assertEqual(self.action(eid,body)['state'],'complete')
        self.assertEqual(self.action(eid,body)['state'],'complete')
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='R-2'").fetchone()[0],2)

    def test_reused_sku_is_not_offered_as_original_product(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO catalog(fn_id,sku,name,price,stock_status,stock_quantity) VALUES('old','REUSE','Old product',50,'in-stock',2)")
        eid=self.order(payment_method='house_account',charge_to_house_account=True,
                       items=[{'sku':'REUSE','name':'Old product','price':'50','qty':1}])
        with closing(self.main.get_rw()) as db, db:
            db.execute("DELETE FROM catalog WHERE sku='REUSE'")
            db.execute("INSERT INTO catalog(fn_id,sku,name,price,stock_status,stock_quantity) VALUES('new','REUSE','New product',50,'in-stock',5)")
        self.assertEqual(self.preview(eid)['restock_options'],[])

    def test_unlimited_pos_sale_does_not_consume_or_offer_restock(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO catalog(fn_id,sku,name,price,stock_status,stock_quantity) VALUES('unlimited','UNLIMITED','Unlimited flowers',50,'in-stock',-1)")
        eid=self.order(payment_method='house_account',charge_to_house_account=True,
                       items=[{'sku':'UNLIMITED','name':'Unlimited flowers','price':'50','qty':100}])
        self.assertEqual(self.preview(eid)['restock_options'],[])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='UNLIMITED'").fetchone()[0],-1)

    def test_cash_removal_preserves_history_and_retries_once(self):
        eid=self.order(payment={'method':'cash','amount':'100'})
        view=self.preview(eid)
        self.assertEqual(view['blockers'],[])
        self.assertEqual((view['refund_cents'],view['charge_cents']),(10000,10000))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM order_removal_requests').fetchone()[0],0)
        pending=self.start(eid,view)
        self.pos.post(self.owner,f'/api/order/{eid}/status',{'status':'Cancelled'},403)
        result=self.finish(eid,pending)
        self.assertEqual(result['state'],'complete')
        self.assertEqual(self.action(eid,{'action':'complete','request_key':result['workflow_key'],'digest':'lost-response'})['state'],'complete')
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM checkout_refunds').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM order_reversals').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id=?',(eid,)).fetchone()[0],1)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            ledger=financials.OrderLedger(db,entity_id=eid)
            totals=financials.summarize(ledger.selection(None,None))
            self.assertEqual((totals['net_invoiced'],totals['net_payments'],totals['known_due']),(0,0,0))
        self.assertTrue(self.pos.get(self.owner,f'/api/order/{eid}')['removed'])
        self.assertEqual(self.pos.get(self.owner,f'/api/order/{eid}/removal')['state'],'complete')

    def test_partial_house_account_returns_cash_clears_due_and_preserves_other_invoice(self):
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        cid=self.pos.get(self.owner,f'/api/order/{eid}')['customer_id']
        other=self.order(customer_id=cid,new_customer=None,payment_method='house_account',charge_to_house_account=True,
                         items=[{'name':'Other flowers','price':'20'}])
        self.pos.post(self.owner,f'/api/collections/{eid}',{'method':'cash','amount':'40','request_key':'partial-removal-payment'})
        view=self.preview(eid)
        self.assertEqual(view['blockers'],[])
        self.assertEqual((view['account_before_cents'],view['account_after_cents'],view['refund_cents']),(8000,2000,4000))
        self.finish(eid,self.start(eid,view))
        with closing(self.main.get_db()) as db:
            report=receivables.Receivables(db,financials.OrderLedger(db))
            self.assertIsNone(report.invoice(eid))
            self.assertEqual(report.invoice(other)['open_balance'],2000)
            self.assertEqual(sum(a['open_balance'] for a in report.open_accounts()[0]),2000)
            self.assertEqual(store_credit.balance(db,cid),0)

    def test_unpaid_house_account_posts_credit_without_money_refund(self):
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        view=self.preview(eid)
        self.assertEqual((view['refund_cents'],view['account_before_cents'],view['account_after_cents']),(0,10000,0))
        self.finish(eid,self.start(eid,view))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM checkout_refunds').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM invoice_adjustments').fetchone()[0],0)
        report=self.pos.get(self.owner,'/api/reports/payment-types')
        self.assertTrue(any(row['activity']=='House Account credit — order reversal' for row in report['rows']))

    def test_canceled_house_ticket_can_be_removed_without_reversing_a_charge_twice(self):
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        customer_id=self.pos.get(self.owner,f'/api/order/{eid}')['customer_id']
        other=self.order(customer_id=customer_id,new_customer=None,payment_method='house_account',
                         charge_to_house_account=True,items=[{'name':'Other flowers','price':'20'}])
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=?",(eid,))
        view=self.preview(eid)
        self.assertEqual(view['blockers'],[])
        self.assertTrue(view['already_cancelled'])
        self.assertEqual((view['charge_cents'],view['due_cleared_cents'],view['account_after_cents']),(0,0,2000))
        result=self.finish(eid,self.start(eid,view))
        self.assertEqual(self.preview(eid)['workflow_key'],result['workflow_key'])
        self.assertTrue(self.pos.get(self.owner,f'/api/order/{eid}')['removed'])
        with closing(self.main.get_db()) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM order_reversals WHERE entity_id=?',(eid,)).fetchone())
            report=receivables.Receivables(db,financials.OrderLedger(db))
            self.assertEqual(report.ledger.entries[eid]['kind'],'Cancelled')
            self.assertEqual(report.invoice(other)['open_balance'],2000)

    def test_canceled_paid_ticket_requires_recorded_return_and_only_returns_it_once(self):
        eid=self.order(payment={'method':'cash','amount':'100'})
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=?",(eid,))
        view=self.preview(eid)
        self.assertEqual(view['blockers'],[])
        self.assertEqual((view['charge_cents'],view['refund_cents']),(0,10000))
        pending=self.start(eid,view)
        self.action(eid,{'action':'complete','request_key':pending['workflow_key'],'digest':pending['digest']},409)
        self.finish(eid,pending)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT cents FROM checkout_refunds').fetchone()[0],10000)
            self.assertIsNone(db.execute('SELECT 1 FROM order_reversals WHERE entity_id=?',(eid,)).fetchone())

    def test_canceled_ticket_with_header_only_payment_still_requires_tender_evidence(self):
        eid=self.order()
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE orders SET detail_status='Cancelled',total_paid=100 WHERE entity_id=?",(eid,))
        self.assertIn('no original tender',self.preview(eid)['blockers'][0]['message'])

    def test_legacy_removed_ticket_returns_success_without_posting_again(self):
        eid=self.order()
        with closing(self.main.get_rw()) as db,db:
            actor=db.execute("SELECT id FROM staff_accounts WHERE company_role='owner'").fetchone()[0]
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=?",(eid,))
            db.execute('INSERT INTO refunded_order_removals VALUES (?,?,?)',(eid,self.main.now_iso(),actor))
        self.assertEqual(self.preview(eid)['state'],'already_removed')
        retry=self.action(eid,{'action':'start','request_key':'legacy-removal-retry'})
        self.assertEqual(retry['state'],'already_removed')
        with closing(self.main.get_db()) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM order_reversals WHERE entity_id=?',(eid,)).fetchone())

    def test_card_refund_requires_reference_and_is_durable_before_finalization(self):
        eid=self.order(payment={'method':'credit_card','amount':'100'},payment_method='credit_card')
        pending=self.start(eid);row=pending['returns'][0]
        body={'action':'return','request_key':pending['workflow_key'],'kind':row['kind'],'payment_id':row['payment_id'],'returned':True}
        self.action(eid,body,409)
        pending=self.action(eid,{**body,'reference':'processor-ref-1'})
        self.assertEqual(self.preview(eid)['returns'][0]['reference'],'processor-ref-1')
        self.action(eid,{'action':'cancel','request_key':pending['workflow_key']},409)
        self.action(eid,{**body,'reference':'different'},409)
        self.finish(eid,pending)

    def test_stale_preview_and_cancel_do_not_post_money(self):
        eid=self.order(payment={'method':'cash','amount':'100'});view=self.preview(eid)
        with closing(self.main.get_rw()) as db,db:db.execute('UPDATE orders SET customer_name=? WHERE entity_id=?',('Corrected Buyer',eid))
        self.action(eid,{'action':'start','digest':view['digest'],'reason':'Cancel','request_key':'stale-removal-12345'},409)
        pending=self.start(eid)
        self.action(eid,{'action':'cancel','request_key':pending['workflow_key']})
        self.assertFalse(self.pos.get(self.owner,f'/api/order/{eid}')['removal_pending'])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM checkout_refunds').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM order_reversals').fetchone()[0],0)

    def test_store_credit_refund_restores_original_customer_once(self):
        source=self.order(items=[{'name':'Credit sale','price':'10'}],payment={'method':'cash','amount':'40'},
            allow_store_credit=True,store_credit_cents=3000)
        cid=self.pos.get(self.owner,f'/api/order/{source}')['customer_id']
        eid=self.order(customer_id=cid,new_customer=None,payment_method='house_account',charge_to_house_account=True,
            items=[{'name':'Flowers','price':'30'}])
        self.pos.post(self.owner,f'/api/collections/{eid}',{'method':'store_credit','amount':'30','request_key':'credit-used-removal'})
        self.finish(eid,self.start(eid))
        with closing(self.main.get_db()) as db:self.assertEqual(store_credit.balance(db,cid),3000)
        activity=self.pos.get(self.owner,'/api/reports/recorded-activity')
        self.assertEqual(activity['totals']['refunds'],0)

    def test_prior_partial_refund_and_split_tenders_return_exact_remaining(self):
        eid=self.order(payment={'method':'cash','amount':'100'})
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE payments SET amount=60 WHERE entity_id=?',(eid,))
            db.execute("INSERT INTO payments(entity_id,method,amount,source,collection_location_id,register_id,paid_at) VALUES(?,'credit_card',40,'clone',1,1,?)",(eid,self.main.now_iso()))
        detail=self.pos.get(self.owner,f'/api/order/{eid}')
        cash=next(row for row in detail['checkout_refundable'] if row['method']=='cash')
        self.pos.post(self.owner,f'/api/order/{eid}/refund',{'payment_id':cash['id'],'cents':2500,'reason':'Prior cash return','request_key':'prior-removal-refund'})
        view=self.preview(eid)
        self.assertEqual([r['cents'] for r in view['returns']],[3500,4000])
        self.finish(eid,self.start(eid,view))
        with closing(self.main.get_db()) as db:self.assertEqual(db.execute('SELECT sum(cents) FROM checkout_refunds').fetchone()[0],10000)

    def test_refunds_and_sales_reversal_use_their_actual_dates(self):
        with patch.object(self.main,'now_iso',return_value='2026-10-01T16:00:00+00:00'):
            eid=self.order(payment={'method':'cash','amount':'100'})
        with patch.object(self.main,'now_iso',return_value='2026-11-24T16:00:00+00:00'):
            self.finish(eid,self.start(eid))
        def metrics(day):
            report=self.pos.get(self.owner,f'/api/reports/pos-summary?from={day}&to={day}')
            return {r['label']:r['value'] for r in report['metrics']}
        old,new=metrics('2026-10-01'),metrics('2026-11-24')
        self.assertEqual((old['Net sales (before tax)'],old['POS money received']),(100,100))
        self.assertEqual((new['Net sales (before tax)'],new['POS money returned']),(-100,100))

    def test_staff_needs_scoped_admin_approval_and_cannot_modify_other_workflow(self):
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        worker,_,_=self.pos.add_staff('removal-worker',[(1,'sales')])
        view=self.preview(eid,worker)
        payload={'action':'start','request_key':'staff-removal-key-123','digest':view['digest'],'reason':'Cancel'}
        self.action(eid,payload,403,worker)
        pending=self.action(eid,{**payload,'admin':{'username':'admin','password':'owner password long'}},client=worker)
        self.assertFalse(self.pos.get(worker,'/api/staff/session')['admin'])
        result=self.action(eid,{'action':'complete','request_key':pending['workflow_key'],'digest':pending['digest']},client=worker)
        self.assertEqual(result['state'],'complete')

    def test_draft_has_no_financial_reversal_or_refund(self):
        eid=self.order()
        self.pos.post(self.owner,f'/api/order/{eid}/draft',{'is_draft':True})
        view=self.preview(eid)
        self.assertEqual(view['blockers'],[])
        self.assertEqual((view['charge_cents'],view['refund_cents']),(0,0))
        self.finish(eid,self.start(eid,view))
        with closing(self.main.get_db()) as db:
            self.assertEqual(financials.summarize(financials.OrderLedger(db,entity_id=eid).selection(None,None))['net_invoiced'],0)

    def test_card_collection_fees_and_recorded_tax_are_refunded_exactly(self):
        self.pos.post(self.owner,'/api/settings',{'tax_rate':'7','credit_card_fee_enabled':True,'credit_card_fee_rate':'3','tax_credit_card_fee':True})
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        cid=self.pos.get(self.owner,f'/api/order/{eid}')['customer_id']
        endpoint=f'/api/collections/accounts/{cid}'
        quote=self.pos.post(self.owner,endpoint+'/quote',{'method':'credit_card','amount':'50'})
        self.pos.post(self.owner,endpoint,{'method':'credit_card','amount':'50','request_key':'fee-card-removal','quote_hash':quote['quote_hash']})
        with closing(self.main.get_db()) as db:
            row=dict(db.execute('SELECT * FROM invoice_collections WHERE entity_id=?',(eid,)).fetchone())
        self.assertGreater(row['fee_cents'],0)
        self.assertGreater(row['fee_tax_cents'],0)
        view=self.preview(eid)
        self.assertEqual(view['returns'][0]['cents'],5000+row['fee_cents']+row['fee_tax_cents'])
        self.pos.post(self.owner,'/api/settings',{'tax_rate':'0','tax_credit_card_fee':False})
        self.finish(eid,self.start(eid))
        with closing(self.main.get_db()) as db:
            refund=dict(db.execute('SELECT * FROM invoice_adjustments WHERE entity_id=?',(eid,)).fetchone())
            self.assertEqual((refund['cents'],refund['fee_cents'],refund['fee_tax_cents']),(5000,row['fee_cents'],row['fee_tax_cents']))

    def test_bulk_account_collection_cannot_pay_a_pending_removal(self):
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        cid=self.pos.get(self.owner,f'/api/order/{eid}')['customer_id']
        self.start(eid)
        quote=self.pos.post(self.owner,f'/api/collections/accounts/{cid}/quote',{'method':'cash','amount':'20'})
        self.pos.post(self.owner,f'/api/collections/accounts/{cid}',{'method':'cash','amount':'20','request_key':'blocked-account-collect',
            'quote_hash':quote['quote_hash']},400)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM invoice_collections WHERE entity_id=?',(eid,)).fetchone()[0],0)

    def test_completed_removal_and_pending_refund_evidence_survive_records_backup(self):
        done=self.order(payment={'method':'cash','amount':'100'})
        self.finish(done,self.start(done))
        pending_id=self.order(payment={'method':'cash','amount':'100'})
        pending=self.start(pending_id)
        row=pending['returns'][0]
        self.action(pending_id,{'action':'return','request_key':pending['workflow_key'],'kind':row['kind'],'payment_id':row['payment_id'],'returned':True})
        with closing(self.main.get_rw()) as db:db.executescript(Path('src/schema_reference.sql').read_text())
        backup=self.owner.get('/api/admin/backup/download?category=records')
        self.assertEqual(backup.status_code,200,backup.text if backup.status_code!=200 else '')
        headers={'Content-Type':'application/zip'}
        review=self.owner.post('/api/admin/backup/preview',content=backup.content,headers=headers)
        self.assertEqual(review.status_code,200,review.text)
        restored=self.owner.post('/api/admin/backup/restore?category=records',content=backup.content,
            headers={**headers,'X-POS-Restore':'replace','X-POS-Backup-Digest':review.json()['digest']})
        self.assertEqual(restored.status_code,200,restored.text)
        login=self.owner.post('/login',data={'username':'admin','password':'owner password long'})
        self.assertEqual(login.status_code,303,login.text)
        self.pos.post(self.owner,'/api/staff/location',{'location_id':1})
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        self.assertEqual(self.pos.get(self.owner,f'/api/order/{done}/removal')['state'],'complete')
        resumed=self.preview(pending_id)
        self.assertEqual(resumed['blockers'],[])
        self.assertTrue(resumed['returns'][0]['completed'])
        self.finish(pending_id,resumed)

    def test_stale_pending_order_and_wrong_branch_cannot_post_refunds(self):
        eid=self.order(payment={'method':'cash','amount':'100'})
        pending=self.start(eid)
        row=pending['returns'][0]
        with closing(self.main.get_rw()) as db,db:db.execute('UPDATE orders SET grand_total=101 WHERE entity_id=?',(eid,))
        self.action(eid,{'action':'return','request_key':pending['workflow_key'],'kind':row['kind'],'payment_id':row['payment_id'],'returned':True},409)
        self.pos.post(self.owner,'/api/staff/location',{'location_id':self.pos.branch})
        self.action(eid,{'action':'complete','request_key':pending['workflow_key'],'digest':pending['digest']},403)
        with closing(self.main.get_db()) as db:self.assertEqual(db.execute('SELECT count(*) FROM checkout_refunds').fetchone()[0],0)

    def test_final_balance_mismatch_rolls_back_removal_but_preserves_completed_refunds(self):
        eid=self.order(payment_method='house_account',charge_to_house_account=True)
        self.pos.post(self.owner,f'/api/collections/{eid}',{'method':'cash','amount':'40','request_key':'rollback-refund-payment'})
        view=self.start(eid);row=view['returns'][0]
        view=self.action(eid,{'action':'return','request_key':view['workflow_key'],'kind':row['kind'],'payment_id':row['payment_id'],'returned':True})
        original=receivables.Receivables.customer_summary
        def bad_balance(report,key):
            summary,invoices=original(report,key)
            if report.db.execute('SELECT 1 FROM order_reversals WHERE entity_id=?',(eid,)).fetchone():
                summary={**summary,'open_balance':summary['open_balance']+1}
            return summary,invoices
        with patch.object(receivables.Receivables,'customer_summary',bad_balance):
            self.action(eid,{'action':'complete','request_key':view['workflow_key'],'digest':view['digest']},409)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM order_reversals').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM invoice_adjustments WHERE entity_id=?',(eid,)).fetchone()[0],1)
        self.finish(eid,self.preview(eid))


if __name__=='__main__':unittest.main()
