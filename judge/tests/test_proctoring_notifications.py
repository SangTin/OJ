from unittest.mock import patch

from django.test import Client
from django.urls import reverse

from judge.models import Contest, ContestAnnouncement, Notification, make_notification
from judge.models.tests.util import create_user
from judge.tasks import send_contest_announcement
from judge.tests.test_proctoring_sync import ExamCase
from judge.utils.proctoring import exam_notifications, locked, unread_count
from judge.views.notification import NotificationAjax


class NotificationTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.ajax = reverse('notification_ajax')
        self.mark = reverse('notification_mark_read')
        self.view = reverse('contest_view', args=['exam'])
        make_notification([self.profile], 'Ticket update', priority=Notification.Priority.TICKET)
        self.ticket = self.profile.notifications.get()

    def test_filter(self):
        self.open_exam()
        with patch.object(send_contest_announcement, 'delay', side_effect=send_contest_announcement):
            ContestAnnouncement.objects.create(contest=self.contest, title='Exam update', description='Hi')
        data = self.client.get(self.ajax).json()
        self.assertEqual(data['unread_count'], 1)
        self.assertEqual([n['title'] for n in data['notifications']], ['Exam update'])
        self.assertEqual(data['notifications'][0]['actions'], [])
        page = self.client.get(reverse('notification_list'))
        self.assertNotContains(page, 'Ticket update')
        self.assertContains(page, 'quiet: true')
        self.assertContains(page, 'class="notification-badge">1')
        self.assertEqual(self.sync().json()['unread'], 1)
        self.assertEqual(self.client.post(reverse('notification_action'), {'id': self.ticket.pk}).status_code, 404)
        self.client.post(self.mark, {'id': self.ticket.pk})
        self.assertEqual(self.client.post(self.mark, {'all': 1}).json()['unread_count'], 0)
        self.ticket.refresh_from_db()
        self.assertFalse(self.ticket.read)
        self.assertEqual(self.sync().json()['unread'], 0)
        self.client.post(reverse('contest_proctor_finish', args=['exam']))
        self.assertContains(self.client.get(reverse('notification_list')), 'Ticket update')
        self.assertEqual(self.client.get(self.ajax).json()['unread_count'], 1)

    def test_switches(self):
        self.assertEqual(self.client.get(self.ajax).json()['unread_count'], 1)
        self.open_exam()
        self.assertEqual(self.sync().json()['unread'], 0)
        Contest.objects.update(proctor_quiet_notifications=False)
        self.assertEqual(self.sync().json()['unread'], 1)
        self.assertNotContains(self.client.get(self.view), 'quiet: true')
        Contest.objects.update(proctor_quiet_notifications=True)
        self.contest.proctor_overrides.create(user=self.profile, feature='quiet_notifications', enabled=False)
        self.assertEqual(self.client.get(self.ajax).json()['unread_count'], 1)
        self.assertEqual(self.sync().json()['unread'], 1)

    def test_takeover(self):
        author = create_user('author').profile
        curator = create_user('curator').profile
        self.contest.authors.add(author)
        self.contest.curators.add(curator)
        self.contest.testers.add(create_user('tester').profile)
        self.open_exam()
        self.sync(events=[self.event()])
        other = Client()
        other.force_login(self.user)
        with self.captureOnCommitCallbacks(execute=True):
            other.post(self.start)
        items = Notification.objects.exclude(pk=self.ticket.pk)
        self.assertCountEqual(items.values_list('recipient_id', flat=True), [author.pk, curator.pk])
        self.assertEqual(items.first().url, reverse('contest_proctor_detail', args=['exam', self.part.pk]))

    def test_ordinary(self):
        Contest.objects.update(proctor_enabled=False)
        page = self.client.get(self.view)
        self.assertNotContains(page, 'quiet: true')
        request = page.wsgi_request
        with self.assertNumQueries(0):
            self.assertFalse(locked(request.participation))
            self.assertIsNone(exam_notifications(request))
            self.assertEqual(unread_count(request), 1)
        with self.assertNumQueries(1):
            NotificationAjax.as_view()(request)
        self.assertRedirects(self.client.post(reverse('contest_leave', args=['exam'])), self.view)
        self.assertRedirects(self.client.post(reverse('contest_join', args=['exam'])), self.view)
        self.assertEqual(self.client.get(self.ajax).json()['unread_count'], 1)
