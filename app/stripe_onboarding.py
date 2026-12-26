"""Shop client for Strata-hosted onboarding. No Stripe API credentials or payment calls."""
import hashlib
import hmac
import json
import os
import re
import stat
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


IDENTITY_PATH = '/api/stripe/installation'
HOST_DEFAULTS = Path('/etc/flower-shop-pos/stripe-connect.json')


def host_settings():
    """One non-secret service address per host. Supervisor overrides take precedence."""
    if 'POS_STRIPE_CONNECT_SERVICE' in os.environ:
        return os.environ['POS_STRIPE_CONNECT_SERVICE'], os.getenv('POS_STRIPE_CONNECT_MODE', 'test')
    try:
        fd = os.open(HOST_DEFAULTS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return '', 'test'
    with os.fdopen(fd, encoding='utf-8') as f:
        info, directory = os.fstat(f.fileno()), HOST_DEFAULTS.parent.stat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 4096
                or any(item.st_uid != 0 or item.st_mode & 0o022 for item in (info, directory))):
            raise ValueError('Check ownership of Stripe Connect host defaults.')
        settings = json.load(f)
    if (not isinstance(settings, dict) or set(settings) != {'service', 'mode'}
            or not all(isinstance(v, str) for v in settings.values())):
        raise ValueError('Invalid Stripe Connect host defaults.')
    return settings['service'], settings['mode']


def managed_shop(origin):
    # Operator-supplied, canonical HTTPS DNS name. Never discover a tenant from Host.
    if not isinstance(origin, str) or len(origin) > 261 or not re.fullmatch(
            r'https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', origin):
        raise ValueError('A canonical HTTPS origin is required for Stripe Connect.')
    return 'auto-' + hashlib.sha256(origin.encode()).hexdigest()


def managed_configuration(origin, secret):
    expected = os.getenv('POS_STRIPE_CONNECT_ORIGIN', os.getenv('POS_STOREFRONT_ORIGIN', '')).removesuffix('/')
    if not expected:
        return None
    service, mode = host_settings()
    service = service.removesuffix('/')
    if not service:
        return None
    managed_shop(service)
    shop = managed_shop(expected)
    if expected != origin or service == expected or mode not in ('test', 'live') or len(secret) < 32:
        raise ValueError('Check the Stripe Connect environment and registered shop address.')
    scope = f'stripe-install-v1|{service}|{mode}|{expected}'.encode()
    token = hmac.new(secret, scope, hashlib.sha256).hexdigest()
    return dict(service=service, shop=shop, origin=expected, mode=mode, token=token)


def configuration(path, origin):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding='utf-8') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 4096:
            raise ValueError('Unsafe Stripe onboarding configuration.')
        data = json.load(f)
    if (not isinstance(data, dict) or set(data) != {'service','shop','origin','token','mode'}
            or not all(isinstance(v,str) for v in data.values())
            or not re.fullmatch(r'https://[a-zA-Z0-9.-]+(?::[1-9][0-9]{0,4})?', data['service'])
            or not origin.startswith('https://') or data['origin'] != origin or data['service'] == origin
            or not re.fullmatch('[a-z0-9_-]{1,80}', data['shop'])
            or not re.fullmatch('[a-zA-Z0-9_-]{43,128}', data['token'])
            or data['mode'] not in ('test','live')):
        raise ValueError('Invalid shop registration.')
    return data


def send(config, action, receipt, session, secret):
    if not session or action not in ('authorize','create','resume','status','finish'):
        raise ValueError('Missing session or invalid action.')
    proof = hmac.new(secret, ('stripe-onboarding:'+session).encode(), hashlib.sha256).hexdigest()
    body = json.dumps({'action':action, 'receipt':receipt, 'proof':proof,
                       'mode':config['mode'], 'origin':config['origin']}).encode()
    request = Request(config['service']+'/v1/onboarding', data=body, headers={
        'Content-Type':'application/json', 'X-Shop':config['shop'], 'Authorization':'Bearer '+config['token']})
    try:
        with build_opener(NoRedirect()).open(request, timeout=35) as response:
            raw = response.read(8193)
    except (URLError, OSError):
        raise ValueError('Could not confirm the current connection.') from None
    if len(raw)>8192:
        raise ValueError('Oversized reply.')
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get('mode') != config['mode']:
        raise ValueError('Wrong Stripe environment.')
    if action in ('authorize','create','resume'):
        url = result.get('url')
        if (not isinstance(url,str) or not url.isascii() or not url.isprintable() or '\\' in url
                or not url.startswith(('https://connect.stripe.com/','https://accounts.stripe.com/'))):
            raise ValueError('Invalid Stripe destination.')
        return {'url':url}
    stage = result.get('stage')
    public = {'mode':config['mode'], 'stage':stage}
    if stage in ('unverified','connected'):
        account = result.get('account')
        if not isinstance(account,str) or not re.fullmatch('acct_[A-Za-z0-9]{8,128}',account):
            raise ValueError('Missing florist account.')
        public['account'] = account
        if stage == 'connected':
            for field in ('cards','submitted','payouts','created'):
                public[field] = result.get(field) is True
    elif stage not in ('available','authorizing','review'):
        raise ValueError('Unknown Stripe status.')
    return public
