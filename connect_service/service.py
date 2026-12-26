"""Central, operator-run onboarding service. One private database per Stripe environment."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from http.client import HTTPSConnection
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from app.stripe_onboarding import IDENTITY_PATH, managed_shop
from .provider import Provider, VerificationError, require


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
        self.last_check = {}
        self.check_lock = Lock()
        approved = config.get('managed_origins', [])
        require(isinstance(approved, list))
        for origin in approved:
            shop = managed_shop(origin)
            require(shop not in self.shops)
            self.managed.add(shop)
            self.shops[shop] = {'origin':origin}
        self.mode = config['mode']
        self.service = config['service']
        require(self.mode in ('test', 'live') and valid_origin(self.service))
        origins, tokens = {self.service}, set()
        with self.transaction() as db:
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

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            yield db

    def verify_installation(self, shop, token):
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
        expected = installation_digest(self.shops[shop]['origin'])
        require(hmac.compare_digest(supplied, expected))
        with self.transaction() as db:
            db.execute('INSERT OR IGNORE INTO managed_bindings VALUES (?,?)', (shop, supplied))
            pinned = db.execute('SELECT token_sha256 FROM managed_bindings WHERE shop=?', (shop,)).fetchone()
            require(pinned and hmac.compare_digest(supplied, pinned[0]))

    def action(self, shop, token, body):
        registered = self.shops.get(shop)
        require(registered and set(body) == {'origin','mode','action','proof','receipt'}
                and body['mode'] == self.mode and body['origin'] == registered['origin']
                and re.fullmatch('[0-9a-f]{64}', body['proof']))
        if shop in self.managed:
            self.verify_installation(shop, token)
        else:
            require(hmac.compare_digest(digest(token), registered['token_sha256']))
        action = body['action']
        with self.transaction() as db:
            row = db.execute('SELECT * FROM shops WHERE shop=?', (shop,)).fetchone()
            account = row['account']
            if action == 'finish':
                require(row['receipt'] and row['expires'] > time.time() and row['candidate']
                        and hmac.compare_digest(row['proof'], body['proof'])
                        and hmac.compare_digest(row['receipt'], digest(body['receipt']))
                        and account in (None, row['candidate']))
                account = row['candidate']
                db.execute("""UPDATE shops SET account=candidate, kind=COALESCE(kind,'existing'),
                    candidate=NULL, receipt=NULL, proof=NULL, expires=NULL WHERE shop=?""", (shop,))
            elif action == 'authorize':
                require(not row['creation'] or account)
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
                require(account and row['kind'] == 'new')
            elif action == 'status':
                if not account:
                    return {'stage': 'review' if row['creation'] else
                            'authorizing' if (row['expires'] or 0) > time.time() else 'available'}
            else:
                raise VerificationError()
        # Never hold the write lock during Stripe requests. Keep ambiguous creations reserved.
        if action == 'create':
            account = self.provider.create(reference)
            with self.transaction() as db:
                require(db.execute("UPDATE shops SET account=? WHERE shop=? AND creation=? AND account IS NULL",
                                   (account, shop, reference)).rowcount == 1)
        if action in ('create','resume'):
            return {'url': self.provider.onboard(account, registered['origin'])}
        try:
            status = self.provider.status(account)
        except Exception:
            # Preserve identity on revocation or outage. Only the same account can reconnect.
            return {'stage': 'unverified', 'account': account}
        return {'stage': 'connected', 'created': row['kind'] == 'new', **status}

    def callback(self, state, code, denied):
        require(re.fullmatch('[a-zA-Z0-9_-]{43}', state))
        with self.transaction() as db:
            row = db.execute('SELECT * FROM shops WHERE state=?', (digest(state),)).fetchone()
            require(row and row['shop'] in self.shops and row['expires'] > time.time())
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

    @app.post('/v1/onboarding')
    async def action(request: Request):
        try:
            auth = request.headers.get('authorization','')
            require(auth.startswith('Bearer ') and 'origin' not in request.headers)
            require(0 < int(request.headers.get('content-length',0)) <= 2048)
            result = await run_in_threadpool(registry.action, request.headers.get('x-shop',''),
                                             auth[7:], await request.json())
            return JSONResponse({'mode':registry.mode, **result})
        except Exception:
            return JSONResponse({'error':'Unable to verify onboarding. Check the original setup.'}, 409)

    @app.get('/oauth/callback')
    def oauth_callback(request: Request):
        try:
            query = request.query_params
            require(len(query.getlist('state')) == 1 and len(query.getlist('code')) <= 1)
            target = registry.callback(query['state'], query.get('code'), 'error' in query)
            return RedirectResponse(target, 303)
        except Exception:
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
    return application(config, folder/'connections.sqlite', Provider(config))
