import logging
from collections import namedtuple
from random import random
from threading import RLock

from django.conf import settings

from judge.bridge.judge_handler import SubmissionUnavailable
from judge.judge_priority import REJUDGE_PRIORITY
from judge.tasks import on_long_queue

try:
    from llist import dllist
except ImportError:
    from pyllist import dllist

logger = logging.getLogger('judge.bridge')

PriorityMarker = namedtuple('PriorityMarker', 'priority')


class SubmissionQueue(object):
    def __init__(self, priorities):
        self._queue = dllist()
        self.markers = [self._queue.append(PriorityMarker(i)) for i in range(priorities)]
        self.counts = [0] * priorities

    @property
    def first(self):
        return self._queue.first

    def insert(self, value, priority):
        node = self._queue.insert(value + (priority,), self.markers[priority])
        self.counts[priority] += 1
        return node

    def remove(self, node):
        if not isinstance(node.value, PriorityMarker):
            self.counts[node.value[-1]] -= 1
        self._queue.remove(node)

    def is_long_queue(self):
        return sum(self.counts[:REJUDGE_PRIORITY]) >= settings.VNOJ_LONG_QUEUE_ALERT_THRESHOLD


class JudgeList(object):
    priorities = 4

    def __init__(self):
        self.queue = SubmissionQueue(self.priorities)
        self.judges = set()
        self.node_map = {}
        self.submission_map = {}
        self.custom_run_map = {}  # run-id -> judge
        self.lock = RLock()
        self.min_tier = None

    def _handle_free_judge(self, judge):
        with self.lock:
            if not judge.grades_submissions or self.min_tier is None or judge.tier > self.min_tier:
                return

            node = self.queue.first
            priority = 0
            while node:
                if isinstance(node.value, PriorityMarker):
                    priority = node.value.priority + 1
                elif priority >= REJUDGE_PRIORITY and self.should_reserve_judge():
                    return
                else:
                    id, problem, storage, language, source, judge_id, banned_judges, _ = node.value
                    if judge.name not in banned_judges and \
                            judge.can_judge(storage, language, judge_id):
                        try:
                            judge.submit(id, problem, language, source)
                        except SubmissionUnavailable:
                            logger.error('Dropping queued submission %d, it is no longer available', id)
                            self.queue.remove(node)
                            del self.node_map[id]
                            # The judge is fine, so let it pick up the next queued submission.
                            return self._handle_free_judge(judge)
                        except Exception:
                            logger.exception('Failed to dispatch %d (%s, %s) to %s', id, problem, language, judge.name)
                            self.judges.remove(judge)
                            return
                        self.submission_map[id] = judge
                        logger.info('Dispatched queued submission %d: %s', id, judge.name)
                        self.queue.remove(node)
                        del self.node_map[id]
                        break
                node = node.next

    def _update_min_tier(self):
        with self.lock:
            old = self.min_tier
            try:
                self.min_tier = min(judge.tier for judge in self.judges
                                    if judge.tier is not None and not judge.is_disabled and
                                    judge.grades_submissions)
            except ValueError:
                self.min_tier = None

            if old != self.min_tier:
                logger.info('Minimum tier changed from %s to %s', old, self.min_tier)

            # We must be adding a judge, let register handle the new judge.
            if old is None:
                return

            # If the new min tier is larger, then we should treat all judges of the new tier as free and start grading.
            # This is only possible when removing a judge.
            if self.min_tier is not None and self.min_tier > old:
                for judge in self.current_tier_judges():
                    logger.info('Minimum tier increased, trying to dispatch to judge: %s', judge.name)
                    if not judge.working:
                        self._handle_free_judge(judge)

    def current_tier_judges(self):
        return [judge for judge in self.judges if judge.tier == self.min_tier and not judge.is_disabled and
                judge.grades_submissions]

    def should_reserve_judge(self):
        judges = self.current_tier_judges()
        if len(judges) <= 1:
            return False

        free_judges = sum(not judge.working for judge in judges)
        return free_judges <= 1

    def register(self, judge):
        with self.lock:
            # Disconnect all judges with the same name, see <https://github.com/DMOJ/online-judge/issues/828>
            # They leave the list now, so nothing is sent to a dead connection before its own thread notices.
            for old in [other for other in self.judges if other.name == judge.name and other is not judge]:
                logger.warning('Judge connected again, dropping its previous connection: %s', judge.name)
                self.judges.discard(old)
                try:
                    old.disconnect(force=True)
                except OSError:
                    logger.info('Previous connection was already closed: %s', judge.name)
            self.judges.add(judge)
            self._update_min_tier()
            self._handle_free_judge(judge)

    def disconnect(self, judge_id, force=False):
        with self.lock:
            for judge in self.judges:
                if judge.name == judge_id:
                    judge.disconnect(force=force)

    def update_disable_judge(self, judge_id, is_disabled):
        with self.lock:
            for judge in self.judges:
                if judge.name == judge_id:
                    judge.is_disabled = is_disabled
            self._update_min_tier()

    def update_judge_roles(self, judge_id, grades_submissions, runs_code):
        with self.lock:
            for judge in self.judges:
                if judge.name == judge_id:
                    judge.grades_submissions = grades_submissions
                    judge.runs_code = runs_code
            self._update_min_tier()
            for judge in self.current_tier_judges():
                if not judge.working:
                    self._handle_free_judge(judge)

    def remove(self, judge):
        with self.lock:
            sub = judge.get_current_submission()
            if sub is not None:
                try:
                    del self.submission_map[sub]
                except KeyError:
                    pass
                self.custom_run_map.pop(sub, None)
            self.judges.discard(judge)
            self._update_min_tier()

            # Since we reserve a judge for high priority submissions when there are more than one,
            # we'll need to start judging if there is exactly one judge and it's free.
            current_tier = self.current_tier_judges()
            if len(current_tier) == 1:
                judge = next(iter(current_tier))
                if not judge.working:
                    self._handle_free_judge(judge)

    def __iter__(self):
        return iter(self.judges)

    def on_judge_free(self, judge, submission):
        logger.info('Judge available after grading %d: %s', submission, judge.name)
        with self.lock:
            self.custom_run_map.pop(submission, None)
            self.submission_map.pop(submission, None)
            judge._working = False
            self._handle_free_judge(judge)

    def abort(self, submission):
        logger.info('Abort request: %d', submission)
        with self.lock:
            try:
                self.submission_map[submission].abort()
                return True
            except KeyError:
                try:
                    node = self.node_map[submission]
                except KeyError:
                    pass
                else:
                    self.queue.remove(node)
                    del self.node_map[submission]
                return False

    def check_priority(self, priority):
        return 0 <= priority < self.priorities

    def judge(self, id, problem, storage, language, source, judge_id, priority, banned_judges=[]):
        with self.lock:
            if id in self.submission_map or id in self.node_map:
                # Already judging, don't queue again. This can happen during batch rejudges, rejudges should be
                # idempotent.
                return

            if not storage:
                from judge.utils.problem_data_storage import StorageManager
                storage = StorageManager.get_instance().default_name
            candidates = [
                judge for judge in self.current_tier_judges()
                if judge.name not in banned_judges and
                judge.can_judge(storage, language, judge_id)
            ]
            available = [judge for judge in candidates if not judge.working and not judge.is_disabled]
            if judge_id:
                logger.info('Specified judge %s is%savailable', judge_id, ' ' if available else ' not ')
            else:
                logger.info('Free judges: %d', len(available))

            if len(candidates) > 1 and len(available) == 1 and priority >= REJUDGE_PRIORITY:
                available = []

            if available:
                # Schedule the submission on the judge reporting least load.
                judge = min(available, key=lambda judge: (judge.load, random()))
                logger.info('Dispatched submission %d to: %s', id, judge.name)
                try:
                    judge.submit(id, problem, language, source)
                except SubmissionUnavailable:
                    logger.error('Dropping submission %d, it is no longer available', id)
                    return
                except Exception:
                    logger.exception('Failed to dispatch %d (%s, %s) to %s', id, problem, language, judge.name)
                    self.judges.discard(judge)
                    return self.judge(id, problem, storage, language, source, judge_id, priority, banned_judges)
                self.submission_map[id] = judge
            else:
                self.node_map[id] = self.queue.insert(
                    (id, problem, storage, language, source, judge_id, banned_judges),
                    priority,
                )
                logger.info('Queued submission: %d', id)
                if self.queue.is_long_queue():
                    on_long_queue.delay(self.queue.counts)

    def custom_run(self, run_id, language, source, stdin, expected_output, time_limit, memory_limit):
        """Queue a custom run on any free judge that supports the language.

        Custom runs yield to submissions: a run is only started when a judge
        is free *now*; otherwise the caller gets `False` and the site should
        tell the user to retry. This keeps run code from ever delaying
        contest submissions.
        """
        with self.lock:
            if run_id in self.custom_run_map:
                return False
            if len(self.custom_run_map) >= self._custom_run_queue_limit():
                logger.warning('Custom run %s rejected: too many runs in flight', run_id)
                return False

            runners = [judge for judge in self.judges if judge.runs_code and not judge.is_disabled]
            tier = min((judge.tier for judge in runners), default=None)
            available = [judge for judge in runners
                         if judge.tier == tier and language in judge.executors and not judge.working]
            if not available:
                logger.info('No free judge for custom run %s', run_id)
                return False

            # Keep the judges that grade submissions free for as long as possible.
            judge = min(available, key=lambda judge: (judge.grades_submissions, judge.load, random()))
            logger.info('Dispatched custom run %s to: %s', run_id, judge.name)
            try:
                judge.submit_custom_run(run_id, language, source, stdin, expected_output, time_limit, memory_limit)
            except Exception:
                logger.exception('Failed to dispatch custom run %s to %s', run_id, judge.name)
                return False
            self.custom_run_map[run_id] = judge
            return True

    @staticmethod
    def _custom_run_queue_limit():
        from django.conf import settings as dj_settings
        return getattr(dj_settings, 'RUN_CODE_QUEUE_LIMIT', 20)

    def abort_custom_run(self, run_id):
        with self.lock:
            judge = self.custom_run_map.pop(run_id, None)
        if judge is None:
            return False
        judge.abort_custom_run(run_id)
        return True

    def on_custom_run_free(self, judge, run_id):
        with self.lock:
            self.custom_run_map.pop(run_id, None)
            judge._working = False
            judge._custom_run = False
            self._handle_free_judge(judge)
