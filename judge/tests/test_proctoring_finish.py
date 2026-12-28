from datetime import timedelta
from unittest.mock import patch

from django.test import Client, override_settings
from django.urls import reverse

from judge.models import Contest, Submission
from judge.models.tests.util import create_contest, create_user
from judge.tests.test_proctoring_sync import ExamCase
from judge.views.proctoring_monitor import monitor_data


@override_settings(DMOJ_SUBMISSION_LIMIT=20)
class FinishTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.finish = reverse('contest_proctor_finish', args=['exam'])
        self.view = reverse('contest_view', args=['exam'])
        self.join = reverse('contest_join', args=['exam'])
        self.leave = reverse('contest_leave', args=['exam'])
        self.reopen = reverse('contest_proctor_reopen', args=['exam', self.part.pk])
        self.teacher = Client()
        teacher = create_user('teacher', user_permissions=['edit_own_contest'])
        self.contest.authors.add(teacher.profile)
        self.teacher.force_login(teacher)

    def buttons(self, label, leave=False):
        for path in (self.view, reverse('contest_list')):
            page = self.client.get(path)
            self.assertContains(page, label)
            self.assertEqual(self.leave in page.content.decode(), leave)
            self.assertEqual(self.join in page.content.decode(), label == 'Join')

    def test_buttons_and_lock(self):
        self.buttons('Enter exam room', True)
        self.assertRedirects(self.client.post(self.leave), self.view)
        self.buttons('Join')
        self.assertRedirects(self.client.post(self.join), self.start)
        self.open_exam()
        self.buttons('Back to the exam room')
        create_contest('other', is_visible=True)
        other = reverse('contest_join', args=['other'])
        self.assertNotContains(self.client.get(reverse('contest_list')), other)
        for path in (self.leave, other):
            self.assertContains(self.client.post(path), 'Back to the exam room', status_code=403)
            self.profile.refresh_from_db()
            self.assertEqual(self.profile.current_contest_id, self.part.pk)
        self.assertRedirects(self.client.post(self.join), reverse('contest_workspace', args=['exam']))
        self.client.post(self.finish)
        self.buttons('Finished at')

    def test_switch_off(self):
        self.open_exam()
        self.contest.proctor_overrides.create(user=self.profile, feature='enabled', enabled=False)
        self.assertRedirects(self.client.post(self.leave), self.view)

    def test_finish(self):
        self.open_exam()
        self.sync(events=[self.event()])
        other = Client()
        other.force_login(self.user)
        self.assertEqual(other.post(self.finish).status_code, 403)
        result = self.client.post(self.finish).json()
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['url'], self.view)
        self.assertEqual(self.client.post(self.finish).json(), result)
        self.assertEqual(self.session.events.filter(kind='finish').count(), 1)
        self.assertIsNotNone(self.session.events.get(kind='leave').ended_at)
        self.assertEqual(self.sync(batches=[self.batch()]).json(), {'status': 'ended'})
        self.assertFalse(self.session.drafts.exists())
        self.assertEqual(self.client.post(self.submit).status_code, 409)
        self.assertEqual(self.client.post(self.join).status_code, 403)
        self.contest.testers.add(self.profile)
        self.assertEqual(self.client.post(self.join).status_code, 403)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.current_contest_id)
        row = monitor_data(self.contest)['rows'][0]
        self.assertEqual(row['status'], 'finished')
        self.assertTrue(row['since'])
        detail = reverse('contest_proctor_detail', args=['exam', self.part.pk])
        self.assertContains(self.teacher.get(detail), self.reopen)
        Contest.objects.update(end_time=self.now - timedelta(seconds=1))
        self.assertEqual(self.teacher.post(self.reopen).status_code, 404)
        self.assertRedirects(self.client.post(self.join), self.view, fetch_redirect_response=False)
        self.profile.refresh_from_db()
        self.assertGreater(self.profile.current_contest.virtual, 0)

    def test_reopen(self):
        self.open_exam()
        self.assertEqual(self.teacher.post(self.reopen).status_code, 404)
        self.client.post(self.finish)
        self.assertEqual(self.client.post(self.reopen).status_code, 404)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.teacher.post(self.reopen).status_code, 302)
        self.session.refresh_from_db()
        self.assertIsNone(self.session.finished_at)
        self.assertIsNone(self.session.workspace_seen)
        self.assertIsNone(self.session.last_seen)
        self.assertEqual(self.session.events.get(kind='reopen').data, {'by': 'teacher'})
        self.assertEqual(self.profile.notifications.get().data, {'contest': self.contest.pk})
        Contest.objects.update(proctor_require_code=True)
        self.assertRedirects(self.client.post(self.join), self.start)
        self.assertContains(self.client.get(self.start), 'name="code"')

    def row(self, text):
        self.session.drafts.update_or_create(problem=self.problem, defaults={'text': text})
        return self.client.get(self.finish).json()['rows'][0]

    @patch.object(Submission, 'judge')
    def test_summary(self, judge):
        self.open_exam()
        self.lang.template = 'a\r\nb'
        self.lang.save()
        for text in ('', '  ', ' a\nb\n'):
            self.assertFalse(self.row(text)['unsubmitted'])
        self.assertTrue(self.row('x\ny')['unsubmitted'])
        self.assertEqual(self.client.post(self.submit, {'source': 'x\ny', 'language': self.lang.pk}).status_code, 200)
        self.assertFalse(self.row(' x\r\ny ')['unsubmitted'])
        self.assertTrue(self.row('changed')['unsubmitted'])
        self.client.post(self.finish)
        self.part.submissions.update(points=70)
        Submission.objects.update(status='D', result='AC')
        self.part.recompute_results()
        self.part.refresh_from_db()
        self.assertEqual(self.part.score, 70)
        self.assertEqual(Submission.objects.count(), 1)
