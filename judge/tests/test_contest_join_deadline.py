from datetime import timedelta, timezone as tz
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Contest, ContestParticipation
from judge.models.tests.util import create_contest, create_user


class JoinDeadlineTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('student')
        cls.author = create_user('author', user_permissions=['edit_own_contest'])

    def setUp(self):
        self.start = timezone.now().replace(microsecond=0)
        self.contest = create_contest(
            'exam', is_visible=True, authors=['author'], start_time=self.start,
            end_time=self.start + timedelta(minutes=60), time_limit=timedelta(minutes=30), full_time_limit=True,
        )
        self.client.force_login(self.user)

    def at(self, minutes):
        return patch('django.utils.timezone.now', return_value=self.start + timedelta(minutes=minutes))

    def join(self, minutes):
        with self.at(minutes):
            return self.client.post(reverse('contest_join', args=['exam']))

    def view(self, minutes):
        with self.at(minutes):
            return self.client.get(reverse('contest_view', args=['exam']))

    def test_everyone_who_joins_gets_the_full_time(self):
        for minutes in (0, 12, 30):
            with self.subTest(minutes=minutes):
                ContestParticipation.objects.all().delete()
                self.assertEqual(self.join(minutes).status_code, 302)
                part = ContestParticipation.objects.get()
                self.assertEqual(part.end_time - part.real_start, timedelta(minutes=30))

    def test_joining_closes_when_the_full_time_no_longer_fits(self):
        for minutes in (31, 59):
            self.assertContains(self.join(minutes), 'Joining has closed', status_code=403)
        self.assertFalse(ContestParticipation.objects.exists())

    def test_option_is_off_by_default(self):
        self.assertFalse(create_contest('other').full_time_limit)
        Contest.objects.update(full_time_limit=False)
        self.assertEqual(self.join(50).status_code, 302)
        part = ContestParticipation.objects.get()
        self.assertEqual(part.end_time, self.contest.end_time)

    def test_joined_user_can_come_back_after_the_deadline(self):
        self.join(20)
        self.client.post(reverse('contest_leave', args=['exam']))
        self.assertEqual(self.join(40).status_code, 302)
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.current_contest, ContestParticipation.objects.get(virtual=0))

    def test_registered_user_must_also_join_in_time(self):
        epoch = timezone.datetime(1970, 1, 1, tzinfo=tz.utc)
        ContestParticipation.objects.create(contest=self.contest, user=self.user.profile, real_start=epoch)
        self.assertEqual(self.join(31).status_code, 403)
        self.assertNotContains(self.view(31), 'value="Join contest"')
        self.assertEqual(self.join(30).status_code, 302)
        part = ContestParticipation.objects.get()
        self.assertEqual(part.end_time, self.contest.end_time)

    def test_editor_can_spectate_after_the_deadline(self):
        self.client.force_login(self.author)
        self.assertEqual(self.join(50).status_code, 302)
        self.assertEqual(ContestParticipation.objects.get().virtual, ContestParticipation.SPECTATE)

    def test_virtual_join_after_the_contest(self):
        self.assertEqual(self.join(61).status_code, 302)
        self.assertEqual(ContestParticipation.objects.get().virtual, 1)

    def test_contest_page(self):
        page = self.view(10)
        self.assertContains(page, 'to get the full time')
        self.assertContains(page, 'value="Join contest"')
        self.assertNotContains(self.view(31), 'value="Join contest"')
        self.assertNotContains(self.view(61), 'to get the full time')

    def test_validation(self):
        self.contest.full_clean(exclude=['format_config'])
        for values in (dict(time_limit=None), dict(time_limit=timedelta(minutes=60)),
                       dict(end_time=self.start + timedelta(minutes=30))):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                contest = Contest.objects.get(pk=self.contest.pk)
                for key, value in values.items():
                    setattr(contest, key, value)
                contest.clean()

    def test_teacher_sets_the_time_limit(self):
        self.client.force_login(self.author)
        url = reverse('contest_edit', args=['exam'])
        for name in ('time_limit', 'full_time_limit'):
            self.assertContains(self.client.get(url), 'name="%s"' % name)
        self.assertContains(self.client.get(url), '<option value="True" selected>')
        start = timezone.localtime(self.start)
        data = {
            'key': 'exam', 'name': self.contest.name, 'description': 'Exam',
            'start_time': start.strftime('%Y-%m-%d %H:%M:%S'),
            'end_time': (start + timedelta(hours=2)).strftime('%Y-%m-%d %H:%M:%S'),
            'scoreboard_visibility': self.contest.scoreboard_visibility, 'format_name': self.contest.format_name,
            'frozen_last_minutes': 0, 'contest_problems-TOTAL_FORMS': 0, 'contest_problems-INITIAL_FORMS': 0,
        }
        cases = (
            (dict(time_limit='00:45:00', full_time_limit='True'), 302, (timedelta(minutes=45), True)),
            (dict(time_limit='45', full_time_limit='True'), 200, (timedelta(minutes=45), True)),
            (dict(time_limit='02:00:00', full_time_limit='True'), 200, (timedelta(minutes=45), True)),
            (dict(time_limit='', full_time_limit='True'), 200, (timedelta(minutes=45), True)),
            (dict(time_limit='00:45:00', full_time_limit='False'), 302, (timedelta(minutes=45), False)),
            (dict(time_limit=''), 302, (None, False)),
        )
        for values, status, expected in cases:
            with self.subTest(values=values):
                self.assertEqual(self.client.post(url, {**data, **values}).status_code, status)
                self.contest.refresh_from_db()
                self.assertEqual((self.contest.time_limit, self.contest.full_time_limit), expected)
