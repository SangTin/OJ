import json
from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from judge.mcp import TOOLS, call_tool, not_editable
from judge.models import ContestSubmission, ProctorSession, Submission
from judge.models.tests.util import create_contest, create_contest_participation, create_contest_problem, \
    create_problem, create_user


class ReportTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.owner = create_user('teacher', is_staff=True, user_permissions=['edit_own_contest'])
        self.tester = create_user('tester', is_staff=True, user_permissions=['edit_own_contest'])
        self.other = create_user('other', is_staff=True)
        self.contest = create_contest('exam', proctor_enabled=True, authors=['teacher'], testers=['tester'])
        self.problem = create_problem('task')
        self.cp = create_contest_problem(self.contest, self.problem)
        self.session = self.student('zoe')
        self.profile = self.session.participation.user
        self.draft = self.session.drafts.create(problem=self.problem)
        self.args = dict(key='exam', username='zoe', problem='task')

    def student(self, name, **kwargs):
        user = create_user(name, email='secret@example.com', first_name='SecretName')
        participation = create_contest_participation(self.contest, user.profile)
        return ProctorSession.objects.create(participation=participation, started_at=self.at(-100),
                                             last_seen=self.now, token='secret-token', user_agent='SecretBrowser',
                                             ip='192.0.2.1', **kwargs)

    def at(self, seconds):
        return self.now + timedelta(seconds=seconds)

    def iso(self, seconds):
        return self.at(seconds).isoformat()

    def event(self, kind, at=0, end=None, **kwargs):
        return self.session.events.create(kind=kind, at=self.at(at), ended_at=self.at(end) if end is not None else None,
                                          **kwargs)

    def report(self, name, **kwargs):
        tool = 'get_proctoring_' + name
        self.assertTrue(TOOLS[tool]['annotations']['readOnlyHint'])
        args = {key: self.args[key] for key in TOOLS[tool]['inputSchema']['required']}
        with CaptureQueriesContext(connection) as queries, patch('django.utils.timezone.now', return_value=self.now):
            result = call_tool(self.owner, tool, dict(args, **kwargs))
        self.assertFalse(any(q['sql'].startswith(('INSERT', 'UPDATE', 'DELETE')) for q in queries))
        serialized = json.dumps(result).lower()
        for private in ('192.0.2.1', 'secret', 'user_agent', '"ip"', 'email', 'token', 'real_name'):
            self.assertNotIn(private, serialized)
        return result

    def test_summary(self):
        self.student('ann', state='away')
        self.contest.proctor_overrides.create(user=self.profile, feature='fullscreen', enabled=False)
        self.session.leave_count = 2
        self.session.leave_seconds = 15
        self.session.glance_count = 3
        self.session.paste_count = 4
        self.session.fullscreen_exits = 5
        self.session.mismatch_count = 6
        self.session.save()
        self.event('leave', -60, -50)
        self.event('leave', -10, -5)
        for kind in ('takeover', 'offline', 'idle', 'idle'):
            self.event(kind)
        for known in (False, True):
            self.event('bulk_insert', data={'known': known})
        stats = dict(leave_count=2, leave_seconds=15, longest_leave_seconds=10, glance_count=3,
                     blocked_paste_count=4, fullscreen_exits=5, mismatch_count=6, takeover_count=1,
                     offline_count=1, idle_count=2, large_insert_count=2, unknown_large_insert_count=1)
        first = dict(stats, username='zoe', started_at=self.iso(-100), last_seen=self.iso(0), status='active',
                     disabled_features=['fullscreen'])
        self.assertEqual(self.report('summary', limit=1), dict(key='exam', name='exam', proctored=True,
                                                               medians={k: v / 2 for k, v in stats.items()},
                                                               items=[first], next_offset=1))
        second = self.report('summary', offset=1)
        self.assertIsNone(second['next_offset'])
        self.assertEqual(second['items'][0]['status'], 'away')
        self.session.last_seen = self.at(-46)
        self.session.save()
        self.assertEqual(self.report('summary')['items'][0]['status'], 'offline')
        self.now = self.contest.end_time + timedelta(seconds=1)
        self.assertEqual(self.report('summary')['items'][0]['status'], 'ended')

    def test_queries_and_sort(self):
        self.student('ann', leave_seconds=20)
        self.report('summary')
        with CaptureQueriesContext(connection) as two:
            self.report('summary')
        for name in ('a', 'b', 'c', 'd'):
            self.student(name)
        self.event('bulk_insert', data={'known': False})
        with CaptureQueriesContext(connection) as six:
            result = self.report('summary')
        self.assertEqual(len(two), len(six))
        self.assertEqual([r['username'] for r in result['items']], ['zoe', 'ann', 'a', 'b', 'c', 'd'])

    def test_events(self):
        self.event('leave', -10)
        self.event('takeover', -90, -80, from_page='one', to_page='two', problem=self.problem,
                   data=dict(ip='192.0.2.1', previous_user_agent='SecretBrowser', nested=[dict(email='secret')],
                             previous_ip='192.0.2.1', user_agent='SecretBrowser', token='secret', real_name='secret',
                             keep=1))
        first = dict(kind='takeover', at=self.iso(-90), ended_at=self.iso(-80), seconds=10, from_page='one',
                     to_page='two', problem='task', data={'nested': [{}], 'keep': 1})
        self.assertEqual(self.report('events', limit=1), {'items': [first], 'next_offset': 1})
        last = self.report('events', offset=1)
        self.assertIsNone(last['items'][0]['ended_at'])
        self.assertIsNone(last['items'][0]['seconds'])
        self.assertIsNone(last['next_offset'])

    def batch(self, version, at, ops):
        self.draft.ops.create(version=version, started_at=self.at(at), ops=json.dumps(ops))
        self.draft.version = version
        self.draft.save()

    def test_typing(self):
        self.batch(1, -100, [[0, 0, 0, 'Việt😀'], [20000, 6, 0, 'a'], [40000, 7, 0, 'b'], [60000, 8, 0, 'c']])
        self.batch(2, 0, [[0, 0, 4, 'x' * 41, 'p']])
        self.event('leave', -30, -10)
        self.event('bulk_insert', problem=self.problem, data=dict(length=41, source='p', known=True))
        submission = Submission.objects.create(problem=self.problem, user=self.profile, language=self.profile.language,
                                               result='AC')
        ContestSubmission.objects.create(submission=submission, problem=self.cp,
                                         participation=self.session.participation, points=90)
        final = 'x' * 41 + '😀abc'
        self.assertEqual(self.report('typing'), dict(
            first_edit=self.iso(-100), last_edit=self.iso(0), typed_chars=8, deleted_chars=4, pasted_chars=41,
            cursor_jumps=1, active_seconds=60, chars_per_minute=8,
            longest_pauses=[{'from': self.iso(-40), 'seconds': 40}],
            large_inserts=[dict(at=self.iso(0), length=41, source='p', known=True, text='x' * 41)],
            after_absences=[dict(at=self.iso(-30), seconds=20, chars_added_next_60s=41)],
            snapshots=[dict(version=1, at=self.iso(-40), text='Việt😀abc'), dict(version=2, at=self.iso(0), text=final)],
            final_text=final, submissions=[dict(at=submission.date.isoformat(), result='AC', points=90)]))

    def test_truncation_and_partial_replay(self):
        self.batch(1, -600, [[0, 0, 0, 'x' * 8001]])
        for i in range(2, 11):
            self.batch(i, -600 + i * 50, [[0, 0, 0, 'y']])
        result = self.report('typing')
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['final_text']), 8000)
        self.assertEqual(len(result['snapshots']), 8)
        self.assertTrue(all(r['truncated'] and len(r['text']) == 8000 for r in result['snapshots']))
        self.assertEqual(len(result['large_inserts'][0]['text']), 500)
        self.assertEqual(len(result['longest_pauses']), 5)
        self.assertIsNone(result['chars_per_minute'])
        self.batch(11, 0, [[0, 99999, 0, 'bad']])
        partial = self.report('typing')
        self.assertTrue(partial['incomplete'])
        self.assertEqual(partial['final_text'], result['final_text'])

    def test_permissions(self):
        for name in ('get_proctoring_summary', 'get_proctoring_events', 'get_proctoring_typing'):
            args = {key: self.args[key] for key in TOOLS[name]['inputSchema']['required']}
            denied = [(self.other, args), (self.tester, args)]
            denied.extend((self.owner, dict(args, **{key: 'missing'})) for key in args)
            for user, arguments in denied:
                with self.assertRaises(PermissionDenied) as exc:
                    call_tool(user, name, arguments)
                self.assertEqual(str(exc.exception), str(not_editable()))

    def test_page_names(self):
        from judge.utils.proctoring_report import page_name

        for page, name in {'contest_workspace:task': 'Exam room A', 'problem_detail:other': 'Problem other',
                           'contest_proctor_start': 'Exam session', 'problem_list': 'Problems',
                           'user_page': 'user page'}.items():
            self.assertEqual(page_name(page, 'A'), name)

    def test_movement_log(self):
        from judge.utils.proctoring_report import movement_log

        room = 'contest_workspace:task'
        self.event('switch', -90, from_page=room, to_page='contest_ranking', problem=self.problem)
        self.event('switch', -85, from_page='contest_ranking', to_page='contest_view')
        self.event('leave', -80, -75, data={'via': 'blur'})
        self.event('switch', -70, -68, from_page='contest_view', to_page=room)
        self.event('offline', -60, -59)
        self.event('glance', -50, -49)
        self.event('idle', -40, -35)
        self.event('leave', -30, -23, data={'via': 'hidden'})
        self.event('leave', -20)
        edits = [(self.at(-19), [0, 0, 0, 'abc'], None), (self.at(-18), [0, 3, 0, 'de'], None)]
        log = movement_log(list(self.session.events.all()), {self.problem.pk: 'A'}, edits)
        visit, leave, offline, glance, hidden, opened = log['rows']
        self.assertEqual((visit['origin'], visit['target'], visit['seconds']), ('Exam room A', 'Rankings', 22))
        self.assertEqual(leave['title'], 'Lost focus')
        self.assertEqual(hidden['title'], 'Tab hidden')
        self.assertEqual((leave['added'], leave['largest']), (5, 3))
        self.assertEqual(log['idle'][0]['added'], 5)
        self.assertIsNone(opened['back'])
        self.assertEqual(log['total'], 12)
        self.assertEqual(log['counts'], dict(leave=3, glance=1, offline=1, switch=1, idle=1))
