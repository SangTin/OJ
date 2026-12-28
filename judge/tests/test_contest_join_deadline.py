from datetime import timedelta, timezone as tz
from unittest.mock import patch
from zoneinfo import ZoneInfo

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

    def edit(self, **values):
        self.client.force_login(self.author)
        data = {
            'key': 'exam', 'name': self.contest.name, 'description': 'Exam', 'start_time': self.local(0),
            'scoreboard_visibility': self.contest.scoreboard_visibility, 'format_name': self.contest.format_name,
            'frozen_last_minutes': 0, 'contest_problems-TOTAL_FORMS': 0, 'contest_problems-INITIAL_FORMS': 0,
        }
        response = self.client.post(reverse('contest_edit', args=['exam']), {**data, **values})
        self.contest.refresh_from_db()
        return response

    def local(self, minutes):
        value = self.start + timedelta(minutes=minutes)
        return value.astimezone(ZoneInfo(self.author.profile.timezone)).strftime('%Y-%m-%d %H:%M:%S')

    def test_edit_form_shows_the_entry_deadline(self):
        self.client.force_login(self.author)
        page = self.client.get(reverse('contest_edit', args=['exam']))
        form = page.context['form']
        self.assertEqual(form.fields['join_until'].initial, self.start + timedelta(minutes=30))
        self.assertEqual([value for value, label in form.fields['full_time_limit'].widget.choices], [False, True])
        self.assertInHTML('<option value="True" selected>Always the full time limit</option>', page.content.decode())

    def test_end_time_follows_from_the_entry_deadline(self):
        # A stale end time is ignored.
        response = self.edit(full_time_limit='True', join_until=self.local(40), time_limit='00:45:00',
                             end_time=self.local(5))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.contest.end_time, self.start + timedelta(minutes=85))
        self.assertEqual(self.contest.join_deadline, self.start + timedelta(minutes=40))

    def test_end_time_is_used_without_the_option(self):
        for time_limit, expected in (('00:45:00', timedelta(minutes=45)), ('', None)):
            with self.subTest(time_limit=time_limit):
                response = self.edit(full_time_limit='False', end_time=self.local(120), time_limit=time_limit,
                                     join_until=self.local(40))
                self.assertEqual(response.status_code, 302)
                self.assertEqual(self.contest.end_time, self.start + timedelta(minutes=120))
                self.assertEqual(self.contest.time_limit, expected)
                self.assertIsNone(self.contest.join_deadline)

    def test_edit_form_rejects_incomplete_times(self):
        full = {'full_time_limit': 'True', 'time_limit': '00:30:00', 'join_until': self.local(40)}
        cases = (
            ({**full, 'join_until': ''}, 'join_until'),
            ({**full, 'join_until': '', 'end_time': 'soon'}, 'join_until'),
            ({**full, 'join_until': 'soon'}, 'join_until'),
            ({**full, 'join_until': self.local(0)}, 'join_until'),
            ({**full, 'time_limit': ''}, '__all__'),
            ({**full, 'time_limit': '45'}, 'time_limit'),
            ({'full_time_limit': 'False', 'end_time': ''}, 'end_time'),
            ({'end_time': ''}, 'end_time'),
        )
        for values, field in cases:
            with self.subTest(values=values):
                response = self.edit(**values)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(list(response.context['form'].errors), [field])
                self.assertEqual(self.contest.end_time, self.start + timedelta(minutes=60))
