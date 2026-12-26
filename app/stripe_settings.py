"""Private test-only Stripe keys; never include these files in POS backups."""
import json
import os
import re
import stat
import tempfile
import fcntl
from contextlib import contextmanager


def validate(data):
    if not isinstance(data,dict) or set(data)!={'publishable_key','secret_key'}:
        raise ValueError('Provide both Stripe test keys.')
    for field,pattern in [('publishable_key',r'pk_test_[A-Za-z0-9]{8,200}'),
                          ('secret_key',r'(?:sk|rk)_test_[A-Za-z0-9]{8,200}')]:
        if not isinstance(data[field],str) or not re.fullmatch(pattern,data[field]):
            raise ValueError('Use Stripe test-mode keys only.')
    return dict(data)


def validate_file(data):
    """Only a trusted local operator can select Connect or bind a florist."""
    if not isinstance(data,dict) or 'platform_account' not in data:
        return validate(data)
    fields={'publishable_key','secret_key','platform_account','connected_account',
            'connect_origin','setup_reference'}
    if set(data)!=fields:
        raise ValueError('Invalid Stripe Connect test configuration.')
    validate({key:data[key] for key in ('publishable_key','secret_key')})
    def account(value):
        return isinstance(value,str) and re.fullmatch(r'acct_[A-Za-z0-9]{8,128}',value)
    platform=data['platform_account']
    florist=data['connected_account']
    ref=data['setup_reference']
    origin=data['connect_origin']
    if (not data['secret_key'].startswith('rk_test_') or not account(platform)
            or (florist is not None and (not account(florist) or florist==platform))
            or (ref is not None and (not isinstance(ref,str) or not re.fullmatch('[a-f0-9]{32}',ref)))
            or not isinstance(origin,str)
            or not re.fullmatch(r'https://(?:localhost|127\.0\.0\.1)(?::[1-9][0-9]{0,4})?',origin)):
        raise ValueError('Invalid Stripe Connect sandbox binding.')
    return dict(data)


def read(path):
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,'r',encoding='utf-8') as handle:
        info=os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError('Unsafe Stripe key file permissions.')
        data=json.loads(handle.read(8193))
    return validate_file(data)


def save(path,data):
    data=validate_file(data)
    fd,temp=tempfile.mkstemp(prefix='.stripe-test-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as handle:
            os.fchmod(handle.fileno(),0o600)
            json.dump(data,handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)


@contextmanager
def lock(path):
    lockpath=path.with_name(path.name+'.lock')
    fd=os.open(lockpath,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError('Unsafe Stripe configuration lock.')
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def ensure_key_preserved(db,old,new):
    if old and 'platform_account' in old:
        raise ValueError('Local Connect settings are managed by the operator.')
    if old and old['secret_key']==new['secret_key']:
        return
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_payment_attempts'").fetchone():
        if db.execute("SELECT 1 FROM gateway_payment_attempts WHERE provider='stripe' LIMIT 1").fetchone():
            raise ValueError('Existing Stripe attempts require the original test secret for reconciliation.')
