from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings

from dmoj.celery import app
from judge.models import Contest, ContestSubmission, ProctorDraft, ProctorEvent, ProctorOps, ProctorOverride, \
    ProctorSession, Submission
from judge.models.tests.util import create_contest, create_contest_participation, create_contest_problem
from judge.tasks.proctoring import delete_old_proctoring_data
from judge.tests.test_proctoring_sync import ExamCase


class ProctorRetentionTests(ExamCase):
    def populate(self, participation):
        session = ProctorSession.objects.create(participation=participation, token='token', ip='192.0.2.1',
                                                user_agent='browser', leave_count=3, leave_seconds=42)
        draft = ProctorDraft.objects.create(session=session, problem=self.problem, text='code')
        for version in range(1, 6):
            ProctorOps.objects.create(draft=draft, version=version, started_at=self.now, ops='[]')
            ProctorEvent.objects.create(session=session, kind='leave', at=self.now)
        return session

    def clean_up(self):
        with patch('judge.tasks.proctoring.timezone.now', return_value=self.now):
            delete_old_proctoring_data()

    def assert_kept(self, session):
        session.refresh_from_db()
        self.assertEqual((session.ip, session.user_agent), ('192.0.2.1', 'browser'))
        self.assertEqual(session.events.count(), 5)
        self.assertEqual(session.drafts.get().ops.count(), 5)

    def assert_expired(self, session):
        session.refresh_from_db()
        self.assertEqual((session.ip, session.user_agent), (None, ''))
        self.assertEqual((session.leave_count, session.leave_seconds), (3, 42))
        self.assertFalse(session.events.exists())
        self.assertFalse(session.drafts.exists())
        self.assertFalse(ProctorOps.objects.filter(draft__session=session).exists())

    @patch('judge.tasks.proctoring.BATCH_SIZE', 2)
    def test_expired_batches_and_running_contest(self):
        running = self.populate(self.part)
        expired = []
        for i in range(5):
            contest = create_contest('old%d' % i, end_time=self.now - timedelta(days=31))
            expired.append(self.populate(create_contest_participation(contest, self.profile)))
        override = ProctorOverride.objects.create(contest=contest, user=self.profile, feature='enabled', enabled=True)
        submission = Submission.objects.create(problem=self.problem, user=self.profile, language=self.lang, result='AC')
        entry = ContestSubmission.objects.create(submission=submission, participation=expired[-1].participation,
                                                 problem=create_contest_problem(contest, self.problem), points=90)

        self.clean_up()
        for session in expired:
            self.assert_expired(session)
        self.assert_kept(running)
        self.assertEqual(ProctorOps.objects.count(), 5)
        override.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(entry.points, 90)
        submission.refresh_from_db()
        self.assertEqual(submission.result, 'AC')
        with self.assertNumQueries(4) as queries:
            self.clean_up()
        for query in queries:
            self.assertTrue(query['sql'].startswith('SELECT'))

    def test_cutoff(self):
        session = self.populate(self.part)
        cutoff = self.now - timedelta(days=30)
        for seconds in (1, 0, -1):
            Contest.objects.filter(pk=self.contest.pk).update(end_time=cutoff + timedelta(seconds=seconds))
            self.clean_up()
            if seconds < 0:
                self.assert_expired(session)
            else:
                self.assert_kept(session)

    @override_settings(PROCTOR_RETENTION_DAYS=7)
    def test_custom_retention(self):
        session = self.populate(self.part)
        Contest.objects.filter(pk=self.contest.pk).update(end_time=self.now - timedelta(days=8))
        self.clean_up()
        self.assert_expired(session)

    def test_daily_task(self):
        name = 'judge.tasks.proctoring.delete_old_proctoring_data'
        entry = app.conf.beat_schedule['delete-old-proctoring-data']
        self.assertEqual(entry['task'], name)
        self.assertEqual(app.tasks[name], delete_old_proctoring_data)
        self.assertEqual(len(entry['schedule'].hour), 1)
        self.assertEqual(len(entry['schedule'].minute), 1)
