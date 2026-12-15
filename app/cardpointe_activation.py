"""Deployment-local, merchant-bound production approval. Defaults to offline."""
import json
import os
import stat
import tempfile
from datetime import datetime, timezone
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


def storefront_path_for(base):
    """Website approval is independent of the full staff integration gate."""
    return base.with_name(base.name+"-storefront-activation")


def storefront_read(base):
    try:
        fd=os.open(storefront_path_for(base),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"r",encoding="utf-8") as handle:
        info=os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode&0o077:
            raise ValueError("Unsafe website activation file permissions.")
        data=json.loads(handle.read(4097))
    fields={"version","merchant_id","site","enabled","merchant_approved","approved_by","approved_at"}
    if (not isinstance(data,dict) or set(data)!=fields or type(data["version"]) is not int
            or data["version"]!=1 or type(data["enabled"]) is not bool
            or data["merchant_approved"] is not True
            or any(not isinstance(data[key],str) or not data[key] or len(data[key])>128
                   or not data[key].isprintable() for key in ("merchant_id","site","approved_by","approved_at"))):
        raise ValueError("Invalid website activation record.")
    return data


def storefront_restriction(credentials,env,*,demo=False):
    """Honor explicit operator restrictions without requiring shell setup."""
    if demo:
        return "Website payment activation is unavailable in demo mode."
    if not credentials or credentials["site"].lower().endswith("-uat"):
        return "Save production gateway credentials before activating website payments."
    if "POS_CARDPOINTE_PRODUCTION_ALLOWED" in env and env["POS_CARDPOINTE_PRODUCTION_ALLOWED"]!="1":
        return "Website payments are disabled by this deployment's production payment setting."
    if ("POS_CARDPOINTE_QUALIFIED_MERCHANT" in env
            and env["POS_CARDPOINTE_QUALIFIED_MERCHANT"]!=credentials["merchant_id"]):
        return "This deployment permits a different production merchant."
    if ("POS_CARDPOINTE_QUALIFIED_SITE" in env
            and env["POS_CARDPOINTE_QUALIFIED_SITE"].casefold()!=credentials["site"].casefold()):
        return "This deployment permits a different production gateway site."
    return ""


def storefront_approval_matches(base,credentials):
    """Historical approval survives disabling new payments for reconciliation."""
    choice=storefront_read(base)
    return bool(credentials and choice and choice["merchant_approved"]
                and choice["merchant_id"]==credentials["merchant_id"]
                and choice["site"].casefold()==credentials["site"].casefold())


def storefront_status(base,env,*,demo=False):
    credentials=cardpointe_settings.read(base,"production")
    choice=storefront_read(base)
    approved=bool(credentials and choice and choice["merchant_approved"]
        and choice["merchant_id"]==credentials["merchant_id"]
        and choice["site"].casefold()==credentials["site"].casefold())
    restriction=storefront_restriction(credentials,env,demo=demo)
    enabled=bool(not restriction and approved and choice["enabled"])
    reason=restriction or ("" if enabled else "Website payments are not activated."
                           if not approved else "New website payments are disabled.")
    return {"enabled":enabled,"merchant_approved":approved,
            "activation_available":not bool(restriction),"reason":reason,
            "merchant_id":credentials["merchant_id"] if credentials else "",
            "site":credentials["site"] if credentials else ""}


def storefront_save(base,env,*,enabled,merchant_approved,merchant_id,site,approved_by,demo=False):
    """Persist an owner's website-only choice after the caller checks connectivity.

    The caller holds the credential lock. Turning off new payments retains the
    original approval identity so existing payments can still be reconciled.
    """
    if type(enabled) is not bool or type(merchant_approved) is not bool:
        raise ValueError("Choose explicit website activation and merchant approval options.")
    if enabled:
        credentials=cardpointe_settings.read(base,"production")
        restriction=storefront_restriction(credentials,env,demo=demo)
        if restriction:
            raise ValueError(restriction)
        if (not merchant_approved or merchant_id!=credentials["merchant_id"]
                or not isinstance(site,str) or site.casefold()!=credentials["site"].casefold()):
            raise ValueError("Confirm live online API approval for the currently saved merchant and site.")
        if not isinstance(approved_by,str) or not approved_by or len(approved_by)>128 or not approved_by.isprintable():
            raise ValueError("An identified administrator must approve website payments.")
        record={"version":1,"merchant_id":credentials["merchant_id"],"site":credentials["site"],
                "enabled":True,"merchant_approved":True,"approved_by":approved_by,
                "approved_at":datetime.now(timezone.utc).isoformat(timespec="seconds")}
    else:
        record=storefront_read(base)
        if record is None:
            return storefront_status(base,env,demo=demo)
        record={**record,"enabled":False}
    fd,temp=tempfile.mkstemp(prefix=".gateway-storefront-activation-",dir=storefront_path_for(base).parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as handle:
            os.fchmod(handle.fileno(),0o600)
            json.dump(record,handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp,storefront_path_for(base))
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return storefront_status(base,env,demo=demo)


def pos_path_for(base, environment):
    if environment not in ('uat', 'production'):
        raise ValueError('Choose sandbox or production.')
    return base.with_name(base.name + '-pos-checkout-' + environment)


def pos_read(base, environment):
    try:
        fd = os.open(pos_path_for(base, environment), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, 'r', encoding='utf-8') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise ValueError('Unsafe POS checkout option file permissions.')
        data = json.loads(handle.read(4097))
    fields = {'version', 'environment', 'merchant_id', 'site', 'enabled',
              'merchant_approved', 'approved_by', 'approved_at'}
    if (not isinstance(data, dict) or set(data) != fields
            or type(data['version']) is not int or data['version'] != 1
            or data['environment'] != environment or type(data['enabled']) is not bool
            or type(data['merchant_approved']) is not bool
            or data['merchant_approved'] != (environment == 'production')
            or any(not isinstance(data[key], str) or not data[key] or len(data[key]) > 128
                   or not data[key].isprintable()
                   for key in ('merchant_id', 'site', 'approved_by', 'approved_at'))):
        raise ValueError('Invalid POS checkout option record.')
    return data


def pos_restriction(credentials, env, environment, *, demo=False):
    if environment not in ('uat', 'production'):
        return 'Choose sandbox or production.'
    if demo:
        return 'CardPointe POS checkout is unavailable in demo mode.'
    if not credentials or credentials['site'].lower().endswith('-uat') != (environment == 'uat'):
        return 'Save gateway credentials for this environment before enabling POS checkout.'
    if environment == 'production':
        if 'POS_CARDPOINTE_PRODUCTION_ALLOWED' in env and env['POS_CARDPOINTE_PRODUCTION_ALLOWED'] != '1':
            return "POS checkout is disabled by this deployment's production payment setting."
        if ('POS_CARDPOINTE_QUALIFIED_MERCHANT' in env
                and env['POS_CARDPOINTE_QUALIFIED_MERCHANT'] != credentials['merchant_id']):
            return 'This deployment permits a different production merchant.'
        if ('POS_CARDPOINTE_QUALIFIED_SITE' in env
                and env['POS_CARDPOINTE_QUALIFIED_SITE'].casefold() != credentials['site'].casefold()):
            return 'This deployment permits a different production gateway site.'
    return ''


def pos_approval_matches(base, credentials, environment):
    choice = pos_read(base, environment)
    return bool(credentials and choice
                and choice['merchant_id'] == credentials['merchant_id']
                and choice['site'].casefold() == credentials['site'].casefold())


def pos_status(base, env, environment, *, demo=False):
    credentials = cardpointe_settings.read(base, environment)
    choice = pos_read(base, environment)
    matches = bool(credentials and choice and choice['merchant_id'] == credentials['merchant_id']
                   and choice['site'].casefold() == credentials['site'].casefold())
    stored = bool(matches and choice['enabled'])
    restriction = pos_restriction(credentials, env, environment, demo=demo)
    enabled = bool(stored and not restriction)
    return {'environment': environment, 'enabled': enabled, 'stored_enabled': stored,
            'merchant_approved': bool(matches and choice['merchant_approved']),
            'activation_available': not bool(restriction),
            'reason': restriction or ('' if enabled else 'CardPointe is not offered during POS checkout.'),
            'merchant_id': credentials['merchant_id'] if credentials else '',
            'site': credentials['site'] if credentials else '', 'allow_external': True}


def pos_save(base, env, *, environment, enabled, merchant_approved, merchant_id, site, approved_by, demo=False):
    """Save the per-environment option; the caller locks and tests production credentials."""
    if type(enabled) is not bool or type(merchant_approved) is not bool:
        raise ValueError('Choose explicit POS checkout and merchant approval options.')
    if enabled:
        credentials = cardpointe_settings.read(base, environment)
        restriction = pos_restriction(credentials, env, environment, demo=demo)
        if restriction:
            raise ValueError(restriction)
        if (merchant_id != credentials['merchant_id'] or not isinstance(site, str)
                or site.casefold() != credentials['site'].casefold()
                or environment == 'production' and not merchant_approved):
            raise ValueError('Confirm approval for staff-entered Gateway API payments for the saved merchant and site.')
        if not isinstance(approved_by, str) or not approved_by or len(approved_by) > 128 or not approved_by.isprintable():
            raise ValueError('An identified administrator must enable POS checkout.')
        record = {'version': 1, 'environment': environment,
                  'merchant_id': credentials['merchant_id'], 'site': credentials['site'],
                  'enabled': True, 'merchant_approved': environment == 'production',
                  'approved_by': approved_by, 'approved_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
    else:
        record = pos_read(base, environment)
        if record is None:
            return pos_status(base, env, environment, demo=demo)
        record = {**record, 'enabled': False}
    path = pos_path_for(base, environment)
    fd, temp = tempfile.mkstemp(prefix='.gateway-pos-checkout-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(record, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return pos_status(base, env, environment, demo=demo)
