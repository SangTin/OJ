import json
import re
from datetime import timedelta

from django.test import Client
from django.urls import resolve, reverse

from judge.models import Contest, ContestParticipation
from judge.template_context import proctoring
from judge.tests.test_proctoring_sync import ExamCase


class PresenceTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.view = reverse('contest_view', args=['exam'])
        self.profile.user_script = 'window.userScriptMarker = true;'
        self.profile.save(update_fields=['user_script'])

    def config(self, response, name='proctor-presence'):
        self.assertEqual(response.status_code, 200)
        match = re.search(r'id="%s">(.*?)</script>' % name, response.content.decode(), re.S)
        self.assertIsNotNone(match)
        return json.loads(match[1])

    def test_browser(self):
        self.open_exam()
        other = Client()
        self.assertNotContains(other.get(self.view), 'proctor-presence')
        other.force_login(self.user)
        page = other.get(self.view)
        self.assertNotContains(page, 'proctor-presence')
        self.assertNotContains(page, 'userScriptMarker')
        response = self.client.get(self.view, {'private': 'secret'})
        config = self.config(response)
        self.assertEqual(config['page'], 'contest_view')
        self.assertEqual(config['session'], self.session.pk)
        self.assertEqual(config['sync_url'], self.sync_url)
        self.assertTrue(config['token'])
        self.assertTrue(config['features']['enabled'])
        request = response.wsgi_request
        request.resolver_match = resolve(reverse('problem_detail', args=['task']))
        self.assertEqual(proctoring(request)['proctor_presence']['page'], 'problem_detail:task')
        request.resolver_match = None
        self.assertEqual(proctoring(request)['proctor_presence']['page'], '')

    def check_pages(self, monitored, active=False):
        for ui in ('classic', 'modern'):
            self.client.cookies['vnoj_ui_version'] = ui
            page = self.client.get(self.view)
            self.assertContains(page, 'userScriptMarker', count=int(not monitored))
            self.assertContains(page, 'id="proctor-presence"', count=int(active))

    def test_scripts(self):
        self.check_pages(True)
        self.open_exam()
        self.check_pages(True, True)
        Contest.objects.update(proctor_enabled=False)
        self.check_pages(False)

    def test_ended(self):
        self.open_exam()
        Contest.objects.update(end_time=self.now - timedelta(minutes=1))
        self.check_pages(False)

    def test_spectator(self):
        self.open_exam()
        ContestParticipation.objects.update(virtual=ContestParticipation.SPECTATE)
        self.check_pages(False)

    def test_room(self):
        self.open_exam()
        for ui in ('classic', 'modern'):
            self.client.cookies['vnoj_ui_version'] = ui
            page = self.client.get(reverse('contest_workspace', args=['exam']))
            self.assertContains(page, 'proctor/core.js', count=1)
            self.assertContains(page, 'proctor/guard.js', count=1)
            room = self.config(page, 'room-data')
            self.assertEqual(room['features'], self.config(page)['features'])
            self.assertEqual(room['leave_count'], 0)

    def test_complete_leave(self):
        self.open_exam()
        for kind in ('switch', 'glance'):
            opening = self.event(kind, at=-1000)
            response = self.sync(events=[opening], batches=[self.batch(version=10)])
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()['leave_count'], 1)
            result = self.sync(events=[dict(opening, kind=kind, end=self.ms)])
            self.assertEqual(result.json()['leave_count'], 0)
            event = self.session.events.get(client_id=kind)
            self.assertEqual(event.kind, kind)
            self.assertEqual(event.ended_at, self.now)

    def test_complete_idle(self):
        self.open_exam()
        opening = self.event(kind='idle', at=-240000)
        self.sync(events=[opening])
        self.assertIsNone(self.session.events.get(client_id='a').ended_at)
        self.sync(events=[dict(opening, end=self.ms)])
        self.assertEqual(self.session.events.get(client_id='a').ended_at, self.now)
