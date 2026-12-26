"""Owner-only managed Stripe sandbox quotes, for isolated shops with fictional data."""
import hashlib
import hmac
import json
import re

if __package__:
    from . import storefront_payments, storefront_orders
else:
    import storefront_payments, storefront_orders


def quote(secret, channel, source, cents):
    if type(cents) is not int or not 50 <= cents <= 250000:
        raise ValueError('Choose an unpaid test amount between $0.50 and $2,500.')
    # Never send customer details, record identifiers, SKU or order contents to the platform.
    payload = json.dumps([channel,source,cents], separators=(',',':')).encode()
    return {'channel':channel, 'cents':cents,
            'quote':hmac.new(secret, b'stripe-qualification-v1|'+payload, hashlib.sha256).hexdigest()}


def record(pos, db, channel, source, location):
    if not isinstance(source,str) or not source or len(source)>100:
        raise ValueError('Select a test record.')
    if channel=='website':
        published = db.execute('SELECT published FROM storefront WHERE id=1').fetchone()
        matches = [item for item in json.loads(published[0])['products']
                   if item['sku']==source and not item.get('checkout_addon')] if published and published[0] else []
        if len(matches)!=1:
            raise ValueError('Choose a single published arrangement.')
        item = matches[0]
        raw = {'items':[{'product':item['slug'],'quantity':1,'size':-1,
                         'variant':'','unit_cents':item['price_cents']}]}
        location = storefront_orders.checkout_location(db,location)
        body = dict(storefront_payments.fulfillment_body(None),
                    channel_suffix='Web',items=storefront_payments.published_cart(pos,db,raw))
        priced = storefront_payments.price_checkout(pos,db,body,pos.read_settings(db,location=location),location)
        cents = pos.financials.cents(priced.total)
        source = [source,location]
    elif re.fullmatch('[1-9][0-9]{0,15}',source):
        if channel=='invoice':
            entry = pos.financials.OrderLedger(db,entity_id=int(source)).entries[int(source)]
            if (entry['kind']!='Invoice' or not entry['included'] or entry['house']
                    or pos.order_removal.pending(db,int(source))):
                raise ValueError('Choose an open invoice.')
            cents = entry['due']
        elif channel=='proposal':
            event,contract,_ = pos.payment_requests.proposal(pos,db,'proposal:'+source)
            cents,_ = pos.payment_requests.proposal_balance(db,event,contract,'payment')
        elif channel=='house':
            _,cents = pos.payment_requests.account(pos,db,'customer:'+source)
        else:
            raise ValueError('Unknown sandbox channel.')
    else:
        raise ValueError('Use the internal test record ID.')
    return quote(pos.SECRET,channel,source,cents)
