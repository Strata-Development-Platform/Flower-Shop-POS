"""POS client for managed Stripe setup and isolated hosted sandbox checkout."""
import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


# Public Strata routing only. Supervisor overrides and explicit opt-outs win.
DEFAULT_SERVICE = 'https://connect.stratadevplatform.com'
DEFAULT_MODE = 'test'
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


def enrollment(path, origin):
    """Read the public routing pinned on the owner's first successful discovery."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding='utf-8') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 1024:
            raise ValueError('Unsafe Stripe installation file.')
        saved = json.load(f)
    if saved != {'origin':origin, 'service':DEFAULT_SERVICE, 'mode':DEFAULT_MODE}:
        raise ValueError('Check the original Stripe installation address and environment.')
    return saved


def save_enrollment(path, origin):
    fd, temp = tempfile.mkstemp(prefix='.stripe-install-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump({'origin':origin, 'service':DEFAULT_SERVICE, 'mode':DEFAULT_MODE}, f)
            f.flush()
            os.fsync(f.fileno())
        os.link(temp, path)
    finally:
        os.unlink(temp)


def discover(origin):
    """Only the origin is sent until Strata acknowledges an approved deployment."""
    managed_shop(origin)
    managed_shop(DEFAULT_SERVICE)
    if origin == DEFAULT_SERVICE:
        raise ValueError('Use the shop website.')
    payload = {'origin':origin,'mode':DEFAULT_MODE}
    request = Request(DEFAULT_SERVICE + '/v1/discover', data=json.dumps(payload).encode(),
                      headers={'Content-Type':'application/json'})
    with build_opener(NoRedirect()).open(request, timeout=6) as response:
        raw = response.read(1025)
    if len(raw)>1024 or json.loads(raw) != dict(payload, service=DEFAULT_SERVICE, shop=managed_shop(origin)):
        raise ValueError('Could not confirm shop enrollment.')


def configured_origin():
    return os.getenv('POS_STRIPE_CONNECT_ORIGIN', os.getenv('POS_STOREFRONT_ORIGIN', '')).removesuffix('/')


def discovery_available(origin):
    if ('POS_STRIPE_CONNECT_SERVICE' in os.environ or os.path.lexists(HOST_DEFAULTS)
            or origin == DEFAULT_SERVICE or configured_origin() not in ('',origin)):
        return False
    try:
        managed_shop(origin)
        return True
    except ValueError:
        return False


def managed_configuration(origin, secret, installation=None):
    expected = configured_origin()
    saved = enrollment(installation, origin) if installation else None
    if saved:
        if 'POS_STRIPE_CONNECT_SERVICE' in os.environ or os.path.lexists(HOST_DEFAULTS):
            service, mode = host_settings()
            if not service:
                return None
            if (service.removesuffix('/'), mode) != (saved['service'], saved['mode']):
                raise ValueError('Stripe installation settings changed.')
        expected = expected or saved['origin']
        service, mode = saved['service'], saved['mode']
    else:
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


CHANNELS = ('pos','website','invoice','proposal','house')
ACTIONS = ('authorize','create','resume','status','finish','disconnect','channels','checkout','continue_checkout')


def send(config, action, receipt, session, secret, options=None):
    if not session or action not in ACTIONS:
        raise ValueError('Missing session or invalid action.')
    if action in ('channels','checkout','continue_checkout') and config['mode'] != 'test':
        raise ValueError('Sandbox actions only.')
    proof = hmac.new(secret, ('stripe-onboarding:'+session).encode(), hashlib.sha256).hexdigest()
    body = json.dumps({'action':action, 'receipt':receipt, 'proof':proof,
                       'mode':config['mode'], 'origin':config['origin'],
                       **({'options':options} if options else {})}).encode()
    request = Request(config['service']+'/v1/onboarding', data=body, headers={
        'Content-Type':'application/json', 'X-Shop':config['shop'], 'Authorization':'Bearer '+config['token']})
    try:
        with build_opener(NoRedirect()).open(request, timeout=35) as response:
            raw = response.read(8193)
    except HTTPError as exc:
        detail = ''
        try:
            body = json.loads(exc.read(8193))
            if isinstance(body, dict) and isinstance(body.get('error'), str):
                detail = body['error']
        except Exception:
            pass
        raise ValueError((detail or 'Could not confirm the current connection.')[:300]) from None
    except (URLError, OSError):
        raise ValueError('Could not confirm the current connection.') from None
    if len(raw)>8192:
        raise ValueError('Oversized reply.')
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get('mode') != config['mode']:
        raise ValueError('Wrong Stripe environment.')
    if action in ('checkout','continue_checkout'):
        url = result.get('url')
        if (not isinstance(url,str) or not url.isascii() or not url.isprintable() or chr(92) in url
                or not re.fullmatch(r'https://checkout\.stripe\.com/c/pay/cs_test_[A-Za-z0-9]+(?:[?#].*)?',url)):
            raise ValueError('Invalid test checkout destination.')
        return {'url':url}
    if action in ('authorize','create','resume'):
        url = result.get('url')
        if (not isinstance(url,str) or not url.isascii() or not url.isprintable() or '\\' in url
                or not url.startswith(('https://connect.stripe.com/','https://accounts.stripe.com/'))):
            raise ValueError('Invalid Stripe destination.')
        return {'url':url}
    stage = result.get('stage')
    public = {'mode':config['mode'], 'stage':stage}
    if stage in ('unverified','connected','disconnected'):
        account = result.get('account')
        if not isinstance(account,str) or not re.fullmatch('acct_[A-Za-z0-9]{8,128}',account):
            raise ValueError('Missing florist account.')
        public['account'] = account
        if stage == 'connected':
            for field in ('cards','submitted','payouts','created'):
                public[field] = result.get(field) is True
    elif stage not in ('available','authorizing','review'):
        raise ValueError('Unknown Stripe status.')
    if stage=='connected' and config['mode']=='test' and 'sandbox' in result:
        data = result['sandbox']
        if (not isinstance(data,dict) or not isinstance(data.get('channels'),list)
                or any(item not in CHANNELS for item in data['channels'])):
            raise ValueError('Invalid channel settings.')
        public['sandbox'] = {'channels':data['channels'], 'last':None}
        last = data.get('last')
        if last is not None:
            if (not isinstance(last,dict) or last.get('channel') not in CHANNELS
                    or last.get('status') not in ('open','paid','review','expired')
                    or type(last.get('cents')) is not int or not 50<=last['cents']<=250000
                    or not isinstance(last.get('reference'),str)
                    or not re.fullmatch('[0-9a-f]{32}',last['reference'])):
                raise ValueError('Invalid payment evidence.')
            public['sandbox']['last'] = {k:last[k] for k in ('channel','status','reference','cents')}
    return public
