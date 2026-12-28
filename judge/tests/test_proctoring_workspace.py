import json
import re
from datetime import timedelta
from pathlib import Path

from django.test import Client
from django.urls import reverse

from judge.models import Contest, ContestParticipation, Judge, Language, LanguageLimit, ProblemData, RuntimeVersion, \
    Submission
from judge.models.tests.util import create_contest, create_contest_problem, create_problem, create_user
from judge.tests.test_proctoring_sync import ExamCase
from judge.utils.proctoring import apply_ops


class WorkspaceTests(ExamCase):
    def setUp(self):
        super().setUp()
        self.room = reverse('contest_workspace', args=['exam'])
        self.view = reverse('contest_view', args=['exam'])

    def data(self):
        response = self.client.get(self.room)
        self.assertEqual(response.status_code, 200)
        match = re.search(r'<script type="application/json" id="room-data">(.*?)</script>',
                          response.content.decode(), re.S)
        self.assertNotRegex(match[1], '[<>&]')
        return json.loads(match[1])

    def test_entry(self):
        self.assertRedirects(self.client.get(self.room), self.start)
        self.assertRedirects(self.client.post(self.start), self.room)
        self.assertContains(self.client.get(self.start), self.room)
        self.assertEqual(self.client.post(self.room).status_code, 405)
        other = Client()
        other.force_login(self.user)
        self.assertRedirects(other.get(self.room), self.start)
        self.assertRedirects(other.post(self.start), self.room)
        self.assertRedirects(self.client.get(self.room), self.start)

    def protect(self):
        self.problem.description = 'SECRET-STATEMENT'
        self.problem.save(update_fields=['description'])
        Contest.objects.update(proctor_protect_statement=True)
        return reverse('contest_proctor_statements', args=['exam'])

    def test_plain_statement(self):
        self.protect()
        Contest.objects.update(proctor_protect_statement=False)
        self.open_exam()
        self.assertIsNone(self.data()['statements_url'])
        self.assertContains(self.client.get(self.room), 'SECRET-STATEMENT', count=1)

    def test_protected_statement(self):
        url = self.protect()
        self.assertEqual(self.client.post(url).status_code, 403)
        self.open_exam()
        self.assertEqual(self.data()['statements_url'], url)
        self.assertTrue(self.data()['devtools_url'].endswith('proctor/devtools.js'))
        self.assertNotContains(self.client.get(self.room), 'SECRET-STATEMENT')
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url)
        self.assertEqual(list(response.json()), ['task'])
        self.assertIn('SECRET-STATEMENT', response.json()['task'])
        other = Client()
        self.assertEqual(other.post(url).status_code, 302)
        other.force_login(self.user)
        self.assertEqual(other.post(url).status_code, 403)
        self.assertRedirects(self.client.get(reverse('problem_raw', args=['task'])), self.room)
        self.client.post(reverse('contest_proctor_finish', args=['exam']))
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_protection_for_one_student(self):
        self.protect()
        Contest.objects.update(proctor_protect_statement=False)
        self.contest.proctor_overrides.create(user=self.profile, feature='protect_statement', enabled=True)
        self.open_exam()
        self.assertNotContains(self.client.get(self.room), 'SECRET-STATEMENT')

    def check_outside(self, key='exam'):
        for name in ('contest_workspace', 'contest_proctor_start'):
            self.assertRedirects(self.client.get(reverse(name, args=[key])), reverse('contest_view', args=[key]))
        self.assertNotContains(self.client.get(reverse('contest_view', args=[key])), 'Enter exam room')

    def test_ended(self):
        self.open_exam()
        Contest.objects.update(end_time=self.now - timedelta(minutes=1))
        self.check_outside()

    def test_spectator(self):
        ContestParticipation.objects.update(virtual=ContestParticipation.SPECTATE)
        self.check_outside()

    def test_other_contest(self):
        self.open_exam()
        create_contest('other', is_visible=True, proctor_enabled=True)
        self.check_outside('other')

    def test_normal_pages(self):
        self.assertContains(self.client.get(self.view), self.room)
        Contest.objects.update(proctor_enabled=False)
        self.check_outside()
        self.assertContains(self.client.get(reverse('contest_all_problems', args=['exam'])), self.problem.name)
        for name in ('problem_detail', 'problem_submit'):
            page = self.client.get(reverse(name, args=['task']))
            for element in ('run-custom-input-area', 'run-code-output', 'run-test-tabs', 'run-stdout-display'):
                self.assertContains(page, 'id="%s"' % element, count=1)

    def test_limits(self):
        self.open_exam()
        self.contest.contest_problems.update(points=37, partial=True)
        ProblemData.objects.update_or_create(problem=self.problem, defaults={
            'grader_args': json.dumps(dict(io_method='file', io_input_file='task.in', io_output_file='task.out')),
        })
        LanguageLimit.objects.create(problem=self.problem, language=self.lang, time_limit=3, memory_limit=131072)
        self.problem.partial = False
        self.problem.save(update_fields=['partial'])
        room = self.client.get(self.room)
        self.assertContains(room, '<span class="pi-value">37 (partial)</span>', html=True)
        Contest.objects.update(proctor_enabled=False)
        ordinary = self.client.get(reverse('problem_detail', args=['task']))
        for page in (room, ordinary):
            self.assertContains(page, '<i>task.in</i>')
            self.assertContains(page, '<i>task.out</i>')
            self.assertContains(page, 'Memory limit:')
            self.assertContains(page, 'Time limit:')
            self.assertContains(page, '<span class="lang-tl">3.0s</span>')

    def test_language_versions(self):
        self.open_exam()
        judge = Judge.objects.get()
        for version in ('3.11', '3.9'):
            RuntimeVersion.objects.create(judge=judge, language=self.lang, name='Interpreter', version=version)
        language = self.data()['problems'][0]['languages'][0]
        self.assertEqual(language['info'], 'Interpreter 3.9 - 3.11')

    def test_default_language(self):
        self.open_exam()
        self.assertEqual(self.data()['problems'][0]['language'], self.lang.pk)
        other = Language.objects.create(key='SECOND', name='Second', extension='txt')
        Judge.objects.get().runtimes.add(other)
        self.problem.allowed_languages.add(other)
        self.profile.language = other
        self.profile.save(update_fields=['language'])
        self.assertEqual(self.data()['problems'][0]['language'], other.pk)
        self.session.drafts.create(problem=self.problem, language=self.lang)
        self.assertEqual(self.data()['problems'][0]['language'], self.lang.pk)
        self.problem.allowed_languages.remove(self.lang)
        self.assertEqual(self.data()['problems'][0]['language'], other.pk)

    def test_content(self):
        self.open_exam()
        self.profile.user_script = 'window.userScriptMarker = true;'
        self.profile.save(update_fields=['user_script'])
        self.problem.name = '</script><b>&'
        self.problem.save(update_fields=['name'])
        self.lang.info = 'Version 4'
        self.lang.template = 'template'
        self.lang.save(update_fields=['template', 'info'])
        file = Language.objects.create(key='FILE', name='File', extension='bin', file_only=True)
        Judge.objects.get().runtimes.add(file)
        self.problem.allowed_languages.add(file)
        second = create_problem('other', allowed_languages=['FILE'])
        create_contest_problem(self.contest, second, order=0, points=42)
        text = 'print("</script>&")'
        self.session.drafts.create(problem=self.problem, text=text, language=self.lang, version=3)
        for ui in ('classic', 'modern'):
            self.client.cookies['vnoj_ui_version'] = ui
            page = self.client.get(self.room)
            self.assertNotContains(page, 'userScriptMarker')
            self.assertContains(page, 'This problem cannot be solved in the exam room.')
            self.assertContains(page, '/ace.js')
            self.assertContains(page, 'href="#task" id="tab-task"')
            self.assertContains(page, 'id="problem_submit" class="form-area"')
            self.assertContains(page, 'id="custom-input-toggle"')
            self.assertContains(page, 'id="id_language"')
            self.assertNotContains(page, 'id="file_select"')
            first, last = self.data()['problems']
            self.assertEqual((first['code'], first['points'], first['languages']), ('other', 42, []))
            self.assertEqual((last['label'], last['points']), (self.contest.get_label_for_problem(1), 100))
            self.assertEqual(last['name'], self.problem.name)
            self.assertEqual(last['draft'], dict(text=text, version=3, language=self.lang.pk))
            self.assertEqual(last['language'], self.lang.pk)
            self.assertEqual(last['languages'], [dict(id=self.lang.pk, name='Test', ace=self.lang.ace,
                                                      template='template', info='Version 4')])

    def submission(self, user, inside=True):
        sub = Submission.objects.create(problem=self.problem, user=user, language=self.lang,
                                        contest_object=self.contest)
        if inside:
            self.part.submissions.create(problem=self.contest.contest_problems.get(), submission=sub)
        return sub

    def result(self, sub):
        return self.client.get(reverse('contest_proctor_result', args=['exam', sub.pk]))

    def test_result_access(self):
        own = self.submission(self.profile)
        self.assertEqual(self.result(own).status_code, 403)
        self.assertEqual(self.result(own).json(), {'error': 'session'})
        self.open_exam()
        self.assertEqual(self.result(self.submission(create_user('other').profile)).status_code, 404)
        self.assertEqual(self.result(self.submission(self.profile, False)).status_code, 404)

    def test_result(self):
        self.open_exam()
        self.contest.contest_problems.update(max_submissions=3)
        self.submission(self.profile)
        sub = self.submission(self.profile)
        problem = self.data()['problems'][0]
        self.assertEqual(problem['latest'], sub.pk)
        self.assertEqual(problem['submissions_left'], 1)
        queued = self.result(sub).json()
        self.assertFalse(queued['graded'])
        self.assertIn('waiting', queued['html'])
        self.assertEqual(queued['state'], 'attempted')
        Submission.objects.filter(pk=sub.pk).update(status='D', result='AC', points=100)
        graded = self.result(sub).json()
        self.assertTrue(graded['graded'])
        self.assertEqual(graded['state'], 'solved')
        self.assertEqual(graded['submissions_left'], 1)
        self.assertNotEqual(graded['html'], queued['html'])
        Submission.objects.filter(pk=sub.pk).update(status='IE', result='IE')
        self.assertEqual(self.result(sub).json()['submissions_left'], 2)

    def test_mismatch(self):
        self.open_exam()
        response = self.client.post(self.submit, {'source': 'changed', 'language': self.lang.pk})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['code'], 'draft')

    def test_shared_operations(self):
        fixture = Path(__file__).resolve().parents[2] / 'scripts/tests/proctor-ops.json'
        for case in json.loads(fixture.read_text(encoding='utf8')):
            self.assertEqual(apply_ops(case['base'], case['ops'])[0], case['expected'])
