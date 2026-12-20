"""Shop-wide sound preferences for incoming website and wire service orders."""
import re

# Retain the original storage keys so upgrades and backups keep existing choices.
ALERT_SOUND_SETTING = "fsn_alert_sound"
ALERT_ENABLED_SETTING = "fsn_alert_enabled"
ALERT_SOUNDS = {"counter-bell": "Counter bell · bright ring", "double-bell": "Counter bell · double ring",
                "door-chime": "Doorbell · ding-dong", "garden-chimes": "Garden chimes",
                "youve-got-order": "Voice · You've got a new order", "order-received": "Voice · New order received",
                "attention-order": "Voice · Attention, a new order is waiting",
                "chime": "Classic chime", "bell": "Classic bell tones", "urgent": "Urgent",
                "shop-bell": "Busy shop bell (long)", "shop-alarm": "Busy shop alarm (long)", "silent": "Silent"}
DEFAULT_ALERT_SOUND = "order-received"
ALERT_VOLUME_SETTING = "fsn_alert_volume"
ALERT_VOLUMES = {"standard": "Standard", "loud": "Loud", "maximum": "Maximum (busy shop)"}
DEFAULT_ALERT_VOLUME = "loud"
ALERT_VOLUME_PERCENT = {"standard": 14, "loud": 55, "maximum": 100}

WEB_SETTING = "order_alert_web"
WIRE_SETTING = "order_alert_wire"
TOGGLES = (ALERT_ENABLED_SETTING, WEB_SETTING, WIRE_SETTING)
SETTINGS = {
    ALERT_ENABLED_SETTING: ("1", "Enable order sounds for all users", "bool"),
    WEB_SETTING: ("1", "Website orders", "bool"),
    WIRE_SETTING: ("1", "Wire service orders", "bool"),
    ALERT_SOUND_SETTING: (DEFAULT_ALERT_SOUND, "Notification sound", "text"),
    ALERT_VOLUME_SETTING: (DEFAULT_ALERT_VOLUME, "Notification volume", "text"),
}


def client_options(pos, db):
    options = {"order_sounds": ALERT_SOUNDS}
    if getattr(pos, "LIVE_DEMO", False):
        options["demo_generation"] = pos.demo.generation(db)
    return options


def validate_alert_volume(value):
    if isinstance(value, str) and value in ALERT_VOLUMES:
        return value
    if type(value) is int and 0 <= value <= 100:
        return str(value)
    if isinstance(value, str) and re.fullmatch(r"(?:0|[1-9][0-9]?|100)", value):
        return value
    raise ValueError("Choose a notification volume from 0 to 100%.")


def validate_changes(body):
    if ALERT_SOUND_SETTING in body:
        sound = body[ALERT_SOUND_SETTING]
        if not isinstance(sound, str) or sound not in ALERT_SOUNDS:
            raise ValueError("Choose an available order notification sound.")
    if ALERT_VOLUME_SETTING in body:
        body[ALERT_VOLUME_SETTING] = validate_alert_volume(body[ALERT_VOLUME_SETTING])


def normalized(values):
    sound = values.get(ALERT_SOUND_SETTING)
    try:
        volume = validate_alert_volume(values.get(ALERT_VOLUME_SETTING, DEFAULT_ALERT_VOLUME))
    except ValueError:
        volume = DEFAULT_ALERT_VOLUME
    return {
        "alert_enabled": values.get(ALERT_ENABLED_SETTING) != "0",
        "alert_sound": sound if sound in ALERT_SOUNDS else DEFAULT_ALERT_SOUND,
        "alert_volume": volume,
        "alert_volume_percent": ALERT_VOLUME_PERCENT[volume] if volume in ALERT_VOLUME_PERCENT else int(volume),
    }


def preferences(db, *, include_sources=True):
    # Read one consistent snapshot for both queues, even with FSN disabled.
    keys = tuple(SETTINGS)
    placeholders = ",".join("?" for _ in keys)
    values = dict(db.execute(f"SELECT key,value FROM settings WHERE key IN ({placeholders})", keys))
    result = normalized(values)
    if include_sources:
        result.update(alert_web_enabled=values.get(WEB_SETTING) != "0",
                      alert_wire_enabled=values.get(WIRE_SETTING) != "0")
    return result


def add_controls(rows):
    prefs = normalized({key: rows[key]["value"] for key in SETTINGS})
    rows[ALERT_SOUND_SETTING].update(options=list(ALERT_SOUNDS.items()), value=prefs["alert_sound"])
    rows[ALERT_VOLUME_SETTING].update(percent=prefs["alert_volume_percent"])
