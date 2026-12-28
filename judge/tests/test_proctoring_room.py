from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from reversion import revisions
from reversion.models import Version

from judge.models import Contest, ProctorRoom, ProctorSession
from judge.models.tests.util import create_contest, create_user
from judge.tests.test_proctoring_sync import ExamCase
from judge.utils.proctoring import room_totp


class RoomTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.contest.proctor_require_code = True
        self.contest.save()
        self.room = reverse('contest_workspace', args=['exam'])
        self.code = reverse('contest_proctor_code', args=['exam'])
        self.teacher = Client()
        user = create_user('teacher', user_permissions=['edit_own_contest', 'clone_contest'])
        self.contest.authors.add(user.profile)
        self.teacher.force_login(user)
        self.totp = room_totp(self.contest)
        clock = patch('django.utils.timezone.now', return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        cache.delete(f'proctor_tries:{self.part.pk}:{int(self.now.timestamp()) // 60}')
        cache.delete(f'proctor_failures:{self.part.pk}')

    def enter(self, offset=0):
        return self.client.post(self.start, {'code': self.totp.at(self.now, offset)})

    def test_codes(self):
        self.assertContains(self.client.get(self.start), 'name="code"')
        self.assertContains(self.enter(-2), 'Incorrect')
        other = room_totp(create_contest('other'))
        self.assertContains(self.client.post(self.start, {'code': other.at(self.now)}), 'Incorrect')
        self.assertRedirects(self.enter(-1), self.room)
        session = ProctorSession.objects.get()
        self.assertEqual(session.events.get(kind='code_failed').data, {'count': 2})
        second = Client()
        second.force_login(self.user)
        self.assertRedirects(second.get(self.room), self.start)
        self.assertContains(second.post(self.start, {'code': 'bad'}), 'Incorrect')
        self.assertEqual(session.events.filter(kind='code_failed').count(), 2)
        self.assertRedirects(second.post(self.start, {'code': self.totp.at(self.now)}), self.room)

    def test_throttle(self):
        for i in range(5):
            self.assertContains(self.client.post(self.start, {'code': 'bad'}), 'Incorrect')
        self.assertContains(self.enter(), 'next minute')
        self.clock.return_value = self.now + timedelta(minutes=1)
        self.assertRedirects(self.enter(1), self.room)
        self.assertEqual(ProctorSession.objects.get().events.get(kind='code_failed').data, {'count': 5})

    def test_reload(self):
        self.assertRedirects(self.enter(), self.room)
        self.clock.return_value = self.now + timedelta(seconds=110)
        self.assertEqual(self.client.get(self.room).status_code, 200)
        self.now += timedelta(seconds=231)
        self.clock.return_value = self.now
        self.sync()
        self.assertRedirects(self.client.get(self.room), self.start)
        self.assertContains(self.client.get(self.start), 'name="code"')
        self.assertContains(self.client.post(self.start), 'Incorrect')
        self.sync(batches=[])
        self.assertEqual(self.client.get(self.room).status_code, 200)

    def test_switches(self):
        Contest.objects.update(proctor_require_code=False)
        self.assertRedirects(self.client.post(self.start), self.room)
        Contest.objects.update(proctor_require_code=True)
        self.assertEqual(self.client.get(self.room).status_code, 200)
        self.clock.return_value = self.now + timedelta(minutes=3)
        self.contest.proctor_overrides.create(user=self.profile, feature='require_code', enabled=False)
        self.assertEqual(self.client.get(self.room).status_code, 200)

    def test_teacher(self):
        for path in ('', '/data'):
            self.assertEqual(self.client.get(self.code + path).status_code, 404)
            self.assertNotContains(self.teacher.get(self.code + path), self.totp.secret)
        self.assertEqual(self.client.post(self.code + '/rotate').status_code, 404)
        data = self.teacher.get(self.code + '/data').json()
        self.assertEqual(data, dict(code=self.totp.at(self.now), remaining_ms=60000 - self.ms % 60000))
        with revisions.create_revision():
            self.contest.save()
        self.assertNotIn(self.totp.secret, Version.objects.get_for_object(self.contest).first().serialized_data)
        self.teacher.post(reverse('contest_clone', args=['exam']), {'key': 'copy'})
        self.assertNotEqual(room_totp(Contest.objects.get(key='copy')).secret, self.totp.secret)
        self.assertRedirects(self.teacher.post(self.code + '/rotate'), self.code)
        self.assertNotEqual(ProctorRoom.objects.get(contest=self.contest).key, self.totp.secret)
        self.assertContains(self.enter(), 'Incorrect')
