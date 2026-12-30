from datetime import date, datetime
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import MiscConfig
from judge.models.tests.util import create_contest, create_contest_participation, create_user
from judge.utils.seasons import SEASON_CHOICES, SEASON_CONFIG_KEY, scene_of, season_of

LOGO = {'christmas': 'class="christmas-hat"', 'new-year': 'class="season-logo"', 'tet': 'class="season-logo"'}
FALLING = {'christmas': 'class="snow"', 'new-year': 'class="confetti"', 'tet': 'class="blossoms"'}
STAND = {'christmas': 'class="snowman"', 'new-year': 'class="season-stand"', 'tet': 'class="season-stand"'}
GREETING = 'class="greeting"'


class CalendarTest(SimpleTestCase):
    def test_dates(self):
        for day, season in (
            ((2026, 12, 19), None), ((2026, 12, 20), 'christmas'), ((2026, 12, 31), 'christmas'),
            ((2027, 1, 1), 'new-year'), ((2027, 1, 3), 'new-year'), ((2027, 1, 4), None),
            ((2027, 1, 28), None), ((2027, 1, 29), 'tet'), ((2027, 2, 6), 'tet'), ((2027, 2, 15), 'tet'),
            ((2027, 2, 16), None), ((2028, 1, 26), 'tet'), ((2027, 6, 25), None), ((2099, 2, 6), None),
        ):
            with self.subTest(day=day):
                self.assertEqual(season_of(date(*day)), season)

    def test_scenes(self):
        for day, scene in (
            ((2026, 12, 25), 'christmas'), ((2027, 1, 1), 'new-year'), ((2027, 2, 6), 'tet'), ((2027, 9, 9), None),
            ((2027, 9, 10), 'mid-autumn'), ((2027, 9, 15), 'mid-autumn'), ((2027, 9, 16), 'mid-autumn'),
            ((2027, 9, 17), None), ((2099, 9, 15), None),
        ):
            with self.subTest(day=day):
                self.assertEqual(scene_of(date(*day)), scene)


class SeasonTest(TestCase):
    def setUp(self):
        cache.delete('misc_config')  # rolled back settings stay in the cache

    def page(self, year, month, day, url='home'):
        now = timezone.make_aware(datetime(year, month, day, 12))
        with patch('django.utils.timezone.now', return_value=now):
            return self.client.get(reverse(url))

    def check(self, page, season, home=True):
        for parts, shown in ((LOGO, True), (FALLING, home), (STAND, home)):
            for part in set(parts.values()):
                self.assertContains(page, part, int(bool(season) and shown and parts[season] == part))
        self.assertContains(page, GREETING, int(season in ('new-year', 'tet') and home))

    def test_calendar_in_both_layouts(self):
        for version in ('classic', 'modern'):
            self.client.cookies['vnoj_ui_version'] = version
            for day, season in (((2026, 12, 25), 'christmas'), ((2027, 1, 1), 'new-year'), ((2027, 2, 6), 'tet'),
                                ((2027, 6, 25), None)):
                with self.subTest(version=version, season=season):
                    page = self.page(*day)
                    self.assertEqual(page.context['IS_MODERN_UI'], version == 'modern')
                    self.check(page, season)

    def test_only_the_logo_outside_the_home_page(self):
        for day, season in (((2026, 12, 25), 'christmas'), ((2027, 1, 1), 'new-year'), ((2027, 2, 6), 'tet')):
            with self.subTest(season=season):
                self.check(self.page(*day, url='problem_list'), season, home=False)

    def test_year(self):
        self.assertContains(self.page(2027, 1, 1), '>2027</text>')
        MiscConfig.objects.create(key=SEASON_CONFIG_KEY, value='new-year')
        self.assertContains(self.page(2026, 12, 25), '>2027</text>')

    def test_choice_wins_over_the_calendar(self):
        config = MiscConfig.objects.create(key=SEASON_CONFIG_KEY, value='off')
        self.check(self.page(2026, 12, 25), None)
        for value, season in (('tet', 'tet'), ('christmas', 'christmas'), ('unknown', None)):
            with self.subTest(value=value):
                config.value = value
                config.save()
                self.check(self.page(2027, 6, 25), season)

    def test_site_settings(self):
        url = reverse('misc_config')
        self.assertEqual(self.client.post(url, {'seasonal_theme': 'tet'}).status_code, 404)
        self.client.force_login(create_user('admin', is_superuser=True, is_staff=True))
        for value, _label in SEASON_CHOICES:
            with self.subTest(value=value):
                self.assertRedirects(self.client.post(url, {'seasonal_theme': value}), url)
                self.assertEqual(''.join(MiscConfig.objects.filter(key=SEASON_CONFIG_KEY)
                                         .values_list('value', flat=True)), value)
                self.assertEqual(self.client.get(url).context['form'].initial.get('seasonal_theme', ''), value)
        self.assertEqual(self.client.post(url, {'seasonal_theme': 'other'}).status_code, 200)

    def test_nothing_distracts_from_a_contest(self):
        user = create_user('student')
        start, end = (timezone.make_aware(datetime(2027, 2, 6, hour)) for hour in (11, 14))
        contest = create_contest('exam', is_visible=True, start_time=start, end_time=end)
        user.profile.current_contest = create_contest_participation(contest, user.profile, real_start=start)
        user.profile.save()
        self.client.force_login(user)
        self.check(self.page(2027, 2, 6), None)
        MiscConfig.objects.create(key=SEASON_CONFIG_KEY, value='tet')
        self.check(self.page(2027, 2, 6), None)

    def test_band_of_the_modern_layout(self):
        clock = "setAttribute('data-scene'"
        self.client.cookies['vnoj_ui_version'] = 'modern'
        for day, scene in (((2026, 12, 25), 'christmas'), ((2027, 2, 6), 'tet'), ((2027, 9, 15), 'mid-autumn')):
            with self.subTest(scene=scene):
                page = self.page(*day, url='problem_list')
                self.assertContains(page, 'data-scene="%s"' % scene)
                self.assertNotContains(page, clock)
        for day in (2027, 1, 1), (2028, 1, 3):
            self.assertContains(self.page(*day, url='problem_list'), """style="--year: '%d'">""" % day[0])
        # The Mid-Autumn Festival only changes the band.
        self.check(self.page(2027, 9, 15), None)
        page = self.page(2027, 6, 25, url='problem_list')
        self.assertNotContains(page, 'data-scene="')
        self.assertContains(page, clock)

        config = MiscConfig.objects.create(key=SEASON_CONFIG_KEY, value='off')
        page = self.page(2027, 2, 6, url='problem_list')
        self.assertNotContains(page, 'data-scene')
        config.value = 'mid-autumn'
        config.save()
        self.assertContains(self.page(2027, 2, 6, url='problem_list'), 'data-scene="mid-autumn"')
