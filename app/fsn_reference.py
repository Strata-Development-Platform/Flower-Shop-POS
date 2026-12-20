"""Read-only FSN order enrichment, with durable designer references and photos."""
from contextlib import closing
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
from io import BytesIO
import json
import re
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import Response, JSONResponse
from PIL import Image, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import fsn, order_refunds, staff
else:
    import fsn, order_refunds, staff

SCHEMA = {
    'fsn_order_references': '''CREATE TABLE IF NOT EXISTS fsn_order_references (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id) ON DELETE CASCADE,
        environment TEXT NOT NULL CHECK(environment IN ('development','production')),
        order_id TEXT NOT NULL, details TEXT NOT NULL, products TEXT NOT NULL, checked_at TEXT)''',
    'fsn_product_images': '''CREATE TABLE IF NOT EXISTS fsn_product_images (
        entity_id INTEGER NOT NULL REFERENCES orders(entity_id) ON DELETE CASCADE,
        line_no INTEGER NOT NULL, source_url TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
        PRIMARY KEY(entity_id,line_no))''',
    'fsn_inbox_images': '''CREATE TABLE IF NOT EXISTS fsn_inbox_images (
        environment TEXT NOT NULL, order_id TEXT NOT NULL, line_no INTEGER NOT NULL,
        source_url TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL,
        PRIMARY KEY(environment,order_id,line_no),
        FOREIGN KEY(environment,order_id) REFERENCES fsn_orders(environment,order_id) ON DELETE CASCADE)''',
}
IMAGE_HOST = 'cdn.atwilltech.com'
MAX_IMAGE = 4 * 1024 * 1024
PRODUCT = 'MyfsnProduct.apiLoadProductData'


def migrate(db):
    for sql in SCHEMA.values():
        db.execute(sql)


def plain(value, limit=500):
    return value.replace('\0', '').strip()[:limit] if isinstance(value, str) else ''


def split_percent(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,3}(?:\.[0-9]{1,4})?', value):
        return None
    return value if Decimal(value) <= 100 else None


def image_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        return ''
    try:
        url = urlsplit(value)
        if (url.scheme != 'https' or url.hostname != IMAGE_HOST or url.port not in (None, 443)
                or url.username or url.password or url.fragment or not url.path.startswith('/')):
            return ''
        return value
    except ValueError:
        return ''


def product_data(value):
    if not isinstance(value, dict):
        return None
    key = plain(value.get('id'), 120)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}', key):
        return None
    prices = value.get('prices')
    return {'id': key, 'name': plain(value.get('name'), 250),
            'description': plain(value.get('description'), 8000), 'recipe': plain(value.get('recipe'), 12000),
            'image_url': image_url(value.get('imageUrl')),
            'prices': {key: text for key in ('1', '2', '3')
                       if isinstance(prices, dict) and isinstance(text := prices.get(key), str)
                       and re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,2})?', text)}}


def identity(db, order):
    eid = order['entity_id']
    inbound = db.execute('SELECT environment,order_id,details,received_at FROM fsn_orders WHERE entity_id=?', (eid,)).fetchone()
    if inbound:
        return inbound['environment'], inbound['order_id'], json.loads(inbound['details']), inbound['received_at']
    outbound = db.execute("SELECT environment,remote_id FROM wire_out_orders WHERE entity_id=? AND provider='fsn'", (eid,)).fetchone()
    if outbound:
        return (outbound['environment'], outbound['remote_id'], {}, None) if outbound['remote_id'] else None
    channel = (order['channel_suffix'] or '').strip().lower()
    reference = (order['increment_id'] or '').lower()
    if channel not in {'fsn-in', 'fsn-web', 'fsn-test'} and not reference.endswith(('-fsn-in', '-fsn-web', '-fsn-test')):
        return None
    keys = {str(order[name]).strip() for name in ('fsn_number', 'fsn_id') if order[name] and str(order[name]).strip()}
    if len(keys) != 1 or not re.fullmatch(r'[0-9]{1,24}', next(iter(keys))):
        return None
    return ('development' if channel == 'fsn-test' or reference.endswith('-fsn-test') else 'production', keys.pop(), {}, None)


def products_changed(saved, latest):
    if not latest:
        return False
    if len(saved) != len(latest):
        return True
    for old, new in zip(saved, latest):
        for key in ('name', 'description'):
            if old.get(key) != new.get(key):
                return True
        old_product, new_product = old.get('product', {}), new.get('product', {})
        for key in ('id', 'recipe', 'image_url'):
            if old_product.get(key) and new_product.get(key) and old_product[key] != new_product[key]:
                return True
    return False


def public(db, order):
    found = identity(db, order)
    if not found:
        return None
    environment, key, initial, received = found
    saved = db.execute('SELECT * FROM fsn_order_references WHERE entity_id=? AND environment=? AND order_id=?',
                       (order['entity_id'], environment, key)).fetchone()
    latest = json.loads(saved['details']) if saved else initial
    products = json.loads(saved['products']) if saved else initial.get('items', [])
    # References are additional provider evidence, never authoritative POS amounts.
    fields = ('status', 'completed_on', 'currency', 'fill_cents', 'payout_cents', 'charge_cents', 'split_percent', 'filler')
    return {'environment': environment, 'order_id': key, 'checked_at': saved['checked_at'] if saved else None,
            'type': initial.get('type') or latest.get('type'),
            'reference_saved_at': received or (saved['checked_at'] if saved else None),
            **{field: latest.get(field) for field in fields},
            'alternate_phone': latest.get('sender', {}).get('alternate_phone', ''),
            'products': products, 'original_payout_cents': initial.get('payout_cents'),
            'received_cents': db.execute('SELECT coalesce(sum(cents),0) FROM fsn_settlements WHERE environment=? AND order_id=?',
                                         (environment, key)).fetchone()[0],
            'product_reference_changed': bool(saved and products_changed(products, latest.get('items', [])))}


def ledger_reference(db, eid):
    order = db.execute('SELECT * FROM orders WHERE entity_id=?', (eid,)).fetchone()
    reference = public(db, order) if order else None
    return {key: reference.get(key) for key in ('checked_at', 'currency', 'split_percent', 'fill_cents',
            'payout_cents', 'charge_cents')} if reference else None


def available_order(pos, db, eid):
    if __package__:
        from . import fsn_orders
    else:
        import fsn_orders
    order = db.execute(f'SELECT * FROM orders WHERE entity_id=? AND NOT {fsn_orders.rejected_order()}', (eid,)).fetchone()
    if order is None or order_refunds.removed(db, eid):
        raise ValueError('This order is unavailable for FSN reference lookup.')
    return order


def check_connection(pos, environment):
    if pos.DEMO_MODE or not fsn.enabled(pos.get_db) or fsn.active_environment(pos.get_db) != environment:
        raise fsn.ConfigurationError('Enable the matching FSN environment in Wire Services to refresh this reference.')


def refresh(pos, eid):
    if __package__:
        from . import fsn_orders
    else:
        import fsn_orders
    with closing(pos.get_db()) as db:
        order = available_order(pos, db, eid)
        found = identity(db, order)
        prior = public(db, order)
    if not found:
        raise ValueError('This order has no unambiguous FSN reference to look up.')
    environment, key, initial, _ = found
    check_connection(pos, environment)
    client = fsn.Client.from_environment(pos.get_db)
    if client.environment != environment:
        raise fsn.ConfigurationError('The FSN environment changed. Reopen the order and try again.')
    response = client.request(fsn_orders.GET_ORDER, {'orderId': key})
    remote = response.get('order') if isinstance(response, dict) else None
    if not isinstance(remote, dict) or fsn_orders.api_id(remote.get('id')) != key:
        raise fsn.ResponseError('FSN did not confirm the saved order reference.')
    details = fsn_orders.order_details(remote)
    # Keep the first product snapshot, filling missing reference fields only.
    products = json.loads(json.dumps(prior['products'] or details['items']))
    remote_products = {x['product']['id']: x['product'] for x in details['items'] if x.get('product')}
    fetched = {}
    for index, item in enumerate(products):
        product = item.get('product')
        if not product and index < len(details['items']):
            other = details['items'][index]
            if (item['name'], item['description']) == (other['name'], other['description']):
                product = other.get('product')
        if not product:
            continue
        product = dict(product)
        newer = remote_products.get(product['id'])
        if not all(product.get(k) for k in ('recipe', 'image_url', 'description')):
            if not newer or not all(newer.get(k) for k in ('recipe', 'image_url', 'description')):
                if product['id'] not in fetched:
                    try:
                        data = client.request(PRODUCT, {'productId': product['id']})
                        loaded = product_data(data.get('product')) if isinstance(data, dict) else None
                        fetched[product['id']] = loaded if loaded and loaded['id'] == product['id'] else None
                    except fsn.ResponseError:
                        fetched[product['id']] = None
                newer = fetched[product['id']] or newer
            if newer:
                for name, value in newer.items():
                    if not product.get(name):
                        product[name] = value
        item['product'] = product
    with closing(pos.get_rw()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        current = available_order(pos, db, eid)
        if (identity(db, current) or ())[:2] != (environment, key):
            raise fsn.ConfigurationError('The FSN reference changed. Reopen the order and try again.')
        check_connection(pos, environment)
        cached = public(db, current)
        if cached['checked_at'] != prior['checked_at']:
            raise fsn.ConfigurationError('Another refresh finished first. Reopen the reference before refreshing again.')
        db.execute('''INSERT INTO fsn_order_references VALUES(?,?,?,?,?,?) ON CONFLICT(entity_id) DO UPDATE SET
            environment=excluded.environment,order_id=excluded.order_id,details=excluded.details,
            products=excluded.products,checked_at=excluded.checked_at''',
            (eid, environment, key, json.dumps(details), json.dumps(products), pos.now_iso()))
        pos.audit(db, 'fsn_order_references', eid, 'refresh', prior.get('status'), details.get('status'))
        return public(db, current)


def download_image(url):
    url = image_url(url)
    if not url:
        raise ValueError('FSN has not supplied a supported arrangement photo.')
    parsed = urlsplit(url)
    connection = HTTPSConnection(IMAGE_HOST, timeout=10)
    try:
        connection.request('GET', parsed.path + ('?' + parsed.query if parsed.query else ''),
                           headers={'Accept': 'image/jpeg,image/png,image/webp', 'User-Agent': 'Flower Shop POS'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('The arrangement photo is unavailable from FSN.')
        data = response.read(MAX_IMAGE + 1)
        if len(data) > MAX_IMAGE:
            raise ValueError('The arrangement photo exceeds the supported size.')
        with Image.open(BytesIO(data)) as picture:
            if picture.format not in {'JPEG', 'PNG', 'WEBP'} or picture.width * picture.height > 12_000_000:
                raise ValueError('FSN returned an unsupported arrangement photo.')
            mime = Image.MIME[picture.format]
            picture.verify()
        return mime, data
    except (OSError, HTTPException, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError('The arrangement photo could not be loaded.') from exc
    finally:
        connection.close()


def retain_inbox_photos(db, environment, key, eid, details):
    """Keep the accepted designer reference and any already-reviewed photos."""
    for line, item in enumerate(details.get('items', []), 1):
        source = (item.get('product') or {}).get('image_url', '')
        saved = db.execute('''SELECT mime,data FROM fsn_inbox_images
            WHERE environment=? AND order_id=? AND line_no=? AND source_url=?''',
            (environment, key, line, source)).fetchone()
        if saved:
            db.execute('INSERT OR IGNORE INTO fsn_order_references VALUES(?,?,?,?,?,?)',
                       (eid, environment, key, json.dumps(details), json.dumps(details.get('items', [])), None))
            db.execute('INSERT OR IGNORE INTO fsn_product_images VALUES(?,?,?,?,?)',
                       (eid, line, source, saved['mime'], saved['data']))


def inbox_photo(pos, environment, key, index):
    if environment not in {'development', 'production'} or not re.fullmatch(r'[0-9]{1,24}', key):
        raise ValueError('Arrangement reference not found.')
    simulated = getattr(pos, "LIVE_DEMO", False) and environment == "development"
    if not simulated:
        check_connection(pos, environment)

    def current(db):
        row = db.execute('''SELECT * FROM fsn_orders WHERE environment=? AND order_id=?
            AND state NOT IN ('rejected','unavailable') AND phone_cancelled_at IS NULL''', (environment, key)).fetchone()
        user = staff.CURRENT.get()
        if not row or not user or (not user.admin and (user.location is None or not user.allows('sell')
                or row['location_id'] not in (None, user.location))):
            raise ValueError('Arrangement reference not found.')
        details = json.loads(row['details'])
        items = details.get('items', [])
        if not 0 <= index < len(items):
            raise ValueError('Arrangement reference not found.')
        raw = (items[index].get('product') or {}).get('image_url', '')
        source = raw if simulated and re.fullmatch(r"/assets/[a-f0-9]{32}\.webp", raw) else image_url(raw)
        if not source:
            raise ValueError('No supported arrangement photo supplied.')
        return row, details, source

    with closing(pos.get_db()) as db:
        row, details, source = current(db)
        revision = row['revision']
        saved = db.execute('''SELECT mime,data FROM fsn_inbox_images
            WHERE environment=? AND order_id=? AND line_no=? AND source_url=?''',
            (environment, key, index + 1, source)).fetchone()
    if saved:
        return saved['mime'], saved['data']
    if simulated:
        raise ValueError('Demo photo unavailable.')
    mime, data = download_image(source)
    with closing(pos.get_rw()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        check_connection(pos, environment)
        row, details, latest = current(db)
        if latest != source or row['revision'] != revision:
            raise ValueError('The arrangement reference changed. Reopen the order.')
        db.execute('''INSERT INTO fsn_inbox_images VALUES(?,?,?,?,?,?)
            ON CONFLICT(environment,order_id,line_no) DO UPDATE SET
            source_url=excluded.source_url,mime=excluded.mime,data=excluded.data''',
            (environment, key, index + 1, source, mime, data))
        if row['entity_id']:
            retain_inbox_photos(db, environment, key, row['entity_id'], details)
    return mime, data


def photo(pos, eid, line):
    with closing(pos.get_db()) as db:
        order = available_order(pos, db, eid)
        reference = public(db, order)
        if not reference or not 1 <= line <= len(reference['products']):
            raise ValueError('Arrangement reference not found.')
        source = reference['products'][line - 1].get('product', {}).get('image_url', '')
        saved = db.execute('SELECT mime,data FROM fsn_product_images WHERE entity_id=? AND line_no=? AND source_url=?',
                           (eid, line, source)).fetchone()
    if saved:
        return saved['mime'], saved['data']
    check_connection(pos, reference['environment'])
    mime, data = download_image(source)
    with closing(pos.get_rw()) as db, db:
        current = public(db, available_order(pos, db, eid))
        if not current or current['order_id'] != reference['order_id'] or current['environment'] != reference['environment']:
            raise ValueError('The arrangement reference changed. Reopen the order.')
        # Freeze the first metadata snapshot too, so later provider refreshes cannot replace its recipe/photo.
        db.execute('''INSERT OR IGNORE INTO fsn_order_references VALUES(?,?,?,?,?,?)''',
                   (eid, current['environment'], current['order_id'], json.dumps(identity(db, available_order(pos, db, eid))[2]),
                    json.dumps(current['products']), None))
        db.execute('INSERT OR IGNORE INTO fsn_product_images VALUES(?,?,?,?,?)', (eid, line, source, mime, data))
    return mime, data


def install(pos):
    @pos.app.get('/api/fsn/orders/{order_id}/reference-image/{line}')
    async def fsn_inbox_reference_image(request: Request, order_id: str, line: int, environment: str):
        if denied := await pos.guard(request):
            return denied
        try:
            mime, data = await run_in_threadpool(inbox_photo, pos, environment, order_id, line)
            return Response(data, media_type=mime, headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})
        except (ValueError, fsn.ConfigurationError):
            return Response(status_code=404)

    @pos.app.post('/api/order/{eid}/fsn-reference/refresh')
    async def fsn_reference_refresh(request: Request, eid: int):
        if denied := await pos.guard(request):
            return denied
        try:
            return await run_in_threadpool(refresh, pos, eid)
        except fsn.ConfigurationError as exc:
            return JSONResponse({'error': str(exc)}, 409)
        except fsn.ResponseError as exc:
            return JSONResponse({'error': str(exc)}, 502)
        except ValueError as exc:
            return JSONResponse({'error': str(exc)}, 404)

    @pos.app.get('/api/order/{eid}/fsn-reference/image/{line}')
    async def fsn_reference_image(request: Request, eid: int, line: int):
        if denied := await pos.guard(request):
            return denied
        try:
            mime, data = await run_in_threadpool(photo, pos, eid, line)
            return Response(data, media_type=mime, headers={'Cache-Control': 'private, max-age=3600', 'X-Content-Type-Options': 'nosniff'})
        except (ValueError, fsn.ConfigurationError):
            return Response(status_code=404)
