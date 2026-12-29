from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from judge.bridge.judge_handler import JudgeHandler
from judge.bridge.judge_list import JudgeList
from judge.forms import ProblemSubmitForm
from judge.models import Judge, Language
from judge.models.runtime import RuntimeVersion
from judge.models.tests.util import create_problem, create_user


class JudgeRolesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = create_user('admin', is_staff=True, is_superuser=True)
        cls.lang = Language.objects.create(key='TEST', name='Test', extension='txt')
        cls.problem = create_problem('task', is_public=True, allowed_languages=['TEST'])
        cls.judge = Judge.objects.create(name='judge', auth_key='key', online=True,
                                         storages=[cls.problem.effective_storage])
        cls.judge.runtimes.add(cls.lang)

    def save(self, **roles):
        self.client.force_login(self.admin)
        data = dict(name='judge', auth_key='key', tier=1, description='')
        data.update({key: 'on' for key, value in roles.items() if value})
        with patch('judge.judgeapi.judge_request') as request, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('admin:judge_judge_change', args=[self.judge.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.judge.refresh_from_db()
        return request

    def test_judges_do_both_by_default(self):
        self.assertTrue(self.judge.grades_submissions)
        self.assertTrue(self.judge.runs_code)

    def test_admin_switches_reach_the_bridge(self):
        request = self.save(grades_submissions=False, runs_code=True)
        self.assertFalse(self.judge.grades_submissions)
        request.assert_called_once_with({'name': 'judge-roles', 'judge-id': 'judge', 'grades-submissions': False,
                                         'runs-code': True}, reply=False)

    def test_unchanged_switches_are_not_sent(self):
        self.save(grades_submissions=True, runs_code=True).assert_not_called()

    def test_offline_judge_is_only_saved(self):
        Judge.objects.update(online=False)
        self.save(grades_submissions=True, runs_code=False).assert_not_called()
        self.assertFalse(self.judge.runs_code)

    def test_languages_come_from_judges_that_grade(self):
        self.assertEqual(list(self.problem.usable_languages), [self.lang])
        self.assertIn(self.lang, ProblemSubmitForm().fields['language'].queryset)
        Judge.objects.update(grades_submissions=False)
        self.assertFalse(self.problem.usable_languages.exists())
        self.assertNotIn(self.lang, ProblemSubmitForm().fields['language'].queryset)

    def test_connecting_judge_gets_its_switches(self):
        Judge.objects.update(grades_submissions=False, runs_code=False)
        handler = JudgeHandler.__new__(JudgeHandler)
        handler.client_address = ('127.0.0.1', 1)
        self.assertTrue(handler._authenticate('judge', 'key'))
        self.assertFalse(handler.grades_submissions)
        self.assertFalse(handler.runs_code)


class JudgeOnlineTests(TestCase):
    def setUp(self):
        self.judge = Judge.objects.create(name='judge', auth_key='key', online=True)
        language = Language.objects.create(key='TEST', name='Test', extension='txt')
        RuntimeVersion.objects.create(judge=self.judge, language=language, name='test', version='1', priority=0)
        self.judges = JudgeList()
        self.old, self.new = self.connection(), self.connection()

    def connection(self):
        handler = JudgeHandler.__new__(JudgeHandler)
        handler.name, handler.judge, handler.judges = 'judge', self.judge, self.judges
        return handler

    def state(self):
        self.judge.refresh_from_db()
        return self.judge.online, RuntimeVersion.objects.filter(judge=self.judge).count()

    def test_old_connection_ending_late_leaves_the_judge_online(self):
        self.judges.judges.add(self.new)
        self.old._disconnected()
        self.assertEqual(self.state(), (True, 1))

    def test_last_connection_ending_takes_the_judge_offline(self):
        self.old._disconnected()
        self.assertEqual(self.state(), (False, 0))
