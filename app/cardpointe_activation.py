"""Deployment-local, merchant-bound production approval. Defaults to offline."""
import json
import os
import stat
import tempfile
if __package__:
    from . import cardpointe_settings
else:
    import cardpointe_settings

def path_for(base):
    return base.with_name(base.name+"-activation")

def qualification(credentials,env):
    return bool(credentials and not credentials["site"].lower().endswith("-uat")
        and env.get("POS_CARDPOINTE_QUALIFIED_MERCHANT")==credentials["merchant_id"]
        and env.get("POS_CARDPOINTE_QUALIFIED_SITE","").casefold()==credentials["site"].casefold()
        and env.get("POS_CARDPOINTE_PRODUCTION_ALLOWED")=="1")

def read(base):
    try:
        fd=os.open(path_for(base),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"r",encoding="utf-8") as handle:
        info=os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError("Unsafe activation file permissions.")
        data=json.loads(handle.read(4097))
    if (not isinstance(data,dict) or set(data)!={"merchant_id","site","enabled","allow_external"}
            or not isinstance(data["merchant_id"],str) or not isinstance(data["site"],str)
            or type(data["enabled"]) is not bool or type(data["allow_external"]) is not bool):
        raise ValueError("Invalid activation record.")
    return data

def status(base,env,*,demo=False,ready=False):
    credentials=cardpointe_settings.read(base,"production")
    approved=not demo and ready and qualification(credentials,env)
    choice=read(base)
    enabled=bool(approved and choice and choice["enabled"]
        and choice["merchant_id"]==credentials["merchant_id"]
        and choice["site"].casefold()==credentials["site"].casefold())
    return {"qualified":bool(approved),"enabled":enabled,
        "allow_external":not enabled or choice["allow_external"],
        "merchant_id":credentials["merchant_id"] if credentials else "",
        "site":credentials["site"] if credentials else ""}

def save(base,env,*,enabled,allow_external,demo=False,ready=False):
    if type(enabled) is not bool or type(allow_external) is not bool:
        raise ValueError("Choose explicit activation and external recording options.")
    if not enabled:
        path_for(base).unlink(missing_ok=True)
        return status(base,env,demo=demo,ready=ready)
    credentials=cardpointe_settings.read(base,"production")
    if demo or not ready or not qualification(credentials,env):
        raise ValueError("Production integration has not been qualified for this merchant and deployment.")
    record={"merchant_id":credentials["merchant_id"],"site":credentials["site"],
            "enabled":True,"allow_external":allow_external}
    fd,temp=tempfile.mkstemp(prefix=".gateway-activation-",dir=path_for(base).parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as handle:
            os.fchmod(handle.fileno(),0o600)
            json.dump(record,handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp,path_for(base))
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return status(base,env,demo=demo,ready=ready)
