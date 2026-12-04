"""Encrypted, staff-scoped checkout drafts with explicit card fields rejected."""
import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from cryptography.fernet import Fernet, InvalidToken

SCHEMA="""CREATE TABLE IF NOT EXISTS gateway_recovery_drafts (
    checkout_key TEXT PRIMARY KEY, actor TEXT NOT NULL, location_id INTEGER NOT NULL,
    register_id INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('order','register','collection')),
    digest TEXT NOT NULL, ciphertext BLOB NOT NULL, created_at TEXT NOT NULL
)"""
FORBIDDEN={'token','card_token','cardpointe_token','card_number','cardnumber','pan','cvv','cvc',
           'expiry','password','authorization','admin_password','track','trackdata','track_data'}

def cipher(secret):
    if not isinstance(secret,bytes) or len(secret)<16:
        raise ValueError('Recovery encryption key unavailable.')
    key=hmac.new(secret,b'flowershop-pos/cardpointe/recovery/v1',hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))

def body_digest(secret,encoded):
    if not isinstance(secret,bytes) or len(secret)<16:
        raise ValueError('Recovery encryption key unavailable.')
    return hmac.new(secret,b'flowershop-pos/cardpointe/digest/v1\0'+encoded,hashlib.sha256).hexdigest()

def validate_payload(value):
    if isinstance(value,dict):
        for key,child in value.items():
            if not isinstance(key,str) or key.lower() in FORBIDDEN or (key.lower()=='raw' and child not in (None,'')):
                raise ValueError('Payment credentials are not allowed in recovery drafts.')
            validate_payload(child)
    elif isinstance(value,list):
        for child in value: validate_payload(child)
    elif value is not None and not isinstance(value,(str,int,float,bool)):
        raise ValueError('Invalid recovery draft.')

def identity(key,actor,location,register,kind):
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',key):
        raise ValueError('Invalid checkout reference.')
    if not isinstance(actor,str) or not actor or len(actor)>128 or type(location) is not int or location<1 or type(register) is not int or register<1:
        raise ValueError('Invalid recovery identity.')
    if kind not in ('order','register','collection'):
        raise ValueError('Invalid recovery type.')

def put(db,secret,*,key,actor,location,register,kind,body,created_at):
    if not db.in_transaction:
        raise ValueError('Recovery drafts require the payment reservation transaction.')
    identity(key,actor,location,register,kind)
    if not isinstance(body,dict) or body.get('request_key')!=key:
        raise ValueError('Recovery checkout reference mismatch.')
    validate_payload(body)
    encoded=json.dumps(body,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    if len(encoded)>128*1024:
        raise ValueError('Recovery draft is too large.')
    digest=body_digest(secret,encoded)
    previous=db.execute('SELECT actor,location_id,register_id,kind,digest FROM gateway_recovery_drafts WHERE checkout_key=?',(key,)).fetchone()
    if previous:
        if tuple(previous)!=(actor,location,register,kind,digest):
            raise ValueError('Recovery draft does not match the original checkout.')
        return
    envelope=json.dumps({'key':key,'actor':actor,'location':location,'register':register,'kind':kind,'body':body},
                        sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    db.execute('INSERT INTO gateway_recovery_drafts VALUES(?,?,?,?,?,?,?,?)',
               (key,actor,location,register,kind,digest,cipher(secret).encrypt(envelope),created_at))

def get(db,secret,*,key,actor,location,register):
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',key):
        raise LookupError('Recovery draft not found.')
    row=db.execute('SELECT actor,location_id,register_id,kind,digest,ciphertext FROM gateway_recovery_drafts WHERE checkout_key=?',(key,)).fetchone()
    if not row or tuple(row[:3])!=(actor,location,register):
        raise LookupError('Recovery draft not found.')
    identity(key,actor,location,register,row[3])
    try:
        envelope=json.loads(cipher(secret).decrypt(row[5]))
        if (envelope['key'],envelope['actor'],envelope['location'],envelope['register'],envelope['kind'])!=(key,actor,location,register,row[3]):
            raise ValueError('Recovery draft identity changed.')
        body=envelope['body'];validate_payload(body)
        encoded=json.dumps(body,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
        if not hmac.compare_digest(body_digest(secret,encoded),row[4]):
            raise ValueError('Recovery draft integrity failed.')
        return {'kind':row[3],'body':body}
    except (InvalidToken,KeyError,TypeError,json.JSONDecodeError):
        raise ValueError('Recovery draft cannot be verified.') from None

def retention_plan(db,secret,days,*,now=None):
    """List only old, unambiguous terminal attempts; never expose draft contents."""
    if type(days) is not int or not 90<=days<=3650:
        raise ValueError('Choose a retention period from 90 to 3650 days.')
    if not isinstance(secret,bytes) or len(secret)<16:
        raise ValueError('Recovery encryption key unavailable.')
    clock=now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        raise ValueError('A timezone-aware clock is required.')
    cutoff=(clock.astimezone(timezone.utc).date()-timedelta(days=days)).isoformat()
    rows=db.execute("""SELECT d.checkout_key,d.digest,d.created_at,g.id,g.status,g.updated_at,g.ledger_key
        FROM gateway_recovery_drafts d JOIN gateway_payment_attempts g
          ON g.checkout_key=d.checkout_key AND g.actor=d.actor
        WHERE g.provider='cardpointe' AND g.environment='production'
          AND (g.status='declined' OR (g.status='posted' AND g.ledger_key IS NOT NULL))
          AND (SELECT COUNT(*) FROM gateway_payment_attempts all_attempts
               WHERE all_attempts.checkout_key=d.checkout_key)=1
          AND julianday(d.created_at)<julianday(?) AND julianday(g.updated_at)<julianday(?)
        ORDER BY d.checkout_key""",(cutoff,cutoff)).fetchall()
    encoded=json.dumps({'days':days,'cutoff':cutoff,'rows':[list(row) for row in rows]},
                       sort_keys=True,separators=(',',':')).encode()
    digest=hmac.new(secret,b'flowershop-pos/cardpointe/retention/v1\0'+encoded,hashlib.sha256).hexdigest()
    return {'days':days,'cutoff':cutoff,'count':len(rows),'review_hash':digest,'keys':[row[0] for row in rows]}

def retention_apply(db,secret,days,review_hash,*,now=None):
    """Delete only the reviewed eligible encrypted drafts inside an existing write transaction."""
    if not db.in_transaction:
        raise ValueError('Retention cleanup requires a write transaction.')
    if not isinstance(review_hash,str) or not re.fullmatch(r'[a-f0-9]{64}',review_hash):
        raise ValueError('Review cleanup before continuing.')
    plan=retention_plan(db,secret,days,now=now)
    if not hmac.compare_digest(plan['review_hash'],review_hash):
        raise ValueError('The cleanup review changed. Review it again.')
    for key in plan['keys']:
        db.execute('DELETE FROM gateway_recovery_drafts WHERE checkout_key=?',(key,))
    return {key:plan[key] for key in ('days','cutoff','count')}
