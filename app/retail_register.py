"""Touch register shell and checkout adapter using the existing POS write path."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import delivery_routing, financials, order_pricing, payment_types, receivables, staff
    from .request_payloads import json_object
else:
    import delivery_routing, financials, order_pricing, payment_types, receivables, staff
    from request_payloads import json_object


def fail(message, status=400):
    return JSONResponse({'error':message},status)


def contact(value):
    if not isinstance(value,dict):
        raise ValueError('Enter valid contact details.')
    result={}
    for field in ('name','address','phone','email'):
        item=value.get(field,'')
        if not isinstance(item,str) or len(item)>2000 or '\0' in item:
            raise ValueError('Enter valid contact details.')
        result[field]=item.strip()
    return result


def order_body(raw, settings, now):
    items=raw.get('items')
    if not isinstance(items,list) or len(items)>200:
        raise ValueError('Use a cart with up to 200 line items.')
    cart=[]
    for item in items:
        if not isinstance(item,dict) or not isinstance(item.get('name'),str) or not 1<=len(item['name'].strip())<=250:
            raise ValueError('Enter an item name of up to 250 characters.')
        if order_pricing.amount(item.get('qty',1),'Quantity')<=0:
            raise ValueError('Quantity must be greater than zero.')
        if item.get('price') is None or str(item['price']).strip() == '':
            raise ValueError('Enter a unit price for every item, including zero for a free item.')
        for key in ('sku','category','variant'):
            if item.get(key) is not None and (not isinstance(item[key],str) or len(item[key])>1000):
                raise ValueError('Enter valid product details.')
        if item.get('product_id') is not None and not isinstance(item['product_id'],(str,int)):
            raise ValueError('Enter a valid product reference.')
        cart.append({**{key:item.get(key) for key in ('name','price','sku','product_id','category','variant')},
                     'qty':item.get('qty',1),'discount':item.get('discount',0)})
    mode=raw.get('fulfillment','pickup')
    if mode not in ('pickup','delivery'):
        raise ValueError('Choose in-store pickup or delivery.')
    sender=contact(raw.get('sender',{}))
    recipient=contact(raw.get('recipient',{}))
    cid=raw.get('customer_id')
    if cid is not None and (type(cid) is not int or cid<=0):
        raise ValueError('Choose a registered customer.')
    instructions=raw.get('delivery_instructions','')
    if not isinstance(instructions,str) or len(instructions)>4000:
        raise ValueError('Enter delivery instructions of up to 4,000 characters.')
    return {'items':cart,'customer_id':cid,'customer_name':sender['name'] or None,
        'sender_name':sender['name'],'sender_address':sender['address'],'sender_phone':sender['phone'],'sender_email':sender['email'],
        'billing_address':sender['address'],'customer_email':sender['email'],
        'recipient_name':recipient['name'],'shipping_address':recipient['address'],
        'recipient_phone':recipient['phone'],'recipient_email':recipient['email'],
        'order_type':'Walk-In / Pickup' if mode=='pickup' else 'Walk-In / Delivery',
        'channel_suffix':'PU' if mode=='pickup' else None,
        'delivery_date':raw.get('delivery_date') or now.date().isoformat(),
        'pickup_time':raw.get('pickup_time') or now.strftime('%H:%M'),
        'delivery_charge':'0' if mode=='pickup' else raw.get('delivery_charge',settings.get('delivery_default','0')),
        'delivery_fee_override':False if mode=='pickup' else raw.get('delivery_fee_override',False),
        'delivery_route_quote':raw.get('delivery_route_quote'),
        'delivery_instructions':instructions,
        'discount_total':'0','wire_out_fee':'0','tips':'0'}


def preview(pos, raw):
    user=staff.CURRENT.get()
    with closing(pos.get_db()) as db:
        db.execute('BEGIN')
        settings=pos.read_settings(db,location=user.location)
        now=datetime.now(ZoneInfo(staff.location_time_zone(db,user.location)))
        body=order_body(raw,settings,now)
        route_pending=False
        if raw.get('fulfillment')=='delivery' and delivery_routing.enabled(settings):
            if body['delivery_route_quote']:
                route=delivery_routing.checkout_quote(body,settings,pos.SECRET,location=user.location,allow_estimate=True)
                if route and route['charge'] is not None and not body['delivery_fee_override']:
                    body['delivery_charge']=route['charge']
            else:
                route_pending=True
        base=pos.checkout_price(body,settings,db)
        card=pos.checkout_price({**body,'payment':{'method':'credit_card','amount':str(base.total)}},settings,db)
        return {'subtotal':str(base.subtotal),'discount':str(base.discount),'tax':str(base.tax),
            'delivery_charge':str(base.delivery),'base_total':str(base.total),'credit_total':str(card.total),
            'credit_card_fee':str(card.credit_fee),'credit_tax':str(card.tax-base.tax),
            'line_totals':{p.line_no:str(p.net) for p in base.lines},'delivery_pending':route_pending}


def install(pos):
    @pos.app.get('/register')
    async def retail_register_page(request: Request):
        if denied:=await pos.guard(request): return denied
        return FileResponse(pos.APP/'static'/'retail-register.html',headers={'Cache-Control':'private, no-store'})

    @pos.app.get('/api/register/context')
    async def retail_register_context(request: Request):
        if denied:=await pos.guard(request): return denied
        user=staff.CURRENT.get()
        if user.location is None or user.register is None:
            return fail('Select a selling location and an active register in the POS first.',409)
        with closing(pos.get_db()) as db:
            settings=pos.read_settings(db,branding=True,location=user.location,register=user.register)
            now=datetime.now(ZoneInfo(staff.location_time_zone(db,user.location)))
            register=db.execute('SELECT name FROM registers WHERE id=?',(user.register,)).fetchone()
            return JSONResponse({'staff':user.name,'location':user.location,'register':user.register,
                'register_name':register[0] if register else 'Register','shop_name':settings.get('shop_name') or 'Flower Shop POS',
                'has_logo':settings.get('has_shop_logo',False),'today':now.date().isoformat(),'time':now.strftime('%H:%M'),
                'payment_types':payment_types.choices(db),'delivery_default':settings.get('delivery_default','0'),
                'delivery_routing':delivery_routing.enabled(settings),'can_discount':user.allows('approvals'),
                'can_collect':user.allows('collect') or user.admin},headers={'Cache-Control':'private, no-store'})

    @pos.app.get('/api/register/open-accounts')
    async def retail_register_open_accounts(request: Request):
        if denied:=await pos.guard(request): return denied
        def collect_accounts():
            with closing(pos.get_db()) as db:
                db.execute('BEGIN')
                report=receivables.Receivables(db, financials.OrderLedger(db))
                accounts,_=report.open_accounts()
                rows=[]
                for account in accounts:
                    profile=report.accounts.profiles.get(account['account_key'],{})
                    customer_id=profile.get('customer_id')
                    if customer_id is None or account['open_balance']<=0: continue
                    unallocated=sum(row['open_balance'] for row in report.late_fees.get(account['account_key'],()))
                    rows.append({'customer_id':customer_id,'name':account['name'] or 'Customer account',
                        'company':profile.get('company') or '', 'balance_cents':account['open_balance'],
                        'payable_cents':account['open_balance']-unallocated,'open_invoices':account['open_invoices']})
                rows.sort(key=lambda row: (row['name'].casefold(),row['customer_id']))
                return {'rows':rows,'total':len(rows),'balance_cents':sum(row['balance_cents'] for row in rows)}
        return await run_in_threadpool(collect_accounts)

    @pos.app.get('/api/register/sku')
    async def retail_register_sku(request: Request, sku: str=''):
        if denied:=await pos.guard(request): return denied
        sku=sku.strip()
        if not sku or len(sku)>120: return fail('Scan or enter a valid SKU.')
        with closing(pos.get_db()) as db:
            rows=[dict(r) for r in db.execute(f'SELECT rowid AS id,{pos.CATALOG_FIELDS} FROM catalog WHERE sku=? COLLATE NOCASE LIMIT 2',(sku,))]
        if not rows: return fail('No product matches this SKU. Add it manually or choose a catalog product.',404)
        if len(rows)>1: return fail('More than one catalog product uses this SKU. Choose the product from the catalog.',409)
        return {'product':rows[0]}

    @pos.app.post('/api/register/quote')
    async def retail_register_quote(request: Request):
        if denied:=await pos.guard(request): return denied
        if staff.CURRENT.get().location is None: return fail('Select a selling location.',409)
        try:
            return await run_in_threadpool(preview,pos,await json_object(request,128*1024))
        except (ValueError,ArithmeticError) as exc: return fail(str(exc))

    @pos.app.post('/api/register/checkout')
    async def retail_register_checkout(request: Request):
        if denied:=await pos.guard(request): return denied
        raw=await json_object(request,128*1024)
        user=staff.CURRENT.get()
        if user.location is None or user.register is None: return fail('Select a selling location and register.',409)
        try:
            if not isinstance(raw.get('request_key'),str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',raw['request_key']):
                raise ValueError('Use a valid checkout reference before completing this sale.')
            with closing(pos.get_db()) as db:
                settings=pos.read_settings(db,location=user.location)
                now=datetime.now(ZoneInfo(staff.location_time_zone(db,user.location)))
                body=order_body(raw,settings,now)
                method=payment_types.tender_code(raw.get('method'))
                if method==payment_types.HOUSE:
                    if not body['customer_id']: raise ValueError('Choose a registered customer for a house-account charge.')
                    body.update(charge_to_house_account=True,payment_method=method)
                else:
                    payment_types.validate_tender(db,method)
                    if method=='credit_card' and raw.get('card_confirmed') is not True:
                        raise ValueError('Confirm the card payment was completed on the terminal.')
                    body['payment']={'method':method,'amount':str(order_pricing.amount(raw.get('payment_amount'),'Payment amount'))}
                    if method=='cash':
                        body['retail_cash_given']=str(order_pricing.amount(raw.get('cash_given',raw.get('payment_amount')),'Cash received'))
                for key in ('expected_total','expected_payment_total','request_key'):
                    if key not in raw: raise ValueError('Refresh the receipt totals before completing this sale.')
                    body[key]=raw[key]
                body['check_number']=raw.get('check_number')
        except (ValueError,ArithmeticError) as exc: return fail(str(exc))
        pickup=raw.get('fulfillment','pickup')=='pickup'
        taken=pickup and (str(body['delivery_date']),str(body['pickup_time'])) <= (now.date().isoformat(),now.strftime('%H:%M'))
        result=await pos.create_order_body(request,body,retail_checkout=True,retail_pickup=pickup,retail_taken=taken)
        if isinstance(result,Response): return result
        change=order_pricing.ZERO
        if method=='cash': change=order_pricing.amount(body['retail_cash_given'],'Cash received')-Decimal(str(result['grand_total']))
        return {**result,'change':str(change),'receipt_url':f'/print/{result["entity_id"]}/receipt'}
