from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import resolve, reverse

from judge.mcp import get_problem
from judge.middleware import ContestMiddleware
from judge.models import Contest, ContestParticipation, ProctorSession, Submission
from judge.models.tests.util import create_contest_participation, create_user
from judge.tests.test_proctoring_sync import ExamCase


@override_settings(DMOJ_SUBMISSION_LIMIT=20)
class GateTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.detail = reverse('problem_detail', args=['task'])
        self.normal = reverse('problem_submit', args=['task'])
        self.run = reverse('problem_run_code', args=['task'])
        self.pdf = reverse('problem_pdf', args=['task'])
        self.data = {'source': ' x\r\ny\r\n', 'language': self.lang.pk}
        judge = patch.object(Submission, 'judge')
        judge.start()
        self.addCleanup(judge.stop)

    def draft(self):
        self.session.drafts.create(problem=self.problem, text='x\ny\n')

    def test_accept(self):
        self.open_exam()
        self.draft()
        result = self.client.post(self.submit, self.data)
        self.assertEqual(result.status_code, 200)
        submission = Submission.objects.get(pk=result.json()['submission_id'])
        resubmit = reverse('problem_submit', args=['task', submission.pk])
        for url in (self.detail, self.normal, resubmit):
            response = self.client.post(url, self.data)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.url, reverse('submission_status', args=[Submission.objects.latest('id').pk]))
        self.assertEqual(Submission.objects.count(), 4)

    def rejected(self, urls, data):
        count = Submission.objects.count()
        for url in urls:
            with self.subTest(url=url):
                response = self.client.post(url, data)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(Submission.objects.count(), count)

    def test_rejections(self):
        urls = [self.submit, self.detail, self.normal]
        self.rejected(urls, self.data)
        self.open_exam()
        self.rejected(urls, self.data)
        self.draft()
        self.rejected(urls, dict(self.data, source='different'))
        for url in urls:
            upload = SimpleUploadedFile('task.txt', b'x\ny')
            self.rejected([url], dict(self.data, source='', submission_file=upload))
        token = self.profile.generate_api_token()
        for url in urls:
            response = self.client.post(url, self.data, HTTP_AUTHORIZATION='Bearer ' + token)
            self.assertEqual(response.status_code, 403)
        self.assertFalse(Submission.objects.exists())

    def test_resubmit_rejected(self):
        self.open_exam()
        self.draft()
        pk = self.client.post(self.submit, self.data).json()['submission_id']
        url = reverse('problem_submit', args=['task', pk])
        self.rejected([url], dict(self.data, source='changed'))
        self.session.drafts.all().delete()
        self.rejected([url], self.data)

    def test_unlimited_absences(self):
        self.open_exam()
        self.draft()
        self.assertEqual(self.sync(events=[self.event(str(i), end=0) for i in range(100)]).status_code, 200)
        self.assertEqual(self.client.post(self.submit, self.data).status_code, 200)
        self.assertEqual(Submission.objects.count(), 1)

    def test_override(self):
        self.contest.proctor_overrides.create(user=self.profile, feature='enabled', enabled=False)
        self.assertEqual(self.client.post(self.normal, self.data).status_code, 302)
        other = create_user('other')
        other.profile.current_contest = create_contest_participation(self.contest, other.profile)
        other.profile.save()
        self.client.force_login(other)
        self.rejected([self.normal], self.data)
        self.assertEqual(Submission.objects.get().user, self.profile)

    def test_room(self):
        for url in (self.detail, self.normal, self.pdf, reverse('problem_raw', args=['task']),
                    reverse('problem_list'), reverse('contest_all_problems', args=['exam'])):
            self.assertRedirects(self.client.get(url), self.start, fetch_redirect_response=False)
        self.assertEqual(self.client.post(self.run).status_code, 403)
        self.assertContains(self.client.get(self.start), 'Start')
        self.open_exam()
        self.assertContains(self.client.get(self.start), 'open in this browser')
        self.assertRedirects(self.client.get(self.detail), reverse('contest_workspace', args=['exam']))
        self.assertNotEqual(self.client.get(self.pdf).status_code, 302)
        self.assertNotEqual(self.client.post(self.run).status_code, 403)
        # The exam room polls for run results: a redirect here would leave every run waiting forever.
        self.assertEqual(self.client.get(reverse('run_code_result', args=['0' * 32])).status_code, 404)
        other = Client()
        other.force_login(self.user)
        other.post(self.start)
        self.assertEqual(self.client.post(self.run).status_code, 403)
        self.assertRedirects(self.client.get(self.pdf), self.start, fetch_redirect_response=False)

    def test_ungated(self):
        for value in (ContestParticipation.SPECTATE, 1, ContestParticipation.LIVE):
            if value == ContestParticipation.LIVE:
                Contest.objects.update(proctor_enabled=False)
            ContestParticipation.objects.update(virtual=value)
            self.assertNotEqual(self.client.get(self.detail).get('Location'), self.start)
            self.assertEqual(self.client.post(self.normal, self.data).status_code, 302)
        self.assertEqual(Submission.objects.count(), 3)
        self.client.logout()
        self.assertNotEqual(self.client.get(self.detail).get('Location'), self.start)

    def test_mcp(self):
        with self.assertRaises(PermissionDenied):
            get_problem(self.user, {'code': 'task'})
        Contest.objects.update(proctor_enabled=False)
        self.user.refresh_from_db()
        self.assertEqual(get_problem(self.user, {'code': 'task'})['code'], 'task')

    def test_join(self):
        join = reverse('contest_join', args=['exam'])
        for enabled, target in [(True, self.start), (False, reverse('contest_view', args=['exam']))]:
            self.profile.remove_contest()
            Contest.objects.update(proctor_enabled=enabled)
            self.assertRedirects(self.client.post(join), target, fetch_redirect_response=False)

    def test_impersonation(self):
        self.client.force_login(create_user('admin', is_superuser=True, is_staff=True))
        session = self.client.session
        session['_impersonate'] = self.user.pk
        session.save()
        self.assertEqual(self.client.post(self.start).status_code, 403)
        self.assertFalse(ProctorSession.objects.exists())

    def test_unrelated_view(self):
        request = self.client.get(self.start).wsgi_request
        request.resolver_match = resolve(reverse('contest_view', args=['exam']))
        with self.assertNumQueries(0):
            self.assertIsNone(ContestMiddleware(None).process_view(request, None, (), {}))

    @override_settings(DMOJ_SUBMISSION_LIMIT=0)
    def test_limit_responses(self):
        self.open_exam()
        self.draft()
        response = self.client.post(self.normal, self.data)
        self.assertContains(response, '<h1>You submitted too many submissions.</h1>', status_code=429)
        response = self.client.post(self.submit, self.data)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json(), {'error': 'You submitted too many submissions.'})
        self.assertFalse(Submission.objects.exists())

    def test_submit_scope(self):
        self.open_exam()
        self.assertEqual(self.client.post(self.submit, {}).status_code, 400)
        wrong = reverse('contest_proctor_submit', args=['different', 'task'])
        self.assertEqual(self.client.post(wrong, self.data).status_code, 404)
        self.profile.remove_contest()
        response = self.client.post(self.submit, self.data)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json(), {'error': 'ended'})
        self.assertFalse(Submission.objects.exists())

    def test_ban_and_date(self):
        from django.template.defaultfilters import date
        from django.utils import timezone

        self.profile.timezone = 'Asia/Bangkok'
        self.profile.save(update_fields=['timezone'])
        with timezone.override('Asia/Bangkok'):
            expected = date(timezone.localtime(self.part.end_time), 'F j, Y, G:i T')
            self.assertContains(self.client.get(self.start), expected)
        self.open_exam()
        self.draft()
        self.problem.banned_users.add(self.profile)
        self.assertEqual(self.client.post(self.normal, self.data).status_code, 200)
        self.assertEqual(self.client.post(self.submit, self.data).status_code, 403)
