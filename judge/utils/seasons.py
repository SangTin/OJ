from datetime import date, datetime, time, timedelta

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# MiscConfig key set from the site settings page; empty means the calendar decides.
SEASON_CONFIG_KEY = 'seasonal_theme'
SEASONS = {
    'christmas': _('Christmas'),
    'new-year': _('New Year'),
    'tet': _('Tết'),
    'mid-autumn': _('Mid-Autumn Festival'),
}
SEASON_CHOICES = [('', _('Follow the calendar')), ('off', _('Off')), *SEASONS.items()]

# First day of the Vietnamese lunar year. It is counted in UTC+7, so it can differ from the Chinese one, as in 2030.
TET_DAYS = {day.year: day for day in (
    date(2027, 2, 6), date(2028, 1, 26), date(2029, 2, 13), date(2030, 2, 2), date(2031, 1, 23),
    date(2032, 2, 11), date(2033, 1, 31), date(2034, 2, 19), date(2035, 2, 8), date(2036, 1, 28),
)}

# The 15th day of the 8th lunar month, counted in the same way.
MID_AUTUMN_DAYS = {day.year: day for day in (
    date(2027, 9, 15), date(2028, 10, 3), date(2029, 9, 22), date(2030, 9, 12), date(2031, 10, 1),
    date(2032, 9, 19), date(2033, 9, 8), date(2034, 9, 26), date(2035, 9, 16), date(2036, 10, 4),
)}


def season_of(day):
    if day.month == 12 and 23 <= day.day <= 27:
        return 'christmas'
    if (day.month, day.day) == (1, 1):
        return 'new-year'
    tet = TET_DAYS.get(day.year)
    # From about the 23rd of the last month, when the Kitchen Gods leave, to the 7th of the first.
    if tet and tet - timedelta(days=7) <= day <= tet + timedelta(days=6):
        return 'tet'
    mid_autumn = MID_AUTUMN_DAYS.get(day.year)
    if mid_autumn and mid_autumn - timedelta(days=2) <= day <= mid_autumn + timedelta(days=1):
        return 'mid-autumn'
    return None


def ms_to_new_year(now):
    if (now.month, now.day) != (12, 31):
        return None
    midnight = timezone.make_aware(datetime.combine(date(now.year + 1, 1, 1), time()))
    return int((midnight - now).total_seconds() * 1000)


def seasonal_theme(request):
    # Nothing should distract users from a contest.
    if getattr(request, 'participation', None):
        return {'season': None, 'band_scene': None}
    now = timezone.localtime()
    today = now.date()
    choice = request.misc_config[SEASON_CONFIG_KEY]
    if choice == 'off':
        season = scene = None
    else:
        season = choice if choice in SEASONS else season_of(today)
        # On an ordinary day the band follows the clock of the reader: day, dusk, night.
        scene = season or 'clock'
    # In the second half of a year, New Year means the next one.
    return {
        'season': season,
        'band_scene': scene,
        'season_year': today.year + (today.month > 6),
        'ms_to_new_year': None if choice == 'off' else ms_to_new_year(now),
    }
