from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Contest, ContestParticipation, ContestProblem, ContestSubmission, Language, Problem, Submission
from judge.models.tests.util import create_contest, create_problem, create_user
from judge.tasks import rescore_contest


class ContestScoreCase(TestCase):
    def setUp(self):
        self.contest = create_contest('exam', is_visible=True, start_time=timezone.now() - timedelta(hours=1),
                                      end_time=timezone.now() + timedelta(hours=1))
        self.teacher = create_user('teacher', user_permissions=('edit_own_contest',))
        self.contest.authors.add(self.teacher.profile)
        self.language = Language.objects.create(key='TEST', name='Test', extension='txt')
        self.first, self.second = (ContestProblem.objects.create(
            contest=self.contest, problem=create_problem(code, is_public=True, partial=True), points=100, order=order,
        ) for order, code in enumerate(('first', 'second')))
        self.participation = ContestParticipation.objects.create(
            contest=self.contest, user=create_user('student').profile, virtual=0)

    def submit(self, problem, points=1, total=1, status='D', stored=None):
        submission = Submission.objects.create(
            user=self.participation.user, problem=problem.problem, language=self.language, status=status, result='AC',
            case_points=points, case_total=total, contest_object=self.contest)
        entry = ContestSubmission(submission=submission, problem=problem, participation=self.participation)
        entry.points = entry.compute_points() if stored is None else stored
        entry.save()
        return entry

    def score(self):
        return ContestParticipation.objects.get(pk=self.participation.pk).score


class StaleInstanceTests(ContestScoreCase):
    def test_counting_users_keeps_an_edit_made_meanwhile(self):
        stale = Contest.objects.get(pk=self.contest.pk)
        end_time = (self.contest.end_time + timedelta(hours=1)).replace(microsecond=0)
        Contest.objects.filter(pk=self.contest.pk).update(end_time=end_time)
        stale.update_user_count()
        self.contest.refresh_from_db()
        self.assertEqual((self.contest.end_time, self.contest.user_count), (end_time, 1))

    def test_problem_statistics_keep_an_edit_made_meanwhile(self):
        self.submit(self.first)
        stale = Problem.objects.get(code='first')
        Problem.objects.filter(code='first').update(description='new')
        stale.update_stats()
        problem = Problem.objects.get(code='first')
        self.assertEqual((problem.description, problem.user_count, problem.ac_rate), ('new', 1, 100))

    def test_result_keeps_a_disqualification_made_meanwhile(self):
        self.submit(self.first)
        stale = ContestParticipation.objects.get(pk=self.participation.pk)
        self.participation.set_disqualified(True)
        stale.recompute_results()
        self.participation.refresh_from_db()
        self.assertTrue(self.participation.is_disqualified)
        self.assertEqual(self.participation.score, -9999)

    def test_disqualification_can_be_undone(self):
        self.submit(self.first)
        self.participation.set_disqualified(True)
        self.participation.set_disqualified(False)
        self.participation.refresh_from_db()
        self.assertFalse(self.participation.is_disqualified)
        self.assertEqual(self.participation.score, 100)

    def test_result_of_a_deleted_participation_is_ignored(self):
        stale = ContestParticipation.objects.get(pk=self.participation.pk)
        self.participation.delete()
        stale.recompute_results()
        self.assertFalse(ContestParticipation.objects.exists())


class RescoreTests(ContestScoreCase):
    def test_new_points_reach_old_submissions(self):
        self.submit(self.first)
        self.submit(self.second, points=1, total=2)
        self.participation.recompute_results()
        self.assertEqual(self.score(), 150)
        ContestProblem.objects.filter(contest=self.contest).update(points=200)
        rescore_contest(self.contest.key, [self.first.id, self.second.id])
        self.assertEqual(self.score(), 300)

    def test_problem_without_partial_points(self):
        entry = self.submit(self.first, points=1, total=2)
        ContestProblem.objects.filter(pk=self.first.pk).update(partial=False)
        rescore_contest(self.contest.key, [self.first.id])
        entry.refresh_from_db()
        self.assertEqual(entry.points, 0)

    def test_other_problems_keep_points_corrected_by_hand(self):
        self.submit(self.first)
        corrected = self.submit(self.second, stored=42)
        rescore_contest(self.contest.key, [self.first.id])
        corrected.refresh_from_db()
        self.assertEqual(corrected.points, 42)
        self.assertEqual(self.score(), 142)

    def test_submission_being_graded_is_left_to_the_judge(self):
        entry = self.submit(self.first, points=0, total=0, status='G', stored=0)
        rescore_contest(self.contest.key, [self.first.id])
        entry.refresh_from_db()
        self.assertEqual(entry.points, 0)


class EditContestTests(ContestScoreCase):
    def edit(self, points=100, **changes):
        self.client.force_login(self.teacher)
        url = reverse('contest_edit', args=[self.contest.key])
        page = self.client.get(url)
        data = {}
        forms = [page.context['form'], page.context['contest_problem_formset'].management_form]
        forms += page.context['contest_problem_formset'].initial_forms
        for form in forms:
            for field in form:
                value = field.value()
                if value is None or value is False:
                    continue
                subwidgets = getattr(field.field.widget, 'decompress', None)
                if subwidgets:
                    for index, part in enumerate(subwidgets(value)):
                        data['%s_%d' % (field.html_name, index)] = '' if part is None else str(part)
                    continue
                value = field.field.widget.format_value(value)
                if value:
                    data[field.html_name] = value
        prefix = page.context['contest_problem_formset'].prefix
        data[prefix + '-TOTAL_FORMS'] = data[prefix + '-INITIAL_FORMS']
        data[prefix + '-0-points'] = points
        data.update(changes)
        with patch('judge.views.contests.rescore_contest') as task, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(url, data)
        if response.status_code != 302:
            self.fail((response.context['form'].errors, response.context['contest_problem_formset'].errors))
        return task.s

    def test_changing_points_rescores_that_problem(self):
        self.edit(points=200).assert_called_once_with(self.contest.key, [self.first.id])

    def test_changing_the_end_time_rescores(self):
        end_time = timezone.localtime(self.contest.end_time + timedelta(hours=1))
        self.edit(end_time=end_time.strftime('%Y-%m-%d %H:%M:%S')).assert_called_once_with(self.contest.key, [])
