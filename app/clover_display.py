"""Florist branding for idle Clover Flex and Mini terminals. Only the name and thumbnail reach the activity."""
import base64
from contextlib import closing
from io import BytesIO
import http.client
import json
import os
import sqlite3
from pathlib import Path

from PIL import Image, ImageOps

if __package__:
    from . import clover_cloud, clover_usb, shop_branding
else:
    import clover_cloud, clover_usb, shop_branding


def _thumbnail(row):
    if not row:
        return ''
    try:
        with Image.open(BytesIO(row['data']), formats=('PNG', 'JPEG', 'WEBP')) as source:
            if source.width * source.height > 16_000_000:
                return ''
            source.thumbnail((600, 600), Image.Resampling.LANCZOS)
            logo = ImageOps.exif_transpose(source).convert('RGBA')
        for width, height in ((600, 360), (400, 240), (240, 144)):
            logo.thumbnail((width, height), Image.Resampling.LANCZOS)
            out = BytesIO()
            logo.save(out, 'WEBP', quality=90)
            if out.tell() <= 24576:
                return base64.b64encode(out.getvalue()).decode('ascii')
    except (OSError, ValueError, KeyError, Image.DecompressionBombError):
        pass
    return ''


def _assignment(path, database, terminal):
    config = json.loads(Path(path).read_text())
    matches = []
    for key, serial in config['registers'].items():
        usb = config.get('usb', {}).get(serial, {})
        if usb.get('idle_display') is not True:
            continue
        location, register = map(int, key.split('/'))
        assigned = clover_cloud.configured_terminal(config, location, register, database)
        if assigned and assigned.usb_terminal == terminal:
            matches.append((assigned, location, register))
    return matches[0] if len(matches) == 1 else None


ACTION = 'com.stratadevplatform.flowershop.display.IDLE'


def _available(db, location, register, serial):
    if not db.execute('SELECT 1 FROM registers r JOIN locations l ON r.location_id=l.id '
                      'WHERE l.active=1 AND r.active=1 AND l.id=? AND r.id=?',
                      (location, register)).fetchone():
        return False
    if not clover_cloud.installed(db):
        return True
    return not db.execute("""SELECT 1 FROM clover_sales WHERE state IN ('pending','approved')
                           AND (device=? OR (location=? AND register=?)) LIMIT 1""",
                          (serial, location, register)).fetchone()


def _payload(pos, location, register, assigned, device=None):
    with closing(pos.get_db()) as db:
        if device is not None and (not db.execute(
                'SELECT 1 FROM terminal_print_devices WHERE terminal_id=? AND device_hash=?',
                (assigned.usb_terminal, device['device_hash'])).fetchone()
                or clover_usb.unresolved(db, assigned.usb_terminal)):
            return None
        if not _available(db, location, register, assigned.device):
            return None
        settings = pos.read_settings(db, location=location, register=register)
        name = ' '.join((settings.get('shop_name') or '').split())[:120]
        if settings.get('clover_register_mode') == 'off' or not name:
            return None
        logo = shop_branding.read_logo(db)
    return json.dumps({'name': name, 'logo': _thumbnail(logo)})


def for_device(pos, device):
    path = os.environ.get('POS_CLOVER_CONFIG')
    if not path or pos.DEMO_MODE:
        return None
    try:
        assignment = _assignment(path, pos.DB, device['terminal_id'])
        if not assignment:
            return None
        assigned, location, register = assignment
        payload = _payload(pos, location, register, assigned, device)
        if payload:
            return {'merchant': assigned.merchant, 'serial': assigned.device, 'register': str(register),
                    'raid': assigned.raid, 'payload': payload}
    except (OSError, AttributeError, TypeError, ValueError, KeyError, OverflowError, sqlite3.Error):
        # Incomplete provisioning should leave the device on its native screen.
        return None


def for_register(pos, location, register):
    """Only the server chooses the device and activity. Never reset a busy terminal."""
    if pos.DEMO_MODE or not location or not register:
        return 'off'
    try:
        assigned = clover_cloud.terminal(location, register, pos.DB)
        if not assigned or assigned.usb_terminal or not assigned.idle_display:
            return 'off'
        payload = _payload(pos, location, register, assigned)
        if not payload:
            return 'off'
        headers = clover_cloud.device_headers(assigned, location, register)
        headers['X-Clover-Timeout'] = '4'
        with closing(clover_cloud.connection(assigned, 5)) as conn:
            conn.request('GET', '/connect/v1/device/status', headers=headers)
            reply = conn.getresponse()
            if reply.status != 200:
                return 'unavailable'
            status = json.loads(reply.read(8192))
        state = status.get('status') if isinstance(status, dict) else None
        if state != 'IDLE':
            return 'busy' if state in ('BUSY', 'WAITING_FOR_CUSTOMER') else 'unavailable'
        # Recheck after the network round trip. Never hold a database lock during device I/O.
        if clover_cloud.terminal(location, register, pos.DB) != assigned:
            return 'off'
        with closing(pos.get_db()) as db:
            if not _available(db, location, register, assigned.device):
                return 'off'
        body = json.dumps({'action': ACTION, 'block': False, 'payload': payload})
        with closing(clover_cloud.connection(assigned, 5)) as conn:
            conn.request('POST', '/connect/v1/device/custom/activity', body,
                         {**headers, 'Content-Type': 'application/json'})
            return 'started' if conn.getresponse().status == 200 else 'unavailable'
    except (OSError, http.client.HTTPException, AttributeError, TypeError, ValueError, KeyError,
            OverflowError, sqlite3.Error):
        return 'unavailable'
