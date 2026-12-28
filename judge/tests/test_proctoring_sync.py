from datetime import timedelta
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Contest, Judge, Language, ProctorDraft, ProctorEvent, ProctorOps, ProctorSession
from judge.models.tests.util import create_contest, create_contest_participation, create_contest_problem, \
    create_problem, create_user
from judge.utils.proctoring import ProctorInputError, apply_ops, utf16_length


class OperationTests(TestCase):
    def test_edit(self):
        ops = [[1, 0, 0, 'Việt\n😀a'], [2, 7, 1, 'b'], [3, 6, 0, 'x'], [4, 6, 1, ''], [5, 'c', 8, 1]]
        self.assertEqual(apply_ops('', ops), ('Việt\n😀b', []))
        self.assertEqual(utf16_length('😀'), 2)

    def test_invalid(self):
        for op in ([], [0, 2, 0, ''], [0, 1, 1, ''], [0, 'c', 0, 2], [False, 0, 0, ''],
                   [0, 0, True, ''], [-1, 0, 0, ''], [0, 0, 0, 1], [0, 0, 0, '', 'bad'],
                   [0, 0, 0, '\r'], [0, 0, 0, '\ud800'], [0, 0, 0, 'a' * 65536]):
            with self.subTest(op=op), self.assertRaises(ProctorInputError):
                apply_ops('a', [op])

    def test_known(self):
        value = 'a' * 41
        self.assertEqual(apply_ops(value, [[0, 0, 41, ''], [1, 0, 0, value]])[1], [(1, '', 41, True)])


class ExamCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('student')
        cls.profile = cls.user.profile
        cls.contest = create_contest('exam', is_visible=True, proctor_enabled=True)
        cls.part = create_contest_participation(cls.contest, cls.profile)
        cls.profile.current_contest = cls.part
        cls.profile.save()
        cls.lang = Language.objects.create(key='TEST', name='Test', extension='txt', file_size_limit=1)
        cls.problem = create_problem('task', is_public=True, allowed_languages=['TEST'])
        judge = Judge.objects.create(name='judge', auth_key='key', online=True,
                                     storages=[cls.problem.effective_storage])
        judge.runtimes.add(cls.lang)
        create_contest_problem(cls.contest, cls.problem)
        cls.start = reverse('contest_proctor_start', args=['exam'])
        cls.sync_url = reverse('contest_proctor_sync', args=['exam'])
        cls.submit = reverse('contest_proctor_submit', args=['exam', 'task'])

    def setUp(self):
        self.contest.proctor_require_code = False
        self.contest.save(update_fields=['proctor_require_code'])
        self.client.force_login(self.user)
        self.now = timezone.now().replace(microsecond=0)
        self.ms = int(self.now.timestamp() * 1000)

    def open_exam(self):
        with patch('django.utils.timezone.now', return_value=self.now - timedelta(hours=1)):
            self.assertEqual(self.client.post(self.start).status_code, 302)
        self.session = ProctorSession.objects.get()

    def sync(self, **payload):
        payload.setdefault('now', self.ms)
        with patch('django.utils.timezone.now', return_value=self.now):
            return self.client.post(self.sync_url, payload, content_type='application/json')

    def batch(self, text='abc', **kwargs):
        item = dict(problem='task', version=0, length=utf16_length(text), language=self.lang.pk,
                    started_at=self.ms - 1000, ops=[[0, 0, 0, text]])
        return dict(item, **kwargs)

    def event(self, key='a', kind='leave', at=-10000, end=None):
        return {'id': key, 'kind': kind, 'at': self.ms + at, 'end': None if end is None else self.ms + end,
                'from': 'task', 'to': '', 'data': {}, 'problem': None}


class SyncTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.open_exam()

    def test_batches(self):
        batch = self.batch()
        for _ in range(2):
            response = self.sync(batches=[batch])
            self.assertEqual(response.json()['drafts']['task'], {'version': 1})
        self.assertEqual(ProctorOps.objects.count(), 1)
        response = self.sync(batches=[self.batch('bad')], events=[self.event()])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['drafts']['task'], {'version': 1, 'text': 'abc'})
        self.assertTrue(ProctorEvent.objects.filter(kind='leave').exists())
        self.assertEqual(self.sync(batches=[self.batch(version=1, length=0)]).status_code, 409)
        restore = self.batch(version=1, ops=[[1, 0, 3, 'xyz', 'r']])
        self.assertEqual(self.sync(batches=[restore]).status_code, 200)
        self.assertEqual(ProctorDraft.objects.get().text, 'xyz')

    def test_invalid(self):
        create_problem('other')
        self.assertEqual(self.client.post(self.sync_url, '{', content_type='application/json').status_code, 400)
        invalid = [{'now': 10**30}, {'events': [self.event()] * 101}, {'batches': [self.batch()] * 2},
                   {'events': [self.event(end=-11000)]}, {'events': [dict(self.event(), data={'a': 'x' * 500})]},
                   {'state': dict(value='away', page='x' * 101, at=self.ms)}]
        for fields in (dict(problem='other'), dict(language=True), dict(ops=[[0, 0, 0, '']] * 5001),
                       dict(ops=[[1, 0, -1, '']]), dict(version=2**63), dict(ops=[[86400001, 0, 0, 'x']])):
            invalid.append({'batches': [self.batch(**fields)]})
        for kind in ('takeover', 'bulk_insert', 'finish', 'settings', 'start'):
            invalid.append({'events': [self.event(kind=kind)]})
        for payload in invalid:
            with self.subTest(keys=payload.keys()):
                response = self.sync(**dict({'events': [self.event()], 'batches': [self.batch()]}, **payload))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {'error': 'invalid'})
        self.assertFalse(ProctorDraft.objects.exists())
        self.assertEqual(ProctorEvent.objects.count(), 1)
        self.session.refresh_from_db()
        self.assertEqual(self.session.last_seen, self.session.started_at)

    def test_inserts(self):
        other = create_problem('other')
        create_contest_problem(self.contest, other, order=2)
        self.session.drafts.create(problem=other, text='z' * 41)
        ops = [[1, 0, 0, 'a' * 41], [2, 0, 0, 'b' * 40], [3, 0, 0, 'c' * 41, 'p'],
               [4, 0, 0, 'z' * 41, 'p'], [5, 0, 0, 'x' * 41, 'r']]
        self.assertEqual(self.sync(batches=[self.batch(ops=ops, length=204)]).status_code, 200)
        rows = self.session.events.filter(kind__in=['restore', 'bulk_insert'])
        self.assertEqual([(e.kind, e.data['source'], e.data['known']) for e in rows],
                         [('bulk_insert', '', False), ('bulk_insert', 'p', False),
                          ('bulk_insert', 'p', True), ('restore', 'r', False)])

    def test_template_is_known(self):
        self.lang.template = '#include <bits/stdc++.h>\r\nusing namespace std;\r\n'
        self.lang.save()
        text = self.lang.template.replace('\r\n', '\n')
        batch = self.batch(text, ops=[[0, 0, 0, text, 't']])
        self.assertEqual(self.sync(batches=[batch]).status_code, 200)
        self.assertTrue(self.session.events.get(kind='bulk_insert').data['known'])

    def test_takeover(self):
        self.client.post(self.start)
        self.assertFalse(self.session.events.filter(kind='takeover').exists())
        other = Client()
        other.force_login(self.user)
        self.assertContains(other.get(self.start), 'Continue in this browser')
        other.post(self.start, HTTP_USER_AGENT='new')
        self.assertEqual(self.session.events.get(kind='takeover').data['user_agent'], 'new')
        response = self.sync()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {'error': 'session'})

    def test_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.start).status_code, 302)
        for url in (self.sync_url, self.submit):
            self.assertEqual(client.post(url).json(), {'error': 'csrf'})
            self.assertEqual(client.post(url).status_code, 403)

    def test_closing_messages(self):
        for key, order in [('a', [None, 0, 0]), ('b', [0]), ('c', [0, None])]:
            for end in order:
                self.sync(events=[self.event(key, end=end)])
            row = self.session.events.get(client_id=key)
            self.assertEqual(row.at, self.now - timedelta(seconds=10))
            self.assertEqual(row.ended_at, self.now)
        self.session.refresh_from_db()
        self.assertEqual((self.session.leave_count, self.session.leave_seconds), (3, 30))

    def test_two_leaves(self):
        self.sync(events=[self.event(), self.event('b', at=-5000)])
        first = self.session.events.get(client_id='a')
        self.assertEqual(first.ended_at, self.now - timedelta(seconds=5))
        self.assertEqual(first.data['closed'], 'seen')
        self.sync(events=[self.event(end=-6000)], state=dict(value='active', at=self.ms, page='task'))
        first.refresh_from_db()
        self.assertEqual(first.ended_at, self.now - timedelta(seconds=6))
        self.assertNotIn('closed', first.data)
        self.assertEqual(self.session.events.get(client_id='b').ended_at, self.now)

    def test_skew(self):
        for skew in (-3600000, 3600000):
            self.sync(now=self.ms + skew, events=[self.event(str(skew), at=skew - 5000, end=skew)])
            row = self.session.events.get(client_id=str(skew))
            self.assertEqual((row.at, row.ended_at), (self.now - timedelta(seconds=5), self.now))

    def test_glance(self):
        self.sync(events=[self.event()])
        self.session.refresh_from_db()
        self.assertEqual(self.session.leave_count, 1)
        self.sync(events=[self.event(kind='glance', end=-9000)])
        self.session.refresh_from_db()
        self.assertEqual((self.session.leave_count, self.session.glance_count), (0, 1))
        self.sync(events=[self.event('b', 'glance', -600000, 0)])
        self.assertEqual(self.session.events.get(client_id='b').kind, 'leave')

    def test_end(self):
        self.sync(events=[self.event()])
        limit = self.now - timedelta(seconds=2)
        Contest.objects.update(end_time=limit)
        response = self.sync(events=[self.event('b', at=-1000)], batches=[self.batch()])
        self.assertEqual(response.json(), {'status': 'ended'})
        row = self.session.events.get(kind='leave')
        self.assertEqual((row.ended_at, row.data['closed']), (limit, 'no_return'))
        self.assertFalse(ProctorDraft.objects.exists())

    def test_offline(self):
        self.sync(state=dict(value='away', at=self.ms, page='task'))
        self.now += timedelta(seconds=46)
        self.sync()
        self.assertEqual(self.session.events.get(kind='offline').at, self.session.started_at)

    def test_settings(self):
        Contest.objects.update(proctor_fullscreen=False)
        Contest.objects.update(proctor_fullscreen=True)
        self.sync()
        self.assertFalse(self.session.events.filter(kind='settings').exists())
        Contest.objects.update(proctor_fullscreen=False)
        for _ in range(2):
            self.assertFalse(self.sync().json()['features']['fullscreen'])
        self.assertEqual(self.session.events.get(kind='settings').data, {'fullscreen': [True, False]})
        self.contest.proctor_overrides.create(user=self.profile, feature='enabled', enabled=False)
        self.assertEqual(self.sync().json()['status'], 'off')

    def test_left(self):
        self.profile.remove_contest()
        response = self.sync()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {'error': 'left', 'disqualified': False})

    def test_disqualified(self):
        self.part.refresh_from_db()
        self.part.set_disqualified(True)
        for payload in ({}, {'batches': []}):
            response = self.sync(**payload)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {'error': 'left', 'disqualified': True})
        self.part.set_disqualified(False)
        self.assertEqual(self.sync().json(), {'error': 'left', 'disqualified': False})
        self.profile.refresh_from_db()
        self.profile.current_contest = self.part
        self.profile.save()
        self.assertEqual(self.sync().json()['status'], 'ok')

    def test_disqualified_after_the_end(self):
        self.part.refresh_from_db()
        self.part.set_disqualified(True)
        Contest.objects.update(end_time=self.now - timedelta(seconds=2))
        self.assertEqual(self.sync().json(), {'status': 'ended'})

    def test_mixed_batches(self):
        other = create_problem('other')
        create_contest_problem(self.contest, other, order=2)
        bad = self.batch(problem='other', language=None, ops=[[1, 1, 0, True]])
        self.assertEqual(self.sync(batches=[self.batch(), bad]).status_code, 400)
        self.assertFalse(self.session.drafts.exists())
        conflict = self.batch(problem='other', language=None, version=3)
        response = self.sync(batches=[self.batch(), conflict])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['drafts'], {'task': {'version': 1}, 'other': {'version': 0, 'text': ''}})
        self.assertEqual(self.session.drafts.get(problem=self.problem).text, 'abc')
        self.assertEqual(self.sync(batches=[self.batch('ABC')]).status_code, 409)
        self.assertEqual(self.sync(batches=[self.batch(language=None, ops=[])]).status_code, 200)
        draft = self.session.drafts.get(problem=self.problem)
        self.assertEqual((draft.text, draft.version, draft.language_id), ('abc', 1, self.lang.pk))

    def test_state_order_and_offline_threshold(self):
        self.session.last_seen = self.now - timedelta(seconds=45)
        self.session.save()
        self.sync(state=dict(value='active', at=self.ms, page='task'))
        self.assertFalse(self.session.events.filter(kind='offline').exists())
        self.now += timedelta(seconds=46)
        self.sync(state=dict(value='away', at=self.ms - 46000, page='other'))
        self.session.refresh_from_db()
        self.assertEqual((self.session.state, self.session.page), ('active', 'task'))
        row = self.session.events.get(kind='offline')
        self.assertEqual((row.at, row.ended_at), (self.now - timedelta(seconds=46), self.now))

    def test_invalid_json(self):
        for body in ('null', '[]', '{"now":true}', '[' * 2000 + ']' * 2000):
            response = self.client.post(self.sync_url, body, content_type='application/json')
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {'error': 'invalid'})
        self.assertEqual(self.session.events.count(), 1)

    def test_summary(self):
        self.profile.notifications.create(title='unread', data={'contest': self.contest.pk})
        self.profile.notifications.create(title='read', read=True)
        kinds = ['paste_blocked', 'signal_mismatch', 'fullscreen_exit']
        events = [self.event(str(i), kind) for i, kind in enumerate(kinds)]
        response = self.sync(events=events * 2).json()
        self.assertEqual(response['unread'], 1)
        self.assertEqual(response['now'], self.ms)
        self.assertEqual(response['end_time'], int(self.part.end_time.timestamp() * 1000))
        self.session.refresh_from_db()
        self.assertEqual((self.session.paste_count, self.session.mismatch_count, self.session.fullscreen_exits),
                         (1, 1, 1))

    def test_delayed_open(self):
        for key, start, kind in [('a', -5000, 'glance'), ('b', -8000, 'leave')]:
            self.sync(events=[self.event(key, at=-1000)])
            response = self.sync(events=[self.event(key, 'glance', start, start + 500)])
            self.assertEqual(response.status_code, 200)
            row = self.session.events.get(client_id=key)
            self.assertEqual(row.at, self.now + timedelta(milliseconds=start))
            self.assertEqual((row.kind, row.ended_at - row.at), (kind, timedelta(milliseconds=500)))

    def test_range_and_locks(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            response = self.sync(batches=[self.batch(ops=[[0, 1, 0, 'abc']])])
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['drafts']['task'], {'version': 0, 'text': ''})
        self.assertFalse(any('proctordraft' in q['sql'] and 'FOR UPDATE' in q['sql'] for q in queries))
        for text in ('\ud800', 'a' * 65537):
            self.assertEqual(self.sync(batches=[self.batch(text)]).status_code, 400)

    def test_cut_history(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        value = 'x' * 41
        self.sync(batches=[self.batch(value)])
        with CaptureQueriesContext(connection) as queries:
            self.sync(batches=[self.batch('', version=1, ops=[[0, 0, 41, '']])])
        self.assertFalse(any('proctorops' in q['sql'] and 'SELECT' in q['sql'] for q in queries))
        with CaptureQueriesContext(connection) as queries:
            self.sync(batches=[self.batch(value * 2, version=2, language=None, ops=[[0, 0, 0, value, 'p']] * 2)])
        self.assertEqual(sum('proctorops' in q['sql'] and 'SELECT' in q['sql'] for q in queries), 1)
        self.assertEqual([e.data['known'] for e in self.session.events.filter(kind='bulk_insert')], [False, True, True])
        self.assertEqual(self.session.drafts.get().language_id, self.lang.pk)

    def test_takeover_gap(self):
        Contest.objects.update(proctor_fullscreen=False)
        other = Client()
        other.force_login(self.user)
        other.post(self.start)
        self.assertEqual(self.session.events.get(kind='offline').at, self.session.started_at)
        other.post(self.sync_url, {'now': self.ms}, content_type='application/json')
        self.assertEqual(self.session.events.get(kind='settings').data, {'fullscreen': [True, False]})
