"""Central, operator-run onboarding service. One private database per Stripe environment."""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from http.client import HTTPSConnection
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.stripe_onboarding import IDENTITY_PATH, managed_shop
from . import sandbox
from .provider import CreateRejected, Provider, VerificationError, require

log = logging.getLogger('strata.connect')


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def valid_origin(origin):
    return re.fullmatch(r'https://[a-zA-Z0-9.-]+(?::[1-9][0-9]{0,4})?', origin)


def installation_digest(origin):
    # Only an operator-approved address. No client headers, redirects or proxy credentials.
    managed_shop(origin)
    with closing(HTTPSConnection(origin.removeprefix('https://'), timeout=5)) as connection:
        connection.request('GET', IDENTITY_PATH)
        response = connection.getresponse()
        require(response.status == 200)
        raw = response.read(257)
        require(len(raw) <= 256)
        result = json.loads(raw)
        require(set(result) == {'token_sha256'} and re.fullmatch('[0-9a-f]{64}', result['token_sha256']))
        return result['token_sha256']


class Registry:
    def __init__(self, path, config, provider):
        self.path, self.provider = path, provider
        self.shops = dict(config.get('shops', {}))
        self.managed = set()
        self.inventory = config.get('managed_origins_file')
        if self.inventory is not None:
            require(isinstance(self.inventory, str) and Path(self.inventory).is_absolute())
            self.approved_origins()
        self.last_check = {}
        self.check_lock = Lock()
        approved = config.get('managed_origins', [])
        require(isinstance(approved, list))
        for origin in approved:
            shop = managed_shop(origin)
            require(shop not in self.shops)
            self.managed.add(shop)
            self.shops[shop] = {'origin':origin}
        self.platform = config['platform']
        self.mode = config['mode']
        self.service = config['service']
        self.webhook_secret = config.get('sandbox_webhook_secret')
        self.test_checkout = bool(self.webhook_secret)
        if self.test_checkout:
            require(self.mode == 'test' and not provider.live and self.webhook_secret.startswith('whsec_'))
        require(self.mode in ('test', 'live') and valid_origin(self.service))
        origins, tokens = {self.service}, set()
        with self.transaction() as db:
            sandbox.migrate(db)
            db.execute("""CREATE TABLE IF NOT EXISTS shops(
                shop TEXT PRIMARY KEY, origin TEXT UNIQUE, platform TEXT, mode TEXT,
                account TEXT UNIQUE, kind TEXT, creation TEXT UNIQUE,
                state TEXT UNIQUE, proof TEXT, expires INTEGER,
                receipt TEXT UNIQUE, candidate TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS managed_bindings(
                shop TEXT PRIMARY KEY, token_sha256 TEXT UNIQUE NOT NULL)""")
            for shop, row in self.shops.items():
                origin = row['origin']
                require(re.fullmatch('[a-z0-9_-]{1,80}', shop) and valid_origin(origin) and origin not in origins)
                if shop not in self.managed:
                    token = row['token_sha256']
                    require(re.fullmatch('[a-f0-9]{64}', token) and token not in tokens)
                    tokens.add(token)
                origins.add(origin)
                params = (shop, origin, config['platform'], self.mode)
                db.execute('INSERT OR IGNORE INTO shops(shop,origin,platform,mode) VALUES(?,?,?,?)', params)
                require(db.execute('SELECT 1 FROM shops WHERE shop=? AND origin=? AND platform=? AND mode=?',
                                   params).fetchone())

    def approved_origins(self):
        """Read the current deployment inventory without trusting caller-provided destinations."""
        if not self.inventory:
            return set()
        fd = os.open(self.inventory, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding='utf-8') as handle:
            info = os.fstat(handle.fileno())
            require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022
                    and info.st_uid in (0, os.geteuid()) and info.st_size <= 1024*1024)
            origins = json.load(handle)
        require(isinstance(origins, list) and all(isinstance(item,str) for item in origins))
        return set(origins)

    def resolve(self, shop, origin):
        registered = self.shops.get(shop)
        if registered:
            require(origin == registered['origin'])
            return registered, shop in self.managed
        require(self.inventory and origin != self.service and managed_shop(origin) == shop
                and origin in self.approved_origins())
        # An existing manual shop or a moved platform must never be claimed by discovery.
        with self.transaction() as db:
            params = (shop, origin, self.platform, self.mode)
            db.execute('INSERT OR IGNORE INTO shops(shop,origin,platform,mode) VALUES(?,?,?,?)', params)
            require(db.execute('SELECT 1 FROM shops WHERE shop=? AND origin=? AND platform=? AND mode=?',
                               params).fetchone())
        return {'origin':origin}, True

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            yield db

    def verify_installation(self, shop, token, origin):
        require(re.fullmatch('[a-f0-9]{64}', token))
        supplied = digest(token)
        with closing(sqlite3.connect(self.path)) as db:
            pinned = db.execute('SELECT token_sha256 FROM managed_bindings WHERE shop=?', (shop,)).fetchone()
        if pinned:
            require(hmac.compare_digest(supplied, pinned[0]))
            return
        # Rate limit first-use checks per approved shop. Never hold a DB lock across HTTPS.
        with self.check_lock:
            now = time.monotonic()
            require(now >= self.last_check.get(shop, 0))
            self.last_check[shop] = now + 5
        expected = installation_digest(origin)
        require(hmac.compare_digest(supplied, expected))
        with self.transaction() as db:
            db.execute('INSERT OR IGNORE INTO managed_bindings VALUES (?,?)', (shop, supplied))
            pinned = db.execute('SELECT token_sha256 FROM managed_bindings WHERE shop=?', (shop,)).fetchone()
            require(pinned and hmac.compare_digest(supplied, pinned[0]))

    def action(self, shop, token, body):
        options = body.get('options', {})
        require(isinstance(options,dict) and (not options or body['action'] in ('channels','checkout','disconnect')))
        require(set(body) - {'options'} == {'origin','mode','action','proof','receipt'}
                and body['mode'] == self.mode and re.fullmatch('[0-9a-f]{64}', body['proof']))
        registered, automatic = self.resolve(shop, body['origin'])
        if automatic:
            self.verify_installation(shop, token, registered['origin'])
        else:
            require(hmac.compare_digest(digest(token), registered['token_sha256']))
        action = body['action']
        with self.transaction() as db:
            row = db.execute('SELECT * FROM shops WHERE shop=?', (shop,)).fetchone()
            account = row['account']
            paused, channels = sandbox.controls(db,shop)
            if paused and action=='status':
                return {'stage':'disconnected' if paused==1 else 'unverified','account':account}
            if action == 'disconnect':
                require(account and options == {'account':account} and not paused and not sandbox.pending(db,shop))
                db.execute('INSERT OR REPLACE INTO shop_controls(shop,paused) VALUES (?,2)',(shop,))
                db.execute('UPDATE shops SET proof=NULL,state=NULL,candidate=NULL,receipt=NULL,expires=NULL WHERE shop=?',(shop,))
            elif action == 'finish':
                require(row['receipt'] and row['expires'] > time.time() and row['candidate']
                        and hmac.compare_digest(row['proof'], body['proof'])
                        and hmac.compare_digest(row['receipt'], digest(body['receipt']))
                        and account in (None, row['candidate']))
                account = row['candidate']
                db.execute('UPDATE shop_controls SET paused=0 WHERE shop=?',(shop,))
                db.execute("""UPDATE shops SET account=candidate, kind=COALESCE(kind,'existing'),
                    candidate=NULL, receipt=NULL, proof=NULL, expires=NULL WHERE shop=?""", (shop,))
            elif action == 'authorize':
                require(not row['creation'] or account)
                require(not sandbox.pending(db,shop))
                state = secrets.token_urlsafe(32)
                db.execute("""UPDATE shops SET state=?, proof=?, expires=?, receipt=NULL, candidate=NULL
                              WHERE shop=?""", (digest(state), body['proof'], time.time()+900, shop))
                return {'url': self.provider.authorize(state)}
            elif action == 'create':
                require(not account and not row['creation']
                        and (not row['expires'] or row['expires'] <= time.time()))
                reference = secrets.token_hex(16)
                db.execute("""UPDATE shops SET creation=?,kind='new',state=NULL,proof=NULL,
                    candidate=NULL,receipt=NULL,expires=NULL WHERE shop=?""", (reference,shop))
            elif action == 'resume':
                require(account and not paused and row['kind'] == 'new')
            elif action in ('channels','checkout','continue_checkout'):
                require(self.test_checkout and account and not paused)
            elif action == 'status':
                if not account:
                    return {'stage': 'review' if row['creation'] else
                            'authorizing' if (row['expires'] or 0) > time.time() else 'available'}
            else:
                raise VerificationError()
        if action == 'disconnect':
            self.provider.disconnect(account)
            with self.transaction() as db:
                require(db.execute('UPDATE shop_controls SET paused=1 WHERE shop=? AND paused=2',(shop,)).rowcount==1)
            return {'stage':'disconnected','account':account}
        # Never hold the write lock during Stripe requests. Keep ambiguous creations reserved.
        if action == 'create':
            try:
                account = self.provider.create(reference)
            except CreateRejected as rejected:
                with self.transaction() as db:
                    released = db.execute(
                        'UPDATE shops SET creation=NULL WHERE shop=? AND creation=? AND account IS NULL',
                        (shop, reference)).rowcount
                log.warning('creation rejected shop=%s reference=%s released=%s detail=%s',
                            shop, reference, released, rejected.detail)
                raise VerificationError('Stripe rejected the account creation (HTTP %s). '
                                        'The reservation was released; open Shop Settings and try again.'
                                        % rejected.detail.get('http_status')) from None
            except Exception:
                log.warning('creation outcome uncertain shop=%s reference=%s; reservation kept',
                            shop, reference)
                raise
            with self.transaction() as db:
                require(db.execute("UPDATE shops SET account=? WHERE shop=? AND creation=? AND account IS NULL",
                                   (account, shop, reference)).rowcount == 1)
            log.info('creation completed shop=%s account=%s reference=%s', shop, account, reference)
        if action in ('create','resume'):
            return {'url': self.provider.onboard(account, registered['origin'])}
        try:
            status = self.provider.status(account)
        except Exception as exc:
            log.warning('status check failed account=%s error=%s', account, type(exc).__name__)
            # Preserve identity on revocation or outage. Only the same account can reconnect.
            return {'stage': 'unverified', 'account': account}
        result = {'stage': 'connected', 'created': row['kind'] == 'new', **status}
        if self.test_checkout:
            if action=='checkout':
                require(sandbox.ready(status))
                return sandbox.start(self,shop,account,registered['origin'],options)
            if action=='continue_checkout':
                require(sandbox.ready(status))
                return sandbox.refresh(self,shop,account,resume=True)
            if action=='status':
                sandbox.refresh(self,shop,account)
            with self.transaction() as db:
                require(not sandbox.controls(db,shop)[0])
                if action=='channels':
                    selected = options['channels']
                    require(set(options)=={'channels'} and isinstance(selected,list)
                            and len(set(selected))==len(selected) and set(selected)<=set(sandbox.CHANNELS)
                            and (not selected or sandbox.ready(status)) and not sandbox.pending(db,shop))
                    db.execute('INSERT OR REPLACE INTO shop_controls(shop,channels) VALUES (?,?)',
                               (shop,json.dumps(selected)))
                result['sandbox'] = sandbox.panel(db,shop)
        return result

    def callback(self, state, code, denied):
        require(re.fullmatch('[a-zA-Z0-9_-]{43}', state))
        with self.transaction() as db:
            row = db.execute('SELECT * FROM shops WHERE state=?', (digest(state),)).fetchone()
            require(row and row['expires'] > time.time() and row['mode'] == self.mode
                    and row['platform'] == self.platform)
            require(row['shop'] in self.shops or (row['shop'] == managed_shop(row['origin'])
                    and row['origin'] in self.approved_origins()))
            shop = row['shop']
            db.execute('UPDATE shops SET state=NULL WHERE shop=?', (shop,))
            if denied:
                db.execute('UPDATE shops SET proof=NULL,expires=NULL WHERE shop=?', (shop,))
                return row['origin'] + '/stripe-connect-return?cancelled=1'
        require(code and len(code) <= 1024)
        account = self.provider.exchange(code)
        require(row['account'] in (None, account))
        receipt = secrets.token_urlsafe(32)
        with self.transaction() as db:
            require(not db.execute('SELECT 1 FROM shops WHERE account=? AND shop<>?', (account, shop)).fetchone())
            require(db.execute("""UPDATE shops SET candidate=?,receipt=?,expires=?
                       WHERE shop=? AND proof=? AND state IS NULL AND expires=? AND expires>?""",
                       (account, digest(receipt), time.time()+180, shop, row['proof'],
                        row['expires'], time.time())).rowcount == 1)
        return row['origin'] + '/stripe-connect-return#' + receipt


def application(config, path, provider):
    registry = Registry(path, config, provider)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.middleware('http')
    async def secure(request, call_next):
        if str(request.base_url).rstrip('/') != registry.service:
            return PlainTextResponse('Invalid service origin.', 403)
        response = await call_next(request)
        response.headers.update({'Cache-Control':'no-store', 'Referrer-Policy':'no-referrer',
                                 'Content-Security-Policy':"default-src 'none'; frame-ancestors 'none'",
                                 'X-Robots-Tag':'noindex, nofollow'})
        return response

    @app.post('/v1/stripe-events')
    async def stripe_events(request: Request):
        try:
            require(registry.test_checkout and 0 < int(request.headers.get('content-length',0)) <= 262144)
            await run_in_threadpool(sandbox.webhook,registry,await request.body(),
                                    request.headers.get('stripe-signature',''))
            return JSONResponse({'received':True})
        except Exception as exc:
            log.warning('webhook rejected error=%s', type(exc).__name__)
            return JSONResponse({'error':'Unable to verify event.'},400)

    @app.post('/v1/discover')
    async def discover(request: Request):
        try:
            require('origin' not in request.headers and 0 < int(request.headers.get('content-length',0)) <= 512)
            body = await request.json()
            require(set(body) == {'origin','mode'} and body['mode'] == registry.mode)
            shop = managed_shop(body['origin'])
            _, automatic = await run_in_threadpool(registry.resolve, shop, body['origin'])
            require(automatic)
            return JSONResponse(dict(body, service=registry.service, shop=shop))
        except Exception as exc:
            log.info('discover rejected error=%s', type(exc).__name__)
            return JSONResponse({'error':'Shop unavailable.'}, 403)

    @app.post('/v1/onboarding')
    async def action(request: Request):
        shop = request.headers.get('x-shop', '')
        try:
            auth = request.headers.get('authorization','')
            require(auth.startswith('Bearer ') and 'origin' not in request.headers)
            require(0 < int(request.headers.get('content-length',0)) <= 2048)
            result = await run_in_threadpool(registry.action, shop, auth[7:], await request.json())
            return JSONResponse({'mode':registry.mode, **result})
        except Exception as exc:
            log.warning('onboarding failed shop=%s error=%s', shop or '?', type(exc).__name__)
            message = str(exc) if isinstance(exc, VerificationError) else ''
            return JSONResponse({'error': (message or 'Unable to verify onboarding. Check the original setup.')[:300]}, 409)

    @app.get('/oauth/callback')
    def oauth_callback(request: Request):
        try:
            query = request.query_params
            require(len(query.getlist('state')) == 1 and len(query.getlist('code')) <= 1)
            target = registry.callback(query['state'], query.get('code'), 'error' in query)
            return RedirectResponse(target, 303)
        except Exception as exc:
            log.warning('oauth callback rejected error=%s', type(exc).__name__)
            return PlainTextResponse('Unable to verify authorization. Return to the original shop and check Stripe status.', 409)

    return app


def create_app():
    """Run behind a trusted HTTPS proxy with access logs disabled for OAuth callbacks."""
    path = Path(os.environ['STRATA_CONNECT_CONFIG'])
    folder = Path(os.environ['STRATA_CONNECT_DATA'])
    require(path.is_absolute() and path.is_file() and not path.stat().st_mode & 0o077
            and folder.is_absolute() and folder.is_dir() and not folder.stat().st_mode & 0o077)
    config = json.loads(path.read_text())
    require(config['mode'] == 'test' or
            (config['mode'] == 'live' and os.environ.get('STRATA_CONNECT_ALLOW_LIVE') == '1'))
    # Do not log Stripe error bodies or token exchange data, even in debug mode.
    import logging
    logging.getLogger('stripe').disabled = True
    connect = logging.getLogger('strata.connect')
    if not connect.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter('connect %(levelname)s %(message)s'))
        connect.addHandler(handler)
    connect.setLevel(logging.INFO)
    connect.propagate = False
    return application(config, folder/'connections.sqlite', Provider(config))
