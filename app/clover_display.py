"""Florist branding for an idle Clover Mini. Only the name and thumbnail reach the activity."""
import base64
from contextlib import closing
from io import BytesIO
import json
import os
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


def for_device(pos, device):
    path = os.environ.get('POS_CLOVER_CONFIG')
    if not path or pos.DEMO_MODE:
        return None
    terminal = device['terminal_id']
    try:
        assignment = _assignment(path, pos.DB, terminal)
        if not assignment:
            return None
        assigned, location, register = assignment
        with closing(pos.get_db()) as db:
            if not db.execute('SELECT 1 FROM terminal_print_devices WHERE terminal_id=? AND device_hash=?',
                              (terminal, device['device_hash'])).fetchone() or clover_usb.unresolved(db, terminal):
                return None
            if not db.execute('SELECT 1 FROM registers r JOIN locations l ON r.location_id=l.id '
                              'WHERE l.active=1 AND r.active=1 AND l.id=? AND r.id=?',
                              (location, register)).fetchone():
                return None
            settings = pos.read_settings(db, location=location, register=register)
            if settings.get('clover_register_mode') == 'off':
                return None
            name = ' '.join((settings.get('shop_name') or '').split())[:120]
            if not name:
                return None
            logo = shop_branding.read_logo(db)
        return {'merchant': assigned.merchant, 'serial': assigned.device, 'register': str(register),
                'raid': assigned.raid, 'payload': json.dumps({'name': name, 'logo': _thumbnail(logo)})}
    except (OSError, AttributeError, TypeError, ValueError, KeyError, OverflowError):
        # Incomplete provisioning should leave the Mini on its native screen.
        return None
