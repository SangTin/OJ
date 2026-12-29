import time
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from judge.judgeapi import CustomRunRejected
from judge.models import Language
from judge.models.runtime import CustomTestHistory
from judge.models.tests.util import create_problem, create_user
from judge.views.run_code import RUN_JOB_LOCK_KEY, store_custom_run_result


class RunCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('runner')
        cls.other = create_user('other')
        cls.lang = Language.objects.create(key='TEST', name='Test', extension='txt')
        cls.problem = create_problem('task', is_public=True, allowed_languages=['TEST'])
        create_problem('hidden', is_public=False, allowed_languages=['TEST'])
        cls.url = reverse('problem_run_code', args=['task'])

    def setUp(self):
        cache.clear()
        self.client.force_login(self.user)
        self.sent = []
        self.judge_up = True
        self.judge_busy = False
        for target, value in (('custom_run_request', self.send), ('get_sample_data', lambda problem: self.samples)):
            patcher = patch('judge.views.run_code.' + target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.samples = []

    def send(self, source, language, stdin, expected):
        if not self.judge_up:
            return None
        if self.judge_busy:
            raise CustomRunRejected()
        self.sent.append((source, language, stdin, expected))
        return 'run%d' % len(self.sent)

    def finish(self, status='AC', **extra):
        result = {'status': status, 'stdout': 'out', 'stderr': '', 'compile_output': '', 'time': 0.1, 'memory': 64,
                  'exit_code': None}
        store_custom_run_result('run%d' % len(self.sent), dict(result, **extra))

    def start(self, **data):
        return self.client.post(self.url, dict({'source': 'code', 'language': self.lang.id}, **data))

    def poll(self, response):
        return self.client.get(response.json()['poll'])


class RunCodeTests(RunCase):
    def test_start_answers_before_the_judge_finishes(self):
        response = self.start(mode='custom', input='5')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['poll'], reverse('run_code_result', args=[response.json()['job']]))
        self.assertEqual(self.sent, [('code', self.lang, '5', None)])
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(self.poll(response).json(), {'pending': True})

    def test_result_is_delivered_once(self):
        response = self.start(mode='custom')
        self.finish()
        result, = self.poll(response).json()['results']
        self.assertEqual(result['status'], {'id': 3, 'description': 'Accepted'})
        self.assertEqual((result['stdout'], result['exit_code'], result['time'], result['memory']), ('out', 0, 0.1, 64))
        self.assertNotIn('input', result)
        self.assertEqual(self.poll(response).status_code, 404)

    def test_failures_are_explained(self):
        cases = (
            ({'status': 'RTE', 'stderr': 'ZeroDivisionError'}, 12, 1, 'ZeroDivisionError'),
            ({'status': 'RTE', 'stderr': 'boom', 'exit_code': 3}, 12, 3, 'boom'),
            ({'status': 'CE', 'compile_output': '\x1b[01m\x1b[Kerror\x1b[m\x1b[K: bad'}, 6, 1, 'error: bad'),
            ({'status': 'TLE'}, 5, 1, ''),
            ({'status': 'MLE'}, 15, 1, ''),
            ({'status': 'OLE'}, 16, 1, ''),
            ({'status': 'IE', 'error': 'Judge disconnected while running'}, 13, 1, ''),
            ({'status': 'unknown'}, 13, 1, ''),
        )
        for extra, status, exit_code, shown in cases:
            with self.subTest(extra=extra):
                response = self.start(mode='custom')
                self.finish(**extra)
                result, = self.poll(response).json()['results']
                self.assertEqual((result['status']['id'], result['exit_code'], result['compile_output']),
                                 (status, exit_code, shown))

    def test_each_limit_is_named(self):
        for status, name in (('TLE', 'Time'), ('MLE', 'Memory'), ('OLE', 'Output')):
            with self.subTest(status=status):
                response = self.start(mode='custom')
                self.finish(status)
                result, = self.poll(response).json()['results']
                self.assertEqual(result['status']['description'], name + ' Limit Exceeded')

    def test_samples_run_one_at_a_time_in_order(self):
        self.samples = [{'order': 1, 'input': '1 2', 'output': 'three'}, {'order': 2, 'input': '4 5', 'output': 'nine'}]
        response = self.start(mode='sample')
        self.assertEqual(self.sent, [('code', self.lang, '1 2', 'three')])
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(len(self.sent), 1)
        self.finish('WA')
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(self.sent[1:], [('code', self.lang, '4 5', 'nine')])
        self.finish()
        body = self.poll(response)
        first, second = body.json()['results']
        self.assertEqual((first['input'], first['status']['id']), ('1 2', 4))
        self.assertEqual((second['input'], second['status']['id']), ('4 5', 3))
        self.assertNotContains(body, 'three')
        self.assertNotContains(body, 'nine')

    def test_custom_input_is_the_default_mode(self):
        self.samples = [{'order': 1, 'input': '1', 'output': '1'}]
        self.start()
        self.assertEqual(self.sent, [('code', self.lang, '', None)])

    def test_problem_without_samples(self):
        response = self.start(mode='sample')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'results': [], 'no_samples': True})
        self.assertEqual(self.sent, [])

    def test_two_polls_at_once_send_the_next_sample_once(self):
        self.samples = [{'order': 1, 'input': '1', 'output': '1'}, {'order': 2, 'input': '2', 'output': '2'}]
        response = self.start(mode='sample')
        self.finish()
        cache.add(RUN_JOB_LOCK_KEY % response.json()['job'], 1)
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(len(self.sent), 1)
        cache.delete(RUN_JOB_LOCK_KEY % response.json()['job'])
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(len(self.sent), 2)

    def test_results_belong_to_whoever_started_the_run(self):
        response = self.start(mode='custom')
        self.finish()
        self.client.force_login(self.other)
        self.assertEqual(self.poll(response).status_code, 404)
        self.client.logout()
        self.assertEqual(self.poll(response).status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(len(self.poll(response).json()['results']), 1)

    def test_unknown_job(self):
        self.assertEqual(self.client.get(reverse('run_code_result', args=['0' * 32])).status_code, 404)

    def test_judge_unavailable(self):
        self.judge_up = False
        response = self.start(mode='custom')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {'error': 'Execution failed. Please try again.'})

    def test_judge_lost_between_samples(self):
        self.samples = [{'order': 1, 'input': '1', 'output': '1'}, {'order': 2, 'input': '2', 'output': '2'}]
        response = self.start(mode='sample')
        self.finish()
        self.judge_up = False
        self.assertEqual(self.poll(response).status_code, 500)
        self.assertEqual(self.poll(response).status_code, 404)

    def test_run_waits_while_the_judge_is_grading(self):
        self.judge_busy = True
        response = self.start(mode='custom', input='5')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(self.sent, [])
        self.judge_busy = False
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(self.sent, [('code', self.lang, '5', None)])
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(len(self.sent), 1)
        self.finish()
        self.assertEqual(len(self.poll(response).json()['results']), 1)

    def test_submission_between_samples_does_not_lose_the_run(self):
        self.samples = [{'order': 1, 'input': '1', 'output': '1'}, {'order': 2, 'input': '2', 'output': '2'}]
        response = self.start(mode='sample')
        self.finish()
        self.judge_busy = True
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.judge_busy = False
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.finish('WA')
        results = self.poll(response).json()['results']
        self.assertEqual([(r['input'], r['status']['id']) for r in results], [('1', 3), ('2', 4)])

    def test_waiting_for_a_busy_judge_ends_with_an_explanation(self):
        self.judge_busy = True
        response = self.start(mode='custom')
        with patch('judge.views.run_code.time.time', return_value=time.time() + 29):
            self.assertEqual(self.poll(response).json(), {'pending': True})
        with patch('judge.views.run_code.time.time', return_value=time.time() + 31):
            failed = self.poll(response)
        self.assertEqual(failed.status_code, 503)
        self.assertIn('busy', failed.json()['error'])
        self.assertEqual(self.poll(response).status_code, 404)

    def test_run_that_never_finishes_is_given_up(self):
        response = self.start(mode='custom')
        with patch('judge.views.run_code.time.time', return_value=time.time() + 29):
            self.assertEqual(self.poll(response).json(), {'pending': True})
        with patch('judge.views.run_code.time.time', return_value=time.time() + 31):
            failed = self.poll(response)
        self.assertEqual(failed.status_code, 500)
        self.assertEqual(failed.json(), {'error': 'Execution failed. Please try again.'})
        self.assertEqual(self.poll(response).status_code, 404)

    @override_settings(RUN_CODE_MAX_REQUESTS=2)
    def test_starts_are_limited_and_polls_are_not(self):
        first = self.start(mode='custom')
        self.assertEqual(self.start(mode='custom').status_code, 202)
        limited = self.start(mode='custom')
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(len(self.sent), 2)
        for _ in range(5):
            self.assertEqual(self.poll(first).json(), {'pending': True})
        self.client.force_login(self.other)
        self.assertEqual(self.start(mode='custom').status_code, 202)

    def test_bad_requests(self):
        for data, status in (({'source': ''}, 400), ({'language': ''}, 400), ({'language': 999999}, 400)):
            with self.subTest(data=data):
                self.assertEqual(self.start(**data).status_code, status)
        self.assertEqual(self.client.post(reverse('problem_run_code', args=['missing'])).status_code, 404)
        self.assertEqual(self.client.post(reverse('problem_run_code', args=['hidden']),
                                          {'source': 'code', 'language': self.lang.id}).status_code, 403)
        self.assertEqual(self.sent, [])
        self.client.logout()
        self.assertEqual(self.start().status_code, 302)


class CustomTestPageTests(RunCase):
    def start(self, **data):
        return self.client.post(reverse('custom_test_run'),
                                dict({'source': 'code', 'language': self.lang.id, 'input': '7'}, **data))

    def test_run_and_remember_the_code(self):
        response = self.start()
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.sent, [('code', self.lang, '7', None)])
        self.assertEqual(self.poll(response).json(), {'pending': True})
        self.finish()
        result, = self.poll(response).json()['results']
        self.assertEqual((result['status']['id'], result['stdout']), (3, 'out'))
        history = CustomTestHistory.objects.get(user=self.user)
        self.assertEqual((history.code, history.input_data, history.language), ('code', '7', self.lang))

    def test_missing_code(self):
        response = self.start(source='')
        self.assertEqual(response.status_code, 400)
        self.assertIn('source', response.json()['errors'])
        self.assertEqual(self.sent, [])

    def test_judge_unavailable(self):
        self.judge_up = False
        self.assertEqual(self.start().status_code, 500)

    @override_settings(RUN_CODE_MAX_REQUESTS=1)
    def test_limit_is_shared_with_the_problem_page(self):
        self.assertEqual(self.start().status_code, 202)
        self.assertEqual(self.start().status_code, 429)
        self.assertEqual(self.client.post(reverse('problem_run_code', args=['task']),
                                          {'source': 'code', 'language': self.lang.id}).status_code, 429)
