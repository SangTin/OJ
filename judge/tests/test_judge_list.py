from django.test import SimpleTestCase

from judge.bridge.judge_handler import SubmissionUnavailable
from judge.bridge.judge_list import JudgeList
from judge.judge_priority import DEFAULT_PRIORITY


class MockJudge:
    def __init__(self, name, vanished=()):
        self.name = name
        self.tier = 0
        self.load = 0
        self.is_disabled = False
        self.storages = {'storage'}
        self.executors = {'lang'}
        self.submissions = []
        self._working = False
        self._vanished = set(vanished)

    @property
    def working(self):
        return bool(self._working)

    def can_judge(self, storage, executor, judge_id=None):
        return storage in self.storages and executor in self.executors and \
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
