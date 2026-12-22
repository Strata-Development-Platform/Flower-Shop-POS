"""Touch register shell and checkout adapter using the existing POS write path."""
from contextlib import closing
from copy import deepcopy
import http.client
import sqlite3
from datetime import datetime
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import terminal_print_queue, clover_cloud, clover_display, delivery_routing, financials, order_pricing, payment_types, receivables, staff
    from .request_payloads import json_object
else:
    import terminal_print_queue, clover_cloud, clover_display, delivery_routing, financials, order_pricing, payment_types, receivables, staff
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
        card=pos.checkout_price({**body, 'waive_credit_card_fee': raw.get('waive_credit_card_fee', False),
            'payment':{'method':'credit_card','amount':str(base.total)}}, settings, db, allow_order_exemption=True)
        return {'subtotal':str(base.subtotal),'discount':str(base.discount),'tax':str(base.tax),
            'delivery_charge':str(base.delivery),'base_total':str(base.total),'credit_total':str(card.total),
            'can_waive_card_fee':base.credit_fee_rate > 0,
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
            time_zone=staff.location_time_zone(db,user.location)
            now=datetime.now(ZoneInfo(time_zone))
            register=db.execute('SELECT name FROM registers WHERE id=?',(user.register,)).fetchone()
            terminal = (clover_cloud.terminal(user.location,user.register,pos.DB)
                        if settings.get('clover_register_mode') != 'off' and not pos.DEMO_MODE else None)
            return JSONResponse({'staff':user.name,'staff_id':user.id,'location':user.location,'register':user.register,
                'register_name':register[0] if register else 'Register','shop_name':settings.get('shop_name') or 'Flower Shop POS',
                'has_logo':settings.get('has_shop_logo',False),'today':now.date().isoformat(),'time':now.strftime('%H:%M'),
                'time_zone':time_zone,**pos.order_notifications.client_options(pos, db),
                'clover_required': settings.get('clover_register_mode') == 'required',
                'clover_terminal': bool(terminal),
                'clover_idle': bool(terminal and terminal.idle_display),
                'clover_pending': clover_cloud.pending(db,user),
                'cardpointe_mode': ('sandbox' if pos.cardpointe_pos_sandbox_enabled() else
                    'production' if pos.cardpointe_pos_production_enabled() or pos.cardpointe_production_enabled() else ''),
                'cardpointe_allow_external': True,
                'payment_types':payment_types.choices(db),'delivery_default':settings.get('delivery_default','0'),
                'delivery_routing':delivery_routing.enabled(settings),'can_discount':user.allows('approvals'),
                'can_collect':user.allows('collect') or user.admin},headers={'Cache-Control':'private, no-store'})

    @pos.app.post('/api/register/clover/idle')
    async def retail_clover_idle(request: Request):
        if denied:=await pos.guard(request): return denied
        if pos.DEMO_MODE or request.headers.get('origin') != str(request.base_url).rstrip('/'):
            return fail('Clover requires an authenticated same-origin register.',403)
        user=staff.CURRENT.get()
        state = await run_in_threadpool(clover_display.for_register, pos, user.location, user.register)
        return {'display': state}

    @pos.app.get('/api/register/open-accounts')
    async def retail_register_open_accounts(request: Request):
        if denied:=await pos.guard(request): return denied
        def collect_accounts():
            with pos.CUSTOMER_DIRECTORY.read(pos.DB) as db:
                user=staff.CURRENT.get()
                return receivables.collection_accounts(db, directory=pos.CUSTOMER_DIRECTORY, location=user.location,
                    company=staff.authorized(user, 'company_receivables'))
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

    def checkout_input(raw, *, sandbox=False, clover=False,cardpointe_recovery=None):
        user=staff.CURRENT.get()
        if user.location is None or user.register is None: return fail('Select a selling location and register.',409)
        try:
            if not isinstance(raw.get('request_key'),str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',raw['request_key']):
                raise ValueError('Use a valid checkout reference before completing this sale.')
            with closing(pos.get_db()) as db:
                settings=pos.read_settings(db,location=user.location)
                now=datetime.now(ZoneInfo(staff.location_time_zone(db,user.location)))
                if raw.get('method') == 'credit_card':
                    mode = settings.get('clover_register_mode', 'assigned')
                    if clover and mode == 'off':
                        existing = clover_cloud.installed(db) and db.execute(
                            "SELECT 1 FROM clover_sales WHERE checkout_key=? AND actor=? AND location=? AND register=?",
                            (raw['request_key'],user.id,user.location,user.register)).fetchone()
                        if not existing: return fail('The Clover processor is no longer selected. Reopen the register.',409)
                    explicit_external = (not clover and not sandbox and raw.get('external_card_confirmed') is True
                        and raw.get('card_confirmed') is True)
                    if explicit_external and clover_cloud.pending(db,user):
                        return fail('Recover the earlier Clover sale before recording another card payment.',409)
                    if not clover and (mode == 'required' or (mode == 'assigned' and not explicit_external and clover_cloud.terminal(user.location,user.register,pos.DB))):
                        recoverable=False
                        if cardpointe_recovery in ('uat','production'):
                            prior=db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=?',
                                             (raw['request_key'],)).fetchall()
                            recoverable=len(prior)==1 and pos.cardpointe_pos_attempt_allowed(db,prior[0][0],
                                environment=cardpointe_recovery,actor=str(user.id),location=user.location,
                                register=user.register,kind='register')
                        if not recoverable:
                            return fail('Use the assigned Clover terminal to complete this card sale.',409)
                if 'split_order_id' in raw:
                    if not clover or raw.get('method') != 'credit_card' or raw.get('items') != []:
                        raise ValueError('Use the split payment window on this order.')
                    return dict(raw), 'credit_card', False, False
                body=order_body(raw,settings,now)
                if 'waive_credit_card_fee' in raw:
                    body['waive_credit_card_fee'] = raw['waive_credit_card_fee']
                if 'designer' in raw:
                    body['designer']=raw['designer']
                method=payment_types.tender_code(raw.get('method'))
                if method == payment_types.SPLIT:
                    body['payment_method'] = method
                elif method==payment_types.HOUSE:
                    if not body['customer_id']: raise ValueError('Choose a registered customer for a house-account charge.')
                    body.update(charge_to_house_account=True,payment_method=method)
                else:
                    # Shared checkout validates availability for new sales after looking up saved retries.
                    if method=='credit_card' and not sandbox and raw.get('card_confirmed') is not True:
                        raise ValueError('Confirm the card payment was completed on the terminal.')
                    body['payment']={'method':method,'amount':str(order_pricing.amount(raw.get('payment_amount'),'Payment amount'))}
                    if method=='cash':
                        body['retail_cash_given']=str(order_pricing.amount(raw.get('cash_given',raw.get('payment_amount')),'Cash received'))
                for key in ('expected_total','expected_payment_total','request_key'):
                    if key not in raw: raise ValueError('Refresh the receipt totals before completing this sale.')
                    body[key]=raw[key]
                body['check_number']=raw.get('check_number')
                if raw.get('external_card_confirmed') is True: body['external_card_confirmed']=True
        except (ValueError,ArithmeticError) as exc: return fail(str(exc))
        pickup=raw.get('fulfillment','pickup')=='pickup'
        taken=pickup and (str(body['delivery_date']),str(body['pickup_time'])) <= (now.date().isoformat(),now.strftime('%H:%M'))
        if sandbox and method != 'credit_card': return fail('Choose credit card for sandbox payment.')
        return body, method, pickup, taken

    @pos.app.post('/api/register/checkout')
    async def retail_register_checkout(request: Request):
        if denied:=await pos.guard(request): return denied
        raw=await json_object(request,128*1024)
        prepared=checkout_input(raw)
        if isinstance(prepared,Response): return prepared
        body, method, pickup, taken=prepared
        result=await pos.create_order_body(request,body,retail_checkout=True,retail_pickup=pickup,retail_taken=taken)
        if isinstance(result,Response): return result
        change=order_pricing.ZERO
        if method=='cash': change=order_pricing.amount(body['retail_cash_given'],'Cash received')-Decimal(str(result['grand_total']))
        return {**result,'change':str(change),'receipt_url':f'/print/{result["entity_id"]}/receipt'}

    @pos.app.post('/api/terminal-print/register/clover/sale')
    @pos.app.post('/api/register/clover/sale')
    async def retail_clover_sale(request: Request):
        if denied:=await pos.guard(request): return denied
        if pos.DEMO_MODE or request.headers.get('origin') != str(request.base_url).rstrip('/'):
            return fail('Clover requires an authenticated same-origin register.',403)
        user=staff.CURRENT.get()
        config=clover_cloud.terminal(user.location,user.register,pos.DB)
        if not config: return fail('This register has no Clover terminal.',409)
        raw=await json_object(request,128*1024)
        prepared=checkout_input(raw,sandbox=True,clover=True)
        if isinstance(prepared,Response): return prepared
        body,method,pickup,taken=prepared
        flags=dict(retail_checkout=True,retail_pickup=pickup,retail_taken=taken)
        device_hash=None
        if config.usb_terminal:
            with closing(pos.get_db()) as db:
                paired=terminal_print_queue.browser(db,request.cookies.get(terminal_print_queue.COOKIE))
                if not paired or paired["terminal_id"] != config.usb_terminal or not paired["device_hash"]:
                    return fail('Open the register in the browser paired to its USB connector.',403)
                device_hash=paired["device_hash"]
        quote=await pos.create_order_body(request,deepcopy(body),gateway_preflight=True,clover_preview=True,**flags)
        if isinstance(quote,Response):
            if quote.status_code != 409: return quote
            # Another poll may have posted this sale just before preflight. Only replay an
            # actual Clover checkout, using the normal cashier and payload checks below.
            with closing(pos.get_db()) as db:
                if not clover_cloud.installed(db) or not db.execute(
                        "SELECT 1 FROM clover_sales WHERE checkout_key=? AND state='posted'",
                        (body['request_key'],)).fetchone():
                    return quote
        else:
            try:
                state=await run_in_threadpool(clover_cloud.transact,pos.get_rw,user,config,quote,raw,device_hash)
            except clover_cloud.StockUnavailable as exc:
                return fail(str(exc),409)
            except sqlite3.IntegrityError:
                return fail('Resolve the open Clover sale on this register or terminal first.',503)
            except ValueError:
                return fail('Check the Clover configuration and existing sale reference before retrying.',503)
            except (OSError,http.client.HTTPException):
                return fail('Clover is unreachable. Recover the original sale.',503)
            if state=='rejected':
                return fail('Clover rejected the terminal request. Check merchant authorization and device setup.',409)
            if state=='declined':
                return fail('Clover declined or cancelled the payment.',402)
            if state=='pending' and config.usb_terminal:
                return JSONResponse({'waiting_for_usb':True},202)
            if state=='pending':
                return fail('Clover has not confirmed the payment. Retry to check its status.',503)
        result=await pos.create_order_body(request,body,clover_sale=True,**flags)
        if isinstance(result,Response):
            return fail('Clover payment needs reconciliation. Recover this sale before taking another payment.',503)
        return {**result,'change':'0.00','receipt_url':f'/print/{result["entity_id"]}/receipt'}

    @pos.app.post('/api/register/cardpointe/preflight')
    async def retail_cardpointe_preflight(request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=(pos.gateway_preview_allowed(request) if getattr(pos,'cardpointe_sandbox_ledger_enabled',lambda:False)() else pos.sandbox_admin(request)): return denied
        raw=await json_object(request,128*1024)
        prepared=checkout_input(raw,sandbox=True)
        if isinstance(prepared,Response): return prepared
        body, method, pickup, taken=prepared
        return await pos.create_order_body(request,body,retail_checkout=True,retail_pickup=pickup,
                                           retail_taken=taken,gateway_preflight=True)

    @pos.app.post('/api/register/cardpointe/uat-submit')
    async def retail_cardpointe_submit(request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=(pos.gateway_preview_allowed(request) if getattr(pos,'cardpointe_sandbox_ledger_enabled',lambda:False)() else pos.sandbox_admin(request)): return denied
        if request.headers.get('origin') != str(request.base_url).rstrip('/'):
            return fail('Same-origin HTTPS request required.',403)
        payload=await json_object(request,128*1024)
        if set(payload)!={'order','token','expiry'} or not isinstance(payload['order'],dict):
            return fail('Send a test checkout and token.')
        prepared=checkout_input(payload['order'],sandbox=True,
            cardpointe_recovery='uat' if payload['token'] is None and payload['expiry'] is None else None)
        if isinstance(prepared,Response): return prepared
        body, method, pickup, taken=prepared
        if getattr(pos,'cardpointe_sandbox_ledger_enabled',lambda:False)():
            result=await pos.sandbox_order_submit(request,body,payload['token'],payload['expiry'],
                recovery_body=payload['order'],retail_checkout=True,retail_pickup=pickup,retail_taken=taken)
            if isinstance(result,Response): return result
            result['order'].update(change='0.00',receipt_url=f'/print/{result["order"]["entity_id"]}/receipt')
            return result
        preflight=await pos.create_order_body(request,body,retail_checkout=True,retail_pickup=pickup,
                                              retail_taken=taken,gateway_preflight=True)
        if isinstance(preflight,Response): return preflight
        return await run_in_threadpool(pos.cardpointe_uat_submit,preflight,payload['token'],
                                       payload['expiry'],str(staff.CURRENT.get().id))

    @pos.app.post('/api/register/cardpointe/uat-terminal')
    async def retail_cardpointe_terminal(request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=pos.sandbox_admin(request): return denied
        if request.headers.get('origin') != str(request.base_url).rstrip('/'):
            return fail('Same-origin HTTPS request required.',403)
        prepared=checkout_input(await json_object(request,128*1024),sandbox=True)
        if isinstance(prepared,Response): return prepared
        body, method, pickup, taken=prepared
        preflight=await pos.create_order_body(request,body,retail_checkout=True,retail_pickup=pickup,
                                              retail_taken=taken,gateway_preflight=True)
        if isinstance(preflight,Response): return preflight
        user=staff.CURRENT.get()
        return await run_in_threadpool(pos.cardpointe_terminal_uat_submit,preflight,str(user.id),user.register)


    @pos.app.post('/api/register/cardpointe/production/preflight')
    async def production_retail_preflight(request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=pos.production_payment_guard(request,"sell",pos_checkout=True): return denied
        prepared=checkout_input(await json_object(request,128*1024),sandbox=True)
        if isinstance(prepared,Response): return prepared
        body,method,pickup,taken=prepared
        result = await pos.create_order_body(request,body,retail_checkout=True,retail_pickup=pickup,
            retail_taken=taken,gateway_preflight=True)
        return await run_in_threadpool(pos.remember_production_quote, result, "register")

    @pos.app.post('/api/register/cardpointe/production/submit')
    async def production_retail_payment(request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=pos.production_payment_guard(request,"sell",pos_checkout=True,require_enabled=False): return denied
        payload = await json_object(request,128*1024)
        try:
            raw,token,expiry=pos.production_payment_payload(payload)
        except ValueError as exc:
            return await run_in_threadpool(pos.record_production_failure, fail(str(exc)), payload.get("checkout"), "register")
        prepared=checkout_input(raw,sandbox=True,cardpointe_recovery='production' if token is None and expiry is None else None)
        if isinstance(prepared,Response):
            return await run_in_threadpool(pos.record_production_failure, prepared, raw, "register")
        body,method,pickup,taken=prepared
        result=await pos.production_order_submit(request,body,token,expiry,recovery_body=raw,retail_checkout=True,
            retail_pickup=pickup,retail_taken=taken)
        if isinstance(result,Response):
            return await run_in_threadpool(pos.record_production_failure, result, raw, "register")
        return {**result,'change':'0.00','receipt_url':f'/print/{result["entity_id"]}/receipt'}

