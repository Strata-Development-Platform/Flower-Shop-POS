"""Previewed order reversals with durable, original-tender refund recording."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import re
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import gateway_checkout, customer_accounts, financials, order_refunds, payment_types, receivables, staff, store_credit, inventory_reservations
    from .request_payloads import json_object
else:
    import gateway_checkout, customer_accounts, financials, order_refunds, payment_types, receivables, staff, store_credit, inventory_reservations
    from request_payloads import json_object


SCHEMA = {
    'order_removal_requests': """CREATE TABLE IF NOT EXISTS order_removal_requests (
        request_key TEXT PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
        state TEXT NOT NULL CHECK(state IN ('pending','complete','cancelled')),
        plan TEXT NOT NULL, reason TEXT NOT NULL, frozen_digest TEXT NOT NULL,
        operator_id INTEGER NOT NULL REFERENCES staff_accounts(id), admin_id INTEGER NOT NULL REFERENCES staff_accounts(id),
        location_id INTEGER NOT NULL REFERENCES locations(id), register_id INTEGER REFERENCES registers(id),
        approved_until INTEGER NOT NULL, created_at TEXT NOT NULL, completed_at TEXT, response TEXT)""",
    'order_removal_returns': """CREATE TABLE IF NOT EXISTS order_removal_returns (
        request_key TEXT NOT NULL REFERENCES order_removal_requests(request_key),
        kind TEXT NOT NULL, payment_id INTEGER NOT NULL, refund_id INTEGER NOT NULL,
        cents INTEGER NOT NULL CHECK(cents>0), reference TEXT NOT NULL, posted_at TEXT NOT NULL,
        credit_entry_id INTEGER, PRIMARY KEY(request_key,kind,payment_id))""",
    'order_reversals': """CREATE TABLE IF NOT EXISTS order_reversals (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        request_key TEXT NOT NULL UNIQUE REFERENCES order_removal_requests(request_key),
        cents INTEGER NOT NULL CHECK(cents>=0), tax_cents INTEGER NOT NULL, snapshot TEXT NOT NULL,
        posted_at TEXT NOT NULL)""",
}


def migrate(db):
    for sql in SCHEMA.values():
        db.execute(sql)
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS order_removal_active ON order_removal_requests(entity_id) WHERE state<>'cancelled'")


def exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='order_removal_requests'").fetchone() is not None


def pending(db, eid):
    return exists(db) and db.execute("SELECT 1 FROM order_removal_requests WHERE entity_id=? AND state='pending'", (eid,)).fetchone() is not None


def active(db, eid):
    return db.execute("SELECT * FROM order_removal_requests WHERE entity_id=? AND state<>'cancelled'", (eid,)).fetchone()


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def frozen(db, eid, workflow=None):
    """Own completed returns are allowed; other changes invalidate the pending plan."""
    order = dict(db.execute('SELECT * FROM orders WHERE entity_id=?', (eid,)).fetchone())
    returns = [dict(r) for r in db.execute('SELECT * FROM order_removal_returns WHERE request_key=?',
                (workflow['request_key'],))] if workflow else []
    order['total_refunded'] = (financials.cents(order['total_refunded']) or 0) - sum(r['cents'] for r in returns if r['kind']=='checkout')
    own_checkout = {r['refund_id'] for r in returns if r['kind']=='checkout'}
    own_collection = {r['refund_id'] for r in returns if r['kind']=='collection'}
    own_credit = {r['credit_entry_id'] for r in returns}
    existing={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    tables = {table:([dict(r) for r in db.execute(f'SELECT * FROM {table} WHERE entity_id=? ORDER BY rowid', (eid,))] if table in existing else [])
              for table in ('payments','order_items','invoice_collections','invoice_adjustments','customer_order_links','receivable_reviews','order_edit_balances')}
    tables['invoice_adjustments'] = [r for r in tables['invoice_adjustments'] if r['id'] not in own_collection]
    tables['checkout_refunds'] = [dict(r) for r in db.execute('SELECT r.* FROM checkout_refunds r JOIN payments p ON p.id=r.payment_id WHERE p.entity_id=? ORDER BY r.id',(eid,)) if r['id'] not in own_checkout]
    tables['credit'] = [dict(r) for r in db.execute('SELECT * FROM store_credit_entries WHERE entity_id=? ORDER BY id',(eid,)) if r['id'] not in own_credit]
    # Account merges and contact corrections require review of the destination account.
    tables['links'] = [dict(r) for r in db.execute('SELECT * FROM customer_account_links ORDER BY rowid')] if 'customer_account_links' in existing else []
    tables['buyer_links'] = customer_accounts.order_links(db).get(eid, order['customer_id'])
    tables['wire'] = [dict(r) for r in db.execute('SELECT * FROM wire_out_orders WHERE entity_id=?',(eid,))]
    tables['late_fees'] = [dict(r) for r in db.execute('SELECT * FROM late_fee_assessments WHERE parent_entity_id=? OR fee_entity_id=?',(eid,eid))]
    return digest([order,tables])


def preview(pos, db, eid):
    order = db.execute('SELECT * FROM orders WHERE entity_id=?',(eid,)).fetchone()
    if not order:
        raise ValueError('Order not found.')
    workflow = active(db, eid)
    if workflow and workflow['state']=='complete':
        return json.loads(workflow['response'])
    if order_refunds.removed(db,eid):
        return {'ok':True,'state':'already_removed','entity_id':eid,'retained_for_accounting':True}
    ledger = financials.OrderLedger(db)
    report = receivables.Receivables(db,ledger)
    entry = ledger.entries[eid]
    key = report.accounts.order_accounts.get(eid)
    customer_id = report.accounts.profiles.get(key,{}).get('customer_id')
    invoice = report.invoice(eid)
    already_cancelled = entry['kind'] == 'Cancelled'
    blockers = []
    def block(message, href=None, *, action=None):
        blocker = {'message':message,'href':href or f'/#order={eid}'}
        if action:
            blocker['action'] = action
        blockers.append(blocker)
    if order['source']!='clone' or order['payment_method']=='fsn-provider':
        block('Imported or provider-paid orders require verified correction in Accounting.','/#reports')
    if gateway_checkout.linked_order(db, eid) and not gateway_checkout.sandbox_order_fully_refunded(db, eid):
        block('Gateway-linked payments require verified processor refunds before removal.','/#reports')
    flags = set(entry['flags'])
    if already_cancelled:
        # A canceled ticket has no live invoice. Its recorded tenders still
        # determine whether there is any money left to return.
        flags.difference_update(('Payment recorded on an order outside sales','Order date is unknown'))
    if entry['kind'] not in ('Invoice','Draft','Cancelled'):
        block(f"This ticket is classified as {entry['kind']} and has no removable sales invoice.",'/#reports')
    if flags:
        block('Accounting found: ' + '; '.join(sorted(flags)) + '.', '/#reports')
    if entry['paid'] and entry['tender_paid'] is None:
        block('The ticket shows a payment but has no original tender record to refund.','/#reports')
    if entry['house'] and entry['kind']=='Invoice':
        if invoice and invoice['open_balance'] is None:
            block(invoice['review_reason'] or 'The House Account balance could not be calculated.','/#house-due')
        elif not invoice and entry['invoice_total'] != 0:
            block('The House Account invoice is missing from receivables.','/#house-due')
    if not already_cancelled and (entry['invoice_total'] or 0)<0:
        block('A credit invoice cannot be removed through this workflow.')
    if db.execute('SELECT 1 FROM invoice_adjustments WHERE entity_id=? AND kind=\'write_off\'',(eid,)).fetchone():
        block('This order has a write-off. Review that adjustment in Accounting before removal.','/#reports')
    for fee in db.execute('SELECT fee_entity_id FROM late_fee_assessments WHERE parent_entity_id=?',(eid,)):
        fee_invoice=report.invoice(fee[0])
        fee_order=db.execute('SELECT * FROM orders WHERE entity_id=?',(fee[0],)).fetchone()
        if (fee_invoice and fee_invoice['open_balance']!=0) or not order_refunds.can_cancel(db,fee_order):
            block('Review and resolve the linked late-fee charges and any fee refunds before removing this order.','/#late-fees')
            break
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='imported_payment_activity'").fetchone() and db.execute('SELECT 1 FROM imported_payment_activity WHERE entity_id=?',(eid,)).fetchone():
        block('Imported payment activity must be reconciled in Accounting.','/#reports')
    relay = pos.wire_out.row_for(db,eid)
    if relay and relay['state']!='ready' and not pos.wire_out.cancellation_verified(relay):
        wire_state = pos.wire_out.state_for(relay)
        if wire_state == 'uncertain':
            message = ('Check whether FSN received the original relay. If FSN confirms it did not, record that '
                       'verification in Wire Out to pause the original and continue removal. If FSN received it, '
                       'link the original FSN order and resolve its cancellation and charges with FSN.')
        elif wire_state == 'sending':
            message = 'The original relay is still sending. Check its status before removing this ticket.'
        else:
            message = ('Resolve the original relay’s cancellation and provider charges with FSN. '
                       'Then check FSN status or have an administrator document the confirmed cancellation before continuing removal.')
        block(message, action='wire_out')
    location = order['selling_location_id'] or 1
    payments = [dict(r) for r in db.execute('SELECT * FROM payments WHERE entity_id=? ORDER BY id',(eid,))]
    collections = [dict(r) for r in db.execute('SELECT * FROM invoice_collections WHERE entity_id=? ORDER BY id',(eid,))]
    collection_payments = {r['payment_id'] for r in collections}
    if any(r['source'] not in ('clone','pos-collection') or (financials.cents(r['amount']) or 0)<=0
           or r['source']=='pos-collection' and r['id'] not in collection_payments for r in payments):
        block('Payment records are incomplete or unsupported. Review the original tenders in Accounting.','/#reports')
    if any((r['collection_location_id'] or 1)!=location for r in payments) or any(r['location_id']!=location for r in collections):
        block('This order includes payments collected at another branch. Resolve the cross-location refunds in Accounting.','/#reports')
    rows=[]
    checkout_records=order_refunds.refundable(db,eid,location)
    collection_records=order_refunds.refundable_collections(db,eid,location)
    checkout_records.extend({'id':p['id'],'method':p['method'],'remaining_cents':0} for p in payments if p['source']=='clone' and p['id'] not in {r['id'] for r in checkout_records})
    collection_records.extend({**p,'remaining_cents':0,'refunded_fee_cents':p['fee_cents'],'refunded_tax_cents':p['fee_tax_cents']} for p in collections if p['id'] not in {r['id'] for r in collection_records})
    for kind, records in (('checkout',checkout_records),('collection',collection_records)):
        for r in records:
            amount=r['remaining_cents']; fee=tax=0
            if kind=='collection':
                fee,tax=order_refunds.collection_fees(r,amount,r['cents']-amount,r['refunded_fee_cents'],r['refunded_tax_cents'])
            original = next(p for p in (payments if kind=='checkout' else collections) if p['id']==r['id'])
            method = payment_types.tender_code(r['method'])
            if method in (payment_types.HOUSE,'fsn-provider','recorded','FSN',None):
                block('The original payment type needs verification before it can be refunded.','/#reports')
            if method==store_credit.METHOD and not customer_id:
                block('Link the original customer account before restoring store credit.')
            rows.append({'kind':kind,'payment_id':r['id'],'method':r['method'],'label':payment_types.label(db,r['method']),
                'received_cents':financials.cents(original['amount']) if kind=='checkout' else original['cents']+original['fee_cents']+original['fee_tax_cents'],
                'principal_cents':amount,'fee_cents':fee,'tax_cents':tax,'cents':amount+fee+tax,
                'check_number':original.get('check_number'),'restore_credit':method==store_credit.METHOD,
                'reference_required':method!='cash' and method!=store_credit.METHOD})
    if order['is_draft'] and payments:
        block('A draft with recorded payments must be reviewed in Accounting.')
    # Overpayment credits are kept separately and must not also be refunded as tender.
    if (not entry['house'] and (not already_cancelled or any(r['cents'] for r in rows))
            and sum((financials.cents(p['amount']) or 0) for p in payments if p['source']=='clone')>(entry['invoice_total'] or 0)):
        block('The recorded payments exceed the invoice. Reconcile the overpayment and any issued store credit first.','/#reports')
    if workflow:
        plan=json.loads(workflow['plan'])
        rows=plan['returns']
        if frozen(db,eid,workflow)!=workflow['frozen_digest']:
            block('The pending removal evidence changed. Review the ticket in Accounting before continuing.','/#reports')
        completed=[dict(r) for r in db.execute('SELECT * FROM order_removal_returns WHERE request_key=?',(workflow['request_key'],))]
    else:
        plan={'entry':entry,'returns':rows,'customer_id':customer_id,'account_key':key,'draft':bool(order['is_draft'])}
        completed=[]
    done={(r['kind'],r['payment_id']):r for r in completed}
    rows=[{**r,'completed':r['cents']==0 or (r['kind'],r['payment_id']) in done,'reference':done.get((r['kind'],r['payment_id']),{}).get('reference','')} for r in rows]
    account_balance=0
    if key:
        totals,_=report.customer_summary(key)
        account_balance=financials.cents(totals['open_balance']) or 0
    credit=store_credit.balance(db,customer_id)
    due = invoice['open_balance'] if invoice else 0 if entry['house'] else entry['due']
    due = 0 if due is None else due
    result={'entity_id':eid,'increment_id':order['increment_id'],'state':'pending' if workflow else 'preview',
        'workflow_key':workflow['request_key'] if workflow else None,'reason':workflow['reason'] if workflow else '',
        'customer_name':report.accounts.profiles.get(key,{}).get('name') or order['customer_name'],
        'customer_id':customer_id,'account_key':key,'draft':plan['draft'],'house':entry['house'],
        'already_cancelled':already_cancelled,
        'charge_cents':0 if plan['draft'] or already_cancelled else plan['entry']['invoice_total'],'due_cleared_cents':due,
        'account_before_cents':account_balance,'account_after_cents':account_balance-due if entry['house'] else account_balance,
        'credit_before_cents':credit,'credit_after_cents':credit+sum(r['cents'] for r in rows if r['restore_credit'] and not r['completed']),
        'refund_cents':sum(r['cents'] for r in rows if not r['restore_credit']),
        'remaining_refund_cents':sum(r['cents'] for r in rows if not r['restore_credit'] and not r['completed']),
        'returns':rows,'blockers':blockers,'can_complete':not blockers and all(r['completed'] for r in rows),
        'restock_options': [] if plan['draft'] else inventory_reservations.restock_options(db, eid)}
    result['digest']=digest([result,frozen(db,eid,workflow)])
    return result


def receipt(db,eid):
    row=active(db,eid)
    return json.loads(row['response']) if row and row['state']=='complete' else None


def authorize_workflow(db, workflow, operator):
    if (workflow['operator_id'],workflow['location_id'],workflow['register_id'])!=(operator.id,operator.location,operator.register) and not operator.admin:
        raise ValueError('This removal belongs to another operator or register. Ask an administrator to resume it.')
    admin=db.execute('SELECT company_role,active,must_change_password FROM staff_accounts WHERE id=?',(workflow['admin_id'],)).fetchone()
    if not operator.admin and (not admin or not admin['active'] or admin['must_change_password'] or admin['company_role'] not in ('owner','admin') or workflow['approved_until']<time.time()):
        raise ValueError('Administrator approval expired. Ask an administrator to resume this removal.')


def mutate(pos,eid,operator,token,body,approved=None):
    action=body.get('action'); key=body.get('request_key')
    if action not in ('start','return','complete','cancel') or not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',key):
        raise ValueError('Choose a removal action and a valid request reference.')
    with closing(pos.get_rw()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        session=staff.session(db,token)
        if not session or session.must_change_password or (session.id,session.location,session.register,session.company_role)!=(operator.id,operator.location,operator.register,operator.company_role) or not session.allows('orders'):
            raise ValueError('Your session changed. Reopen the order before continuing.')
        order=db.execute('SELECT * FROM orders WHERE entity_id=?',(eid,)).fetchone()
        if not order or operator.location!=(order['selling_location_id'] or 1):
            raise ValueError('Select the order’s selling location before removal.')
        if order_refunds.removed(db,eid) and not active(db,eid):
            return preview(pos,db,eid)
        workflow=db.execute('SELECT * FROM order_removal_requests WHERE request_key=?',(key,)).fetchone()
        if workflow and workflow['entity_id']!=eid:
            raise ValueError('This removal reference is already in use.')
        if workflow:
            authorize_workflow(db,workflow,operator)
            if workflow['state']=='complete':
                if action=='return':
                    saved=db.execute('SELECT reference FROM order_removal_returns WHERE request_key=? AND kind=? AND payment_id=?',
                        (key,body.get('kind'),body.get('payment_id'))).fetchone()
                    if not saved or saved['reference']!=str(body.get('reference','')).strip():
                        raise ValueError('This refund reference is already in use. Open the retained removal receipt.')
                if action=='start' and (body.get('digest')!=json.loads(workflow['plan'])['start_digest'] or body.get('reason','').strip()!=workflow['reason']):
                    raise ValueError('This removal reference is already in use.')
                return json.loads(workflow['response'])
            if workflow['state']=='cancelled':
                raise ValueError('This removal was canceled. Review a new preview.')
        if action=='start':
            reason=body.get('reason')
            if not isinstance(reason,str) or not 1<=len(reason.strip())<=500:
                raise ValueError('Enter a removal reason of up to 500 characters.')
            if workflow:
                if reason.strip()!=workflow['reason'] or body.get('digest')!=json.loads(workflow['plan'])['start_digest']:
                    raise ValueError('This removal reference is already in use.')
                return preview(pos,db,eid)
            current=preview(pos,db,eid)
            if current['workflow_key'] or current['state']=='complete':
                raise ValueError('A removal already exists. Reload the order to resume it.')
            if current['blockers']:
                raise ValueError(current['blockers'][0]['message'])
            if body.get('digest')!=current['digest']:
                raise ValueError('The order or account changed. Refresh and review the new removal amounts.')
            identity=approved['id'] if approved else operator.id
            admin=db.execute('SELECT * FROM staff_accounts WHERE id=? AND active=1',(identity,)).fetchone()
            if not admin or admin['company_role'] not in ('owner','admin') or admin['must_change_password'] or approved and admin['password_hash']!=approved['password_hash']:
                raise ValueError('An administrator must approve this removal.')
            if any(r['cents'] for r in current['returns']) and not db.execute('SELECT 1 FROM registers WHERE id=? AND location_id=? AND active=1',(operator.register,operator.location)).fetchone():
                raise ValueError('Select an active register before recording refunds.')
            ledger=financials.OrderLedger(db,entity_id=eid)
            plan={'entry':ledger.entries[eid],'returns':current['returns'],'customer_id':current['customer_id'],
                'account_key':current['account_key'],'draft':current['draft'],'start_digest':current['digest']}
            db.execute('INSERT INTO order_removal_requests VALUES(?,?,\'pending\',?,?,?,?,?,?,?,?,?,NULL,NULL)',
                (key,eid,json.dumps(plan),reason.strip(),frozen(db,eid),operator.id,admin['id'],operator.location,operator.register,int(time.time())+1800,pos.now_iso()))
            pos.audit(db,'orders',eid,'removal_started',None,json.dumps({'request_key':key,'reason':reason.strip(),'approved_by':admin['id']}))
            return preview(pos,db,eid)
        if not workflow:
            raise ValueError('Start and approve the removal before continuing.')
        actor=replace(operator,id=operator.id if operator.admin else workflow['admin_id'])
        view=preview(pos,db,eid)
        if action=='cancel':
            if db.execute('SELECT 1 FROM order_removal_returns WHERE request_key=?',(key,)).fetchone():
                raise ValueError('Refunds have already been recorded. Complete this removal instead of canceling it.')
            db.execute('UPDATE order_removal_requests SET state=\'cancelled\' WHERE request_key=?',(key,))
            pos.audit(db,'orders',eid,'removal_cancelled',key,None)
            return {'ok':True,'state':'cancelled'}
        if view['blockers']:
            raise ValueError(view['blockers'][0]['message'])
        if action=='return':
            if type(body.get('payment_id')) is not int:
                raise ValueError('Choose an original payment.')
            row=next((r for r in view['returns'] if r['kind']==body.get('kind') and r['payment_id']==body.get('payment_id')),None)
            reference=body.get('reference','')
            if not row or not isinstance(reference,str) or len(reference.strip())>200 or any(not c.isprintable() for c in reference):
                raise ValueError('Choose an original payment and a valid refund reference.')
            reference=reference.strip()
            if row['completed']:
                if reference!=row['reference']:
                    raise ValueError('This refund was already recorded with a different reference. Do not return it again.')
                return view
            if not row['restore_credit'] and body.get('returned') is not True or row['reference_required'] and not reference:
                raise ValueError('Confirm the money was returned and enter the processor/check/payment return reference.')
            request=f"remove-{key}-{row['kind']}-{row['payment_id']}"
            request=sha256(request.encode()).hexdigest()
            stamp=pos.now_iso(); credit_id=None
            if row['kind']=='checkout':
                refund_id,_=order_refunds.record(db,eid,actor,request,row['payment_id'],row['principal_cents'],workflow['reason'],stamp)
                db.execute('UPDATE orders SET total_refunded=(coalesce(round(total_refunded*100),0)+?)/100.0 WHERE entity_id=?',(row['principal_cents'],eid))
            else:
                refund_id,_=order_refunds.record_collection(db,eid,actor,{'request_key':request,'payment_id':row['payment_id'],
                    'cents':row['principal_cents'],'expected_refund_cents':row['cents'],'reason':workflow['reason']},stamp)
                credit_id=order_refunds.restore_collection_credit(pos,db,eid,refund_id,row['principal_cents'])
            db.execute('INSERT INTO order_removal_returns VALUES(?,?,?,?,?,?,?,?)',
                (key,row['kind'],row['payment_id'],refund_id,row['principal_cents'],reference,stamp,credit_id))
            pos.audit(db,'orders',eid,'removal_refund',None,json.dumps({'request_key':key,'refund_id':refund_id,'kind':row['kind'],'cents':row['cents'],'method':row['method'],'reference':reference,'approved_by':actor.id}))
            pos.save_version(db,eid,staff.actor(),'removal_refund')
            return preview(pos,db,eid)
        if body.get('digest')!=view['digest'] or not view['can_complete']:
            raise ValueError('Review the current balances and finish recording every refund before completing removal.')
        selected = body.get('restock', [])
        skus = inventory_reservations.restock_selected(db, view['restock_options'], selected)
        for sku in set(skus):
            product = db.execute('SELECT fn_id,sku,name,price,category,stock_status,stock_quantity FROM catalog WHERE sku=?', (sku,)).fetchone()
            if product:
                pos.storefront.catalog_changed(db, product, dict(product))
        if selected:
            pos.audit(db, 'orders', eid, 'inventory_restocked', None, json.dumps(selected))
        plan=json.loads(workflow['plan']); stamp=pos.now_iso(); entry=plan['entry']
        if not view['already_cancelled']:
            db.execute('INSERT INTO order_reversals VALUES(?,?,?,?,?,?)',(eid,key,view['charge_cents'],0 if plan['draft'] else entry['tax'],json.dumps(entry),stamp))
        db.execute('INSERT INTO refunded_order_removals VALUES(?,?,?)',(eid,stamp,actor.id))
        if plan['draft']:
            inventory_reservations.release_for_order(db, eid)
        db.execute('UPDATE orders SET detail_status=\'Cancelled\' WHERE entity_id=?',(eid,))
        db.execute("UPDATE wire_out_orders SET auto_send=0 WHERE entity_id=? AND state='ready'",(eid,))
        result={**view,'ok':True,'state':'complete','removed_at':stamp,'refunds_recorded':True,'retained_for_accounting':True,
            'reason':workflow['reason'],'approved_by':actor.id,'ticket_url':f'/#order={eid}'}
        db.execute("UPDATE order_removal_requests SET state='complete',completed_at=?,response=? WHERE request_key=?",(stamp,json.dumps(result),key))
        verified=receivables.Receivables(db,financials.OrderLedger(db))
        if plan['account_key']:
            summary,_=verified.customer_summary(plan['account_key'])
            if financials.cents(summary['open_balance'])!=view['account_after_cents']:
                raise ValueError('The final account balance did not match the preview. Removal remains pending; review Accounting. Do not repeat completed refunds.')
        if store_credit.balance(db,plan['customer_id'])!=view['credit_after_cents'] or verified.invoice(eid) is not None:
            raise ValueError('The final invoice or store-credit balance did not match the preview. Review Accounting before completing removal.')
        event = 'cancelled_order_removed' if view['already_cancelled'] else 'order_reversal'
        pos.audit(db,'orders',eid,event,None,json.dumps({'request_key':key,'cents':view['charge_cents'],'reason':workflow['reason'],'approved_by':actor.id}))
        pos.save_version(db,eid,staff.actor(),event)
        return result


def install(pos):
    @pos.app.post('/api/order/{eid}/removal/preview')
    async def preview_order_removal(eid:int,request:Request):
        if denied:=await pos.guard(request): return denied
        def read():
            with closing(pos.get_db()) as db,db:
                db.execute('BEGIN')
                return preview(pos,db,eid)
        try: return await run_in_threadpool(read)
        except ValueError as exc: return JSONResponse({'error':str(exc)},409)

    @pos.app.get('/api/order/{eid}/removal')
    async def get_order_removal(eid:int,request:Request):
        if denied:=await pos.guard(request): return denied
        with closing(pos.get_db()) as db:
            return receipt(db,eid) or {'state':'pending' if pending(db,eid) else 'none'}

    @pos.app.post('/api/order/{eid}/removal')
    async def manage_order_removal(eid:int,request:Request):
        if denied:=await pos.guard(request): return denied
        body=await json_object(request);operator=staff.CURRENT.get();approved=None
        credentials=body.pop('admin',None)
        if body.get('action')=='start' and not operator.admin:
            if not isinstance(credentials,dict):return JSONResponse({'error':'An administrator must sign in to approve removal.'},403)
            if not await run_in_threadpool(pos.reserve_auth_attempt,request.client.host if request.client else None):return JSONResponse({'error':'Too many sign-in attempts. Try again later.'},429)
            approved=await run_in_threadpool(pos.verify_staff_credentials,credentials.get('username'),credentials.get('password'))
            credentials.clear()
            if not approved or approved['company_role'] not in ('owner','admin') or approved['must_change_password']:
                return JSONResponse({'error':'Enter valid administrator credentials.'},401)
        try:return await run_in_threadpool(mutate,pos,eid,operator,request.cookies.get(pos.COOKIE),body,approved)
        except ValueError as exc:return JSONResponse({'error':str(exc)},409)

