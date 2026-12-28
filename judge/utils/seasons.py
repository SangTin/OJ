from datetime import date, timedelta

from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# MiscConfig key set from the site settings page; empty means the calendar decides.
SEASON_CONFIG_KEY = 'seasonal_theme'
SEASONS = {
    'christmas': _('Christmas'),
    'new-year': _('New Year'),
    'tet': _('Tết'),
}
SEASON_CHOICES = [('', _('Follow the calendar')), ('off', _('Off')), *SEASONS.items()]

# First day of the Vietnamese lunar year. It is counted in UTC+7, so it can differ from the Chinese one, as in 2030.
TET_DAYS = {day.year: day for day in (
    date(2027, 2, 6), date(2028, 1, 26), date(2029, 2, 13), date(2030, 2, 2), date(2031, 1, 23),
    date(2032, 2, 11), date(2033, 1, 31), date(2034, 2, 19), date(2035, 2, 8), date(2036, 1, 28),
)}


def season_of(day):
    if day.month == 12 and day.day >= 20:
        return 'christmas'
    if day.month == 1 and day.day <= 3:
        return 'new-year'
    tet = TET_DAYS.get(day.year)
    # From about the 23rd of the last month to the 10th of the first.
    if tet and tet - timedelta(days=8) <= day <= tet + timedelta(days=9):
        return 'tet'
    return None


def seasonal_theme(request):
    # Nothing should distract users from a contest.
    if getattr(request, 'participation', None):
        return {'season': None}
    today = timezone.localdate()
    choice = request.misc_config[SEASON_CONFIG_KEY]
    if choice == 'off':
        season = None
    else:
        season = choice if choice in SEASONS else season_of(today)
    # In the second half of a year, New Year means the next one.
    return {'season': season, 'season_year': today.year + (today.month > 6)}
