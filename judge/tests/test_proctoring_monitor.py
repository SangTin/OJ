import json
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from reversion.models import Version

from judge.models import ProctorOverride, ProctorSession
from judge.models.tests.util import create_contest, create_contest_participation, create_user
from judge.tests.test_proctoring_sync import ExamCase
from judge.views.proctoring_monitor import monitor_data


class MonitorTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.teacher = create_user('teacher', user_permissions=['edit_own_contest'])
        self.contest.authors.add(self.teacher.profile)
        self.monitor = reverse('contest_proctor_monitor', args=['exam'])
        self.data = reverse('contest_proctor_monitor_data', args=['exam'])
        self.settings = reverse('contest_proctor_monitor_settings', args=['exam'])
        self.detail = reverse('contest_proctor_detail', args=['exam', self.part.pk])
        self.playback = reverse('contest_proctor_playback', args=['exam', self.part.pk, 'task'])

    def post(self, **payload):
        return self.client.post(self.settings, payload, content_type='application/json')

    def test_permissions(self):
        self.open_exam()
        self.sync(batches=[self.batch()])
        editor = create_user('editor', user_permissions=['edit_own_contest'])
        create_contest('other', authors=['editor'])
        admin = create_user('admin', user_permissions=['edit_all_contest'])
        for user in (None, self.user, create_user('stranger'), editor, self.teacher, admin):
            self.client.logout()
            if user:
                self.client.force_login(user)
            status = 200 if user in (self.teacher, admin) else 404
            for url in (self.monitor, self.data, self.detail, self.playback):
                with self.subTest(user=user, url=url):
                    self.assertEqual(self.client.get(url).status_code, status)
            self.assertEqual(self.post(features={'enabled': True}).status_code, status)
        self.assertEqual(self.client.get(self.settings).status_code, 405)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.teacher)
        response = csrf.post(self.settings, {'features': {'enabled': False}}, content_type='application/json')
        self.assertRedirects(response, self.settings, fetch_redirect_response=False)
        self.contest.refresh_from_db()
        self.assertTrue(self.contest.proctor_enabled)

    def test_heading_beside_the_tabs_is_the_contest_name(self):
        self.client.force_login(self.teacher)
        for name in ('contest_view', 'contest_stats', 'contest_ranking', 'contest_proctor_monitor',
                     'contest_proctor_code'):
            with self.subTest(page=name):
                page = self.client.get(reverse(name, args=['exam'])).content.decode()
                tabs = page.split('<div class="tabs">')[1].split('<ul>')[0]
                self.assertInHTML('<h2>%s</h2>' % self.contest.name, tabs)

    def test_settings(self):
        self.client.force_login(self.teacher)
        ids = [self.part.pk, create_contest_participation(self.contest, 'second').pk]
        features = dict(fullscreen=False, lock_clipboard=True)
        response = self.post(participations=ids, features=features, reason='<script>bad</script>')
        self.assertEqual([r['overrides'] for r in response.json()['rows']], [features, features])
        self.assertContains(self.client.get(self.detail), '&lt;script&gt;bad&lt;/script&gt;')
        self.assertFalse(self.post(features=dict(enabled=False)).json()['features']['enabled'])
        version = Version.objects.get_for_object(self.contest).first()
        self.assertEqual(version.revision.user, self.teacher)
        self.assertTrue(version.revision.comment)
        self.assertEqual(ProctorOverride.objects.filter(set_by=self.teacher.profile).count(), 4)
        self.post(participations=ids, features={'fullscreen': None})
        self.assertEqual(list(ProctorOverride.objects.values_list('feature', flat=True)), ['lock_clipboard'] * 2)
        self.post(participations=ids, clear=True)
        self.assertFalse(ProctorOverride.objects.exists())

    def test_bad_payloads(self):
        self.client.force_login(self.teacher)
        other = create_contest_participation(create_contest('other'), 'otheruser')
        virtual = create_contest_participation(self.contest, 'virtual', virtual=1)
        valid = dict(participations=[self.part.pk], features=dict(enabled=False))
        bad = [[], None, {}, dict(features=[]), dict(features={}), dict(features=dict(enabled=None)),
               dict(features=dict(enabled=0)), dict(features=dict(enabled=False, unknown=True)),
               dict(valid, clear=True), dict(valid, reason=1), dict(valid, reason='a' * 256),
               dict(valid, features=dict(fullscreen='false')), dict(valid, extra=True)]
        for ids in ([], [True], '1', [self.part.pk, other.pk], [virtual.pk], [999999]):
            bad.append(dict(valid, participations=ids))
        for payload in bad:
            with self.subTest(payload=payload):
                response = self.client.post(self.settings, data=json.dumps(payload),
                                            content_type='application/json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('error', response.json())
        self.contest.refresh_from_db()
        self.assertTrue(self.contest.proctor_enabled)
        self.assertFalse(ProctorOverride.objects.exists())

    def test_queries(self):
        for i in range(1, 40):
            part = create_contest_participation(self.contest, 's%d' % i)
            ProctorSession.objects.create(participation=part)
            if i in (1, 39):
                with self.assertNumQueries(4):
                    self.assertEqual(len(monitor_data(self.contest)['rows']), i + 1)

    def test_origin(self):
        self.open_exam()
        teacher = Client()
        teacher.force_login(self.teacher)
        origin = re.compile('(?:Known|Unknown) origin')
        self.sync(batches=[self.batch('a' * 40)])
        self.assertEqual(origin.findall(teacher.get(self.detail).content.decode()), [])
        self.sync(batches=[self.batch('b' * 41, version=1, length=81)])
        self.assertEqual(origin.findall(teacher.get(self.detail).content.decode()), ['Unknown origin'])

    def test_status_and_zone(self):
        self.open_exam()
        self.session.last_seen = self.now
        self.session.save()
        self.client.force_login(self.teacher)
        page = self.client.get(self.detail)
        self.assertContains(page, 'No typing recorded.')
        end = timezone.localtime(self.contest.end_time + timedelta(days=settings.PROCTOR_RETENTION_DAYS))
        self.assertContains(page, end.strftime('deleted after %d/%m/%Y.'))
        self.assertEqual(self.client.get(self.data).json()['rows'][0]['status'], 'active')
        self.session.last_seen = self.now - timedelta(seconds=46)
        self.session.save()
        self.assertEqual(self.client.get(self.data).json()['rows'][0]['status'], 'offline')
        self.session.state = 'away'
        self.session.save()
        for zone in ('America/New_York', 'Asia/Ho_Chi_Minh'):
            self.teacher.profile.timezone = zone
            self.teacher.profile.save()
            row = self.client.get(self.data).json()['rows'][0]
            self.assertEqual(row['status'], 'away')
            expected = self.session.state_at.astimezone(ZoneInfo(zone)).strftime('%H:%M:%S')
            self.assertEqual(row['since'], expected)
            self.assertContains(self.client.get(self.detail), expected)
        self.contest.end_time = self.now
        self.contest.save()
        self.assertEqual(self.client.get(self.data).json()['rows'][0]['status'], 'ended')

    def test_counters(self):
        self.open_exam()
        self.session.paste_count = 3
        self.session.save()
        self.client.force_login(self.teacher)
        features = {'lock_clipboard': False}
        row = self.post(features=features).json()['rows'][0]
        self.assertEqual(row['paste_count'], dict(enabled=False, value=3, off=0))
        self.assertEqual(row['leave_count'], dict(enabled=True, value=0, off=0))
        for seconds, value in ((30, False), (10, True)):
            self.session.events.create(kind='settings', at=self.now - timedelta(seconds=seconds),
                                       data={'enabled': [not value, value]})
        row = self.post(features={'lock_clipboard': True}).json()['rows'][0]
        self.assertEqual(row['paste_count'], dict(enabled=True, value=3, off=20))
        self.assertEqual(row['leave_count']['off'], 20)
        self.assertContains(self.client.get(self.detail), 'Periods with features off')

    def test_empty_and_tab(self):
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(self.detail), 'Not started')
        self.assertEqual(self.client.get(self.data).json()['rows'][0]['status'], 'not started')
        url = reverse('contest_view', args=['exam'])
        self.assertContains(self.client.get(url), self.monitor)
        self.post(features=dict(enabled=False))
        self.assertNotContains(self.client.get(url), self.monitor)
        self.assertContains(self.client.get(self.monitor), self.monitor)

    def test_playback(self):
        self.open_exam()
        text = '</script>😀'
        self.sync(batches=[self.batch(text)], events=[self.event(end=-2000)])
        self.client.force_login(self.teacher)
        response = self.client.get(self.playback).json()
        self.assertEqual(response['final'], text)
        self.assertEqual(response['batches'], [dict(at=self.ms - 1000, ops=[[0, 0, 0, text]])])
        self.assertFalse(response['incomplete'])
        self.assertEqual(response['marks'][0]['kind'], 'leave')
        self.assertNotContains(self.client.get(self.detail), text)

    def test_modern_pages_and_event_data(self):
        self.open_exam()
        self.sync(batches=[self.batch()])
        self.session.events.create(kind='signal_mismatch', at=self.now,
                                   data=dict(type='signal', detail='<b>example</b>', token='private-value'))
        self.client.force_login(self.teacher)
        self.client.cookies['vnoj_ui_version'] = 'modern'
        self.assertContains(self.client.get(self.monitor), 'id="monitor-table"')
        detail = self.client.get(self.detail)
        self.assertContains(detail, 'id="typing-editor"')
        self.assertContains(detail, '&lt;b&gt;example&lt;/b&gt;')
        self.assertNotContains(detail, 'private-value')

    def test_starting_template_is_not_logged(self):
        self.open_exam()
        for length, data in enumerate((dict(source='t', known=True), dict(source='t', known=False),
                                       dict(source='p', known=True), dict(source='', known=False)), start=901):
            self.session.events.create(kind='bulk_insert', at=self.now, problem=self.problem,
                                       data=dict(data, length=length))
        self.client.force_login(self.teacher)
        detail = self.client.get(self.detail)
        self.assertNotContains(detail, 'Length: 901')
        for length in (902, 903, 904):
            self.assertContains(detail, 'Length: %d' % length)

    def test_signals_are_explained(self):
        self.open_exam()
        self.client.force_login(self.teacher)
        cases = (
            (dict(type='element', detail='qb-div'),
             'Something was added to the page, possibly by a browser extension: qb-div'),
            (dict(type='override', detail='hidden, hasFocus'),
             'Browser functions used for monitoring were changed: hidden, hasFocus'),
            (dict(type='size'), 'The page changed size in full screen, possibly because a side panel was opened'),
            (dict(type='frames'), 'The page stopped updating while it was open'),
            (dict(type='screenshot'), 'The screenshot key was pressed'),
            (dict(type='devtools'), 'Developer tools were opened'),
            (dict(type='other', detail='value'), 'other: value'),
            (dict(type=['element'], detail=5), ''),
        )
        for data, text in cases:
            with self.subTest(data=data):
                self.session.events.all().delete()
                self.session.events.create(kind='signal_mismatch', at=self.now, data=data)
                self.assertContains(self.client.get(self.detail), '<td>%s</td></tr>' % text)

    def test_other_participation(self):
        self.client.force_login(self.teacher)
        other = create_contest_participation(create_contest('other'), 'otheruser')
        virtual = create_contest_participation(self.contest, 'virtual', virtual=1)
        for part in (other, virtual):
            url = reverse('contest_proctor_detail', args=['exam', part.pk])
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(len(self.client.get(self.data).json()['rows']), 1)
