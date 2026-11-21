"""Public login appearance, selected using the shop's local calendar date."""
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

THEMES = {
    'workshop': ('Warm Florist Workshop', '/static/warm-florist-workshop.webp'),
    'spring': ('Spring', '/static/login-themes/spring.webp'),
    'summer': ('Summer', '/static/login-themes/summer.webp'),
    'autumn': ('Autumn', '/static/login-themes/autumn.webp'),
    'winter': ('Winter', '/static/login-themes/winter.webp'),
    'valentines': ("Valentine's Day", '/static/login-themes/valentines.webp'),
    'mothers-day': ("Mother's Day", '/static/login-themes/mothers-day.webp'),
    'thanksgiving': ('Thanksgiving', '/static/login-themes/thanksgiving.webp'),
    'christmas': ('Christmas', '/static/login-themes/christmas.webp'),
}
SETTINGS = {
    'login_theme': ('auto', 'Login screen theme', 'text'),
    'login_theme_hemisphere': ('north', 'Seasonal calendar', 'text'),
    'login_theme_holidays': ('us', 'Holiday calendar', 'text'),
}
OPTIONS = {
    'login_theme': [('auto', 'Automatic: seasons and holidays')] + [(key, value[0]) for key, value in THEMES.items()],
    'login_theme_hemisphere': [('north', 'Northern hemisphere'), ('south', 'Southern hemisphere')],
    'login_theme_holidays': [('us', 'US holiday dates'), ('off', 'Seasons only')],
}


def validated_settings(settings):
    result = {}
    for key, (default, label, _) in SETTINGS.items():
        value = settings.get(key, default)
        if not isinstance(value, str) or value not in dict(OPTIONS[key]):
            raise ValueError(f'Choose an available {label.lower()}.')
        result[key] = value
    return result


def weekday_in_month(year, month, weekday, occurrence):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (occurrence - 1))


def automatic_theme(day, *, hemisphere='north', holidays='us'):
    if holidays == 'us':
        if day.month == 2 and day.day <= 14:
            return 'valentines'
        mothers_day = weekday_in_month(day.year, 5, 6, 2)
        if mothers_day - timedelta(days=14) <= day <= mothers_day:
            return 'mothers-day'
        thanksgiving = weekday_in_month(day.year, 11, 3, 4)
        if date(day.year, 11, 1) <= day <= thanksgiving:
            return 'thanksgiving'
        if thanksgiving < day <= date(day.year, 12, 31):
            return 'christmas'
    season = ((day.month % 12) // 3)
    if hemisphere == 'south':
        season = (season + 2) % 4
    return ('winter', 'spring', 'summer', 'autumn')[season]


def appearance(settings, *, zone='UTC', now=None, preview=None):
    # Read-only fallback also handles older/manual settings imports gracefully.
    try:
        settings = validated_settings(settings)
    except ValueError:
        settings = validated_settings({})
    try:
        local_zone = ZoneInfo(zone)
    except (ZoneInfoNotFoundError, ValueError):
        local_zone = ZoneInfo('UTC')
    moment = now or datetime.now(timezone.utc)
    day = moment.astimezone(local_zone).date()
    chosen = preview if isinstance(preview, str) and preview in THEMES else settings['login_theme']
    if chosen == 'auto':
        chosen = automatic_theme(day, hemisphere=settings['login_theme_hemisphere'], holidays=settings['login_theme_holidays'])
    label, background = THEMES[chosen]
    return {'theme': chosen, 'label': label, 'background': background}
