"""Direct-charge qualification for connected test merchants. Never post shop ledgers."""
import json
import logging
import re
import secrets
from urllib.parse import urlsplit

import stripe

from .provider import require

log = logging.getLogger('strata.connect')

CHANNELS = ('pos', 'website', 'invoice', 'proposal', 'house')
LABELS = dict(zip(CHANNELS, ('POS order', 'Website order', 'Invoice', 'Proposal', 'House account')))
EVENTS = {'checkout.session.completed', 'checkout.session.async_payment_succeeded',
          'checkout.session.async_payment_failed', 'checkout.session.expired'}


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS shop_controls(
        shop TEXT PRIMARY KEY, paused INTEGER DEFAULT 0, channels TEXT DEFAULT '[]')""")
    db.execute("""CREATE TABLE IF NOT EXISTS sandbox_checkouts(
        reference TEXT PRIMARY KEY, shop TEXT NOT NULL, account TEXT NOT NULL,
        channel TEXT NOT NULL, cents INTEGER NOT NULL, quote TEXT NOT NULL, session TEXT UNIQUE,
        status TEXT NOT NULL, UNIQUE(shop,quote))""")


def controls(db, shop):
    row = db.execute('SELECT * FROM shop_controls WHERE shop=?', (shop,)).fetchone()
    return (row['paused'], json.loads(row['channels'])) if row else (0, [])


def pending(db, shop):
    return db.execute("""SELECT * FROM sandbox_checkouts WHERE shop=?
                         AND status NOT IN ('paid','expired')""", (shop,)).fetchone()


def ready(status):
    return all(status.get(key) is True for key in ('cards','submitted','payouts'))


def panel(db, shop):
    row = db.execute('SELECT * FROM sandbox_checkouts WHERE shop=? ORDER BY rowid DESC LIMIT 1',
                     (shop,)).fetchone()
    return {'channels':controls(db,shop)[1], 'last':dict(channel=row['channel'], cents=row['cents'],
            status=row['status'], reference=row['reference']) if row else None}


def confirm(registry, row, session):
    """Verify a session retrieved under the pinned merchant or received in a signed event."""
    ref = row['reference']
    require(session['object']=='checkout.session' and session['livemode'] is False
            and session['mode']=='payment' and session['currency']=='usd'
            and session['amount_total']==row['cents'] and session['client_reference_id']==ref
            and session['metadata']['pos_attempt']==ref
            and re.fullmatch('cs_test_[a-zA-Z0-9]+', session['id'])
            and row['session'] in (None, session['id']))
    state = (session['status'],session['payment_status'])
    status = {('complete','paid'):'paid', ('expired','unpaid'):'expired',
              ('open','unpaid'):'open'}.get(state,'review')
    with registry.transaction() as db:
        # A delayed webhook or creation response must never reopen a settled checkout.
        db.execute("""UPDATE sandbox_checkouts SET session=?, status=? WHERE reference=?
                   AND (session IS NULL OR session=?) AND status NOT IN ('paid','expired')""",
                   (session['id'],status,ref,session['id']))
        saved = db.execute('SELECT * FROM sandbox_checkouts WHERE reference=?',(ref,)).fetchone()
        require(saved['session']==session['id'])
        return saved['status']


def start(registry, shop, account, origin, options):
    require(set(options)=={'channel','cents','quote'} and options['channel'] in CHANNELS
            and type(options['cents']) is int and 50<=options['cents']<=250000
            and re.fullmatch('[a-f0-9]{64}',options['quote']))
    channel,cents = options['channel'], options['cents']
    with registry.transaction() as db:
        paused, enabled = controls(db,shop)
        require(not paused and channel in enabled and not pending(db,shop))
        ref = secrets.token_hex(16)
        db.execute("""INSERT INTO sandbox_checkouts(reference,shop,account,channel,cents,quote,status)
                   VALUES (?,?,?,?,?,?,'review')""",(ref,shop,account,channel,cents,options['quote']))
        row = db.execute('SELECT * FROM sandbox_checkouts WHERE reference=?',(ref,)).fetchone()
    # On transport failure the reservation remains in review. Never create a second session.
    return_url = origin+'/stripe-connect-return?checkout='+ref
    session = registry.provider.client.v1.checkout.sessions.create({
        'mode':'payment', 'success_url':return_url, 'cancel_url':return_url,
        'client_reference_id':ref, 'metadata':{'pos_attempt':ref},
        'line_items':[{'quantity':1,'price_data':{'currency':'usd','unit_amount':cents,
                       'product_data':{'name':'Sandbox · '+LABELS[channel]}}}],
    }, options={'stripe_account':account, 'idempotency_key':'shop_test_'+ref}).to_dict()
    require(confirm(registry,row,session)=='open')
    return checkout_url(session)


def checkout_url(session):
    url = session['url']
    parsed = urlsplit(url)
    require(url.isascii() and url.isprintable() and chr(92) not in url
            and parsed.scheme=='https' and parsed.netloc=='checkout.stripe.com'
            and parsed.path=='/c/pay/'+session['id'])
    return {'url':url}


def refresh(registry, shop, account, resume=False):
    with registry.transaction() as db:
        row = pending(db,shop)
    if not row or not row['session']:
        require(not resume)
        return
    require(row['account']==account)
    session = registry.provider.client.v1.checkout.sessions.retrieve(
        row['session'], options={'stripe_account':account}).to_dict()
    state = confirm(registry,row,session)
    if resume:
        require(state=='open')
        return checkout_url(session)


def webhook(registry, raw, signature):
    require(registry.test_checkout)
    event = stripe.Webhook.construct_event(raw,signature,registry.webhook_secret).to_dict()
    require(event['livemode'] is False)
    log.info('webhook received id=%s type=%s', event.get('id'), event.get('type'))
    if event['type'] not in EVENTS:
        log.info('webhook ignored id=%s (event type not subscribed)', event.get('id'))
        return
    session = event['data']['object']
    ref = (session.get('metadata') or {}).get('pos_attempt')
    if not ref:
        log.info('webhook ignored id=%s (no pos_attempt reference)', event.get('id'))
        return
    with registry.transaction() as db:
        row = db.execute('SELECT * FROM sandbox_checkouts WHERE reference=?',(ref,)).fetchone()
    if row:
        require(event['account']==row['account'])
        status = confirm(registry,row,session)
        log.info('webhook processed reference=%s status=%s', ref, status)
    else:
        log.info('webhook ignored reference=%s (no reservation)', ref)
