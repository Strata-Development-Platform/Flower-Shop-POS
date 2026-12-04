"""Private test-reader assignments, bound to one Stripe account."""
import json
import os
import re
import stat
import tempfile


def validate(data):
    if not isinstance(data,dict) or set(data)!={'account_id','registers'}:
        raise ValueError('Provide a test account and reader assignments.')
    account=data['account_id'];registers=data['registers']
    if not isinstance(account,str) or not re.fullmatch(r'acct_[A-Za-z0-9]{8,128}',account):
        raise ValueError('Invalid Stripe test account.')
    if not isinstance(registers,dict) or len(registers)>500:
        raise ValueError('Invalid reader assignments.')
    for register,reader in registers.items():
        if (not isinstance(register,str) or not re.fullmatch(r'[1-9][0-9]{0,9}',register) or int(register)>=2**31
                or not isinstance(reader,str) or not re.fullmatch(r'tmr_[A-Za-z0-9]{8,128}',reader)):
            raise ValueError('Invalid register or test reader.')
    if len(set(registers.values()))!=len(registers):
        raise ValueError('Assign each reader to only one register.')
    return {'account_id':account,'registers':dict(registers)}


def read(path):
    try:fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return None
    with os.fdopen(fd,'r',encoding='utf-8') as handle:
        info=os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError('Unsafe Stripe reader configuration.')
        return validate(json.loads(handle.read(65537)))


def save(path,data):
    data=validate(data)
    fd,temp=tempfile.mkstemp(prefix='.stripe-readers-',dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as handle:
            os.fchmod(handle.fileno(),0o600)
            json.dump(data,handle)
            handle.flush();os.fsync(handle.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):os.unlink(temp)
