import threading
import time
from unittest.mock import patch

from django.test import SimpleTestCase

from judge.bridge.judge_handler import JudgeHandler, SubmissionUnavailable
from judge.bridge.judge_list import JudgeList
from judge.judge_priority import DEFAULT_PRIORITY, REJUDGE_PRIORITY


class MockJudge:
    def __init__(self, name, vanished=()):
        self.name = name
        self.tier = 0
        self.load = 0
        self.is_disabled = False
        self.grades_submissions = True
        self.runs_code = True
        self.storages = {'storage'}
        self.executors = {'lang'}
        self.submissions = []
        self._working = False
        self._vanished = set(vanished)

    @property
    def working(self):
        return bool(self._working)

    def can_judge(self, storage, executor, judge_id=None):
        return self.grades_submissions and storage in self.storages and executor in self.executors and \
            ((not judge_id and not self.is_disabled) or self.name == judge_id)

    def get_current_submission(self):
        return self._working or None

    def submit(self, id, problem, language, source):
        if id in self._vanished:
            raise SubmissionUnavailable('submission %s vanished before it could be dispatched' % id)
        self._working = id
        self.submissions.append(id)

    def submit_custom_run(self, run_id, *args):
        self._working = run_id

    def disconnect(self, force=False):
        pass


class JudgeListVanishedSubmissionTestCase(SimpleTestCase):
    def setUp(self):
        self.judges = JudgeList()

    def submit(self, id):
        self.judges.judge(id, 'problem', 'storage', 'lang', 'source', None, DEFAULT_PRIORITY)

    def test_vanished_submission_is_dropped_without_blaming_the_judge(self):
        judge = MockJudge('judge', vanished={1})
        self.judges.register(judge)

        self.submit(1)

        self.assertEqual(judge.submissions, [])
        self.assertNotIn(1, self.judges.submission_map)
        self.assertNotIn(1, self.judges.node_map)
        self.assertIn(judge, self.judges.judges)

    def test_judge_is_still_usable_after_a_submission_vanishes(self):
        judge = MockJudge('judge', vanished={1})
        self.judges.register(judge)

        self.submit(1)
        self.submit(2)

        self.assertEqual(judge.submissions, [2])
        self.assertEqual(self.judges.submission_map[2], judge)

    def test_vanished_queued_submission_is_dropped(self):
        judge = MockJudge('judge', vanished={2})
        self.judges.register(judge)

        self.submit(1)
        self.submit(2)
        self.submit(3)
        self.assertEqual(sorted(self.judges.node_map), [2, 3])

        self.judges.on_judge_free(judge, 1)

        # The vanished submission is gone, and the judge moves on to the next queued one.
        self.assertNotIn(2, self.judges.node_map)
        self.assertNotIn(2, self.judges.submission_map)
        self.assertEqual(judge.submissions, [1, 3])
        self.assertEqual(self.judges.submission_map[3], judge)
        self.assertIn(judge, self.judges.judges)


class JudgeListCustomRunTestCase(SimpleTestCase):
    def setUp(self):
        self.judges = JudgeList()

    def register(self, *names):
        judges = [MockJudge(name) for name in names]
        for judge in judges:
            self.judges.register(judge)
        return judges

    def submit(self, id):
        self.judges.judge(id, 'problem', 'storage', 'lang', 'source', None, DEFAULT_PRIORITY)

    def run_code(self, run_id):
        return self.judges.custom_run(run_id, 'lang', 'source', '', None, 1, 1)

    def test_submission_queued_during_a_run_is_judged_when_the_run_ends(self):
        judge, = self.register('judge')
        self.assertTrue(self.run_code('run'))
        self.submit(1)
        self.submit(2)
        self.assertEqual(judge.submissions, [])

        self.judges.on_custom_run_free(judge, 'run')

        self.assertEqual(judge.submissions, [1])
        self.assertEqual(self.judges.submission_map, {1: judge})
        self.assertEqual(list(self.judges.node_map), [2])
        self.assertFalse(self.judges.custom_run_map)

        self.judges.on_judge_free(judge, 1)
        self.assertEqual(judge.submissions, [1, 2])

    def test_submission_queued_while_every_judge_runs_code(self):
        first, second = self.register('first', 'second')
        self.assertTrue(self.run_code('a'))
        self.assertTrue(self.run_code('b'))
        self.submit(1)

        self.judges.on_custom_run_free(second, self.run_of(second))

        self.assertEqual(second.submissions, [1])
        self.assertEqual(first.submissions, [])
        self.assertTrue(first.working)

    def run_of(self, judge):
        return next(run for run, owner in self.judges.custom_run_map.items() if owner is judge)

    def test_judge_is_free_again_after_a_run_with_an_empty_queue(self):
        judge, = self.register('judge')
        self.assertTrue(self.run_code('a'))
        self.assertFalse(self.run_code('b'))

        self.judges.on_custom_run_free(judge, 'a')

        self.assertFalse(judge.working)
        self.assertTrue(self.run_code('b'))

    def test_run_is_forgotten_when_its_judge_disconnects(self):
        judge, = self.register('judge')
        self.assertTrue(self.run_code('run'))
        self.submit(1)

        self.judges.remove(judge)

        self.assertFalse(self.judges.custom_run_map)
        self.assertEqual(list(self.judges.node_map), [1])
        replacement, = self.register('judge')
        self.assertEqual(replacement.submissions, [1])


class CustomRunEndTestCase(SimpleTestCase):
    def test_submission_arriving_as_a_run_ends_is_not_joined_by_another(self):
        judges = JudgeList()

        class Judge(MockJudge):
            _no_response_job = None
            _finish_custom_run = JudgeHandler._finish_custom_run

        judge = Judge('judge')
        judge.judges = judges
        judges.register(judge)

        def submit(id):
            judges.judge(id, 'problem', 'storage', 'lang', 'source', None, DEFAULT_PRIORITY)

        self.assertTrue(judges.custom_run('run', 'lang', 'source', '', None, 1, 1))
        submit(1)
        # The run ends while the list is locked by a thread that is handing out another submission.
        with judges.lock:
            ending = threading.Thread(target=judge._finish_custom_run, args=('run',))
            ending.start()
            time.sleep(0.1)
            submit(2)
        ending.join(5)

        self.assertEqual(judge.submissions, [1])
        self.assertEqual(judge._working, 1)
        self.assertEqual(list(judges.node_map), [2])


class JudgeReconnectTestCase(SimpleTestCase):
    def setUp(self):
        self.judges = JudgeList()
        self.old, self.new = MockJudge('judge'), MockJudge('judge')
        self.judges.register(self.old)

    def submit(self, id):
        self.judges.judge(id, 'problem', 'storage', 'lang', 'source', None, DEFAULT_PRIORITY)

    def test_previous_connection_is_closed_and_replaced(self):
        other = MockJudge('other')
        self.judges.register(other)
        with patch.object(self.old, 'disconnect') as closed, patch.object(other, 'disconnect') as untouched:
            self.judges.register(self.new)
        closed.assert_called_once_with(force=True)
        untouched.assert_not_called()
        self.assertEqual(self.judges.judges, {self.new, other})

    def test_previous_connection_that_is_already_dead(self):
        with patch.object(self.old, 'disconnect', side_effect=OSError):
            self.judges.register(self.new)
        self.assertEqual(self.judges.judges, {self.new})

    def test_submissions_go_to_the_new_connection(self):
        self.submit(1)
        self.judges.register(self.new)
        self.submit(2)
        # The thread of the previous connection notices only now.
        self.judges.remove(self.old)
        self.submit(3)
        self.assertEqual((self.old.submissions, self.new.submissions), ([1], [2]))
        self.assertEqual(self.judges.submission_map, {2: self.new})
        self.assertEqual(list(self.judges.node_map), [3])


class JudgeListRolesTestCase(SimpleTestCase):
    def setUp(self):
        self.judges = JudgeList()

    def register(self, name, grades=True, runs=True, tier=0, load=0):
        judge = MockJudge(name)
        judge.grades_submissions, judge.runs_code, judge.tier, judge.load = grades, runs, tier, load
        self.judges.register(judge)
        return judge

    def submit(self, id, priority=DEFAULT_PRIORITY):
        self.judges.judge(id, 'problem', 'storage', 'lang', 'source', None, priority)

    def run_code(self, run_id):
        return self.judges.custom_run(run_id, 'lang', 'source', '', None, 1, 1)

    def test_one_judge_can_do_both(self):
        judge = self.register('both')
        self.submit(1)
        self.assertEqual(judge.submissions, [1])
        self.judges.on_judge_free(judge, 1)
        self.assertTrue(self.run_code('run'))

    def test_judge_that_only_runs_code_gets_no_submission(self):
        judge = self.register('runner', grades=False)
        self.submit(1)
        self.assertEqual(judge.submissions, [])
        self.assertTrue(self.run_code('run'))
        self.judges.on_custom_run_free(judge, 'run')
        self.assertEqual(judge.submissions, [])
        self.assertEqual(self.register('grader').submissions, [1])

    def test_judge_that_only_grades_gets_no_run(self):
        judge = self.register('grader', runs=False)
        self.assertFalse(self.run_code('run'))
        self.submit(1)
        self.assertEqual(judge.submissions, [1])

    def test_runs_go_to_dedicated_judges_first(self):
        grader = self.register('grader')
        runner = self.register('runner', grades=False, load=5)
        self.assertTrue(self.run_code('a'))
        self.assertEqual(runner._working, 'a')
        self.assertFalse(grader.working)
        self.assertTrue(self.run_code('b'))
        self.assertEqual(grader._working, 'b')

    def test_tiers_are_separate_for_each_role(self):
        grader = self.register('grader', runs=False, tier=2)
        runner = self.register('runner', grades=False, tier=1)
        self.submit(1)
        self.assertEqual(grader.submissions, [1])
        self.assertTrue(self.run_code('run'))
        self.assertEqual(runner._working, 'run')

    def test_busy_runner_does_not_hold_back_rejudges(self):
        grader = self.register('grader')
        self.register('runner', grades=False)
        self.submit(1)
        self.submit(2, REJUDGE_PRIORITY)
        self.assertTrue(self.run_code('run'))
        self.judges.on_judge_free(grader, 1)
        self.assertEqual(grader.submissions, [1, 2])

    def test_turning_grading_on_starts_the_queue(self):
        judge = self.register('judge', grades=False)
        self.submit(1)
        self.judges.update_judge_roles('judge', True, True)
        self.assertEqual(judge.submissions, [1])

    def test_turning_grading_off_keeps_the_current_submission(self):
        judge = self.register('judge')
        self.submit(1)
        self.submit(2)
        self.judges.update_judge_roles('judge', False, True)
        self.assertEqual(self.judges.submission_map, {1: judge})
        self.judges.on_judge_free(judge, 1)
        self.assertEqual(judge.submissions, [1])
        self.assertTrue(self.run_code('run'))

    def test_turning_runs_off(self):
        self.register('judge')
        self.judges.update_judge_roles('judge', True, False)
        self.assertFalse(self.run_code('run'))
