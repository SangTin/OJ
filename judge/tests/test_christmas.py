from datetime import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models.tests.util import create_contest, create_contest_participation, create_user


class ChristmasTest(TestCase):
    hat, snow, snowman = 'class="christmas-hat"', 'class="snow"', 'class="snowman"'

    def page(self, month, day, url='home'):
        now = timezone.make_aware(datetime(2026, month, day, 12))
        with patch('django.utils.timezone.now', return_value=now):
            return self.client.get(reverse(url))

    def test_decorations_follow_the_date(self):
        for month, day, shown in ((12, 19, 0), (12, 20, 1), (12, 25, 1), (12, 31, 1), (1, 1, 0), (6, 25, 0)):
            with self.subTest(month=month, day=day):
                page = self.page(month, day)
                self.assertContains(page, self.hat, shown)
                self.assertContains(page, self.snow, shown)
                self.assertContains(page, self.snowman, shown)

    def test_both_layouts(self):
        for version in ('classic', 'modern'):
            with self.subTest(version=version):
                self.client.cookies['vnoj_ui_version'] = version
                page = self.page(12, 25)
                self.assertEqual(page.context['IS_MODERN_UI'], version == 'modern')
                self.assertContains(page, self.hat, 1)
                self.assertContains(page, self.snow, 1)
                self.assertContains(page, self.snowman, 1)

    def test_snow_falls_only_on_the_home_page(self):
        page = self.page(12, 25, 'problem_list')
        self.assertContains(page, self.hat, 1)
        self.assertNotContains(page, self.snow)
        self.assertNotContains(page, self.snowman)

    def test_nothing_distracts_from_a_contest(self):
        user = create_user('student')
        contest = create_contest('exam', is_visible=True,
                                 start_time=timezone.make_aware(datetime(2026, 12, 25, 11)),
                                 end_time=timezone.make_aware(datetime(2026, 12, 25, 14)))
        part = create_contest_participation(contest, user.profile,
                                            real_start=timezone.make_aware(datetime(2026, 12, 25, 11)))
        user.profile.current_contest = part
        user.profile.save()
        self.client.force_login(user)
        page = self.page(12, 25)
        self.assertNotContains(page, self.hat)
        self.assertNotContains(page, self.snow)
        self.assertNotContains(page, self.snowman)
