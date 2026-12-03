"""Private environment-specific terminal configuration; no card data."""
import json
import os
import stat
import tempfile
from contextlib import contextmanager
import fcntl
if __package__:
    from .cardpointe_terminal import Terminal
else:
    from cardpointe_terminal import Terminal

def path_for(base,environment="uat"):
    if environment not in ("uat","production"):
        raise ValueError("Invalid terminal environment.")
    return base.with_name(base.name+"-terminal-"+environment)

def validate(data):
    if not isinstance(data,dict) or set(data)!={"merchant_id","api_key","registers"}:
        raise ValueError("Provide terminal merchant, API key and register assignments.")
    terminal=Terminal(data["merchant_id"],data["api_key"])
    assignments=data["registers"]
    if not isinstance(assignments,dict) or len(assignments)>500:
        raise ValueError("Invalid register assignments.")
    if any(not isinstance(k,str) or not k.isdecimal() or not 0<int(k)<2**31 or k!=str(int(k)) for k in assignments):
        raise ValueError("Invalid register identifier.")
    for value in assignments.values():
        terminal.hsn(value)
    if len(set(assignments.values()))!=len(assignments):
        raise ValueError("A terminal can be assigned to only one register.")
    return {"merchant_id":data["merchant_id"],"api_key":data["api_key"],"registers":dict(assignments)}

def read(base,environment="uat"):
    try:
        fd=os.open(path_for(base,environment),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"r",encoding="utf-8") as handle:
        info=os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError("Unsafe terminal configuration permissions.")
        return validate(json.loads(handle.read(65537)))

@contextmanager
def lock(base,environment="uat"):
    fd=os.open(path_for(base,environment).with_suffix(".lock"),os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_mode&0o077:
            raise ValueError("Unsafe terminal configuration lock.")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)

def save(base,data,environment="uat"):
    data=validate(data)
    path=path_for(base,environment)
    fd,temp=tempfile.mkstemp(prefix=".terminal-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as handle:
            os.fchmod(handle.fileno(),0o600)
            json.dump(data,handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp,path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

def public(base,environment="uat"):
    data=read(base,environment)
    return {"configured":bool(data),"merchant_id":data["merchant_id"] if data else "",
            "registers":data["registers"] if data else {},"environment":environment,
            "payment_enabled":False}
