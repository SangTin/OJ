import tempfile
from io import BytesIO
from zipfile import ZipFile

from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from judge.models import Contest, Problem, ProblemTestCase, Rating, problem_data_storage
from judge.models.tests.util import create_contest, create_contest_participation, create_problem, create_user
from judge.utils.problem_data_storage import StorageManager
from judge.utils.storages import ProblemFileSystemStorage
from judge.views.run_code import get_sample_data

SCRIPT = '</script><script>alert(1)</script>'


def make_zip(files):
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return SimpleUploadedFile('tests.zip', buffer.getvalue())


class ProblemDataSecurityTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = create_user('data_editor', user_permissions=('edit_own_problem', 'delete_problem'))
        cls.problem = create_problem('owned', authors=('data_editor',), is_public=True)
        cls.other = create_problem('private')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        original = StorageManager._instance
        self.addCleanup(setattr, StorageManager, '_instance', original)
        StorageManager._instance = StorageManager({'local': ProblemFileSystemStorage(directory.name)}, 'local')
        self.client.force_login(self.editor)

    def upload(self, files, sample):
        response = self.client.post(reverse('problem_data', args=[self.problem.code]), {
            'problem-data-zipfile': make_zip(files), 'problem-data-checker': 'standard',
            'problem-data-checker_type': 'default', 'problem-data-grader': 'standard',
            'problem-data-io_method': 'standard',
            'cases-TOTAL_FORMS': 1, 'cases-INITIAL_FORMS': 0, 'cases-MIN_NUM_FORMS': 0, 'cases-MAX_NUM_FORMS': 1,
            'cases-0-order': 1, 'cases-0-type': 'C', 'cases-0-input_file': sample, 'cases-0-points': 1,
            'cases-0-is_sample': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(ProblemTestCase.objects.filter(dataset=self.problem, input_file=sample).exists())

    def test_sample_is_read_from_archive(self):
        self.upload({'tests/1.in': '1 2'}, 'tests/1.in')
        self.assertEqual([sample['input'] for sample in get_sample_data(self.problem)], ['1 2'])

    def test_sample_cannot_reach_another_problem(self):
        problem_data_storage.save('private/checker.cpp', ContentFile(b'private data'))
        path = '../private/checker.cpp'
        self.upload({path: 'decoy'}, path)
        self.assertNotIn('private data', str(get_sample_data(self.problem)))

    def test_storage_rejects_paths_outside_problem(self):
        for path in ('owned/../private/checker.cpp', 'owned/a/../../private/checker.cpp', '../private', 'owned/..'):
            with self.subTest(path=path), self.assertRaises(SuspiciousFileOperation):
                problem_data_storage.exists(path)
        for path in ('owned', 'owned/1.in', 'owned/./1.in', 'owned//1.in', 'owned/a/../1.in', 'owned/..1.in'):
            with self.subTest(path=path):
                self.assertIn(problem_data_storage.exists(path), (True, False))

    def test_file_names_cannot_run_scripts(self):
        name = 'a%s.in' % SCRIPT
        self.upload({name: '1'}, name)
        response = self.client.get(reverse('problem_data', args=[self.problem.code]))
        self.assertContains(response, 'window.valid_files = ["a\\u003c/script')
        self.assertNotContains(response, SCRIPT)

    def test_delete_redirects_inside_site(self):
        for target, expected in (('https://evil.example/', reverse('problem_list')),
                                 ('//evil.example/', reverse('problem_list')),
                                 (None, reverse('problem_list')), ('/contests/', '/contests/')):
            with self.subTest(target=target):
                Problem.objects.filter(pk=self.problem.pk).update(deleted_at=None)
                response = self.client.post(reverse('problem_delete', args=[self.problem.code]),
                                            {'next': target} if target else {})
                self.assertRedirects(response, expected, fetch_redirect_response=False)


class ScriptDataTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = create_user('rated')
        cls.user.profile.rating = 1500
        cls.user.profile.save()
        now = timezone.now()
        cls.contest = create_contest('rated', name=SCRIPT, is_visible=True, start_time=now - timezone.timedelta(days=2),
                                     end_time=now - timezone.timedelta(days=1))
        participation = create_contest_participation(cls.contest, 'rated')
        Rating.objects.create(user=cls.user.profile, contest=cls.contest, participation=participation, rank=1,
                              rating=1500, mean=1500, performance=1500, last_rated=now)

    def test_contest_name_on_profile(self):
        self.assertTrue(Contest.objects.get(key='rated').is_visible)
        response = self.client.get(reverse('user_page', args=['rated']))
        self.assertContains(response, '\\u003c/script\\u003e')
        self.assertNotContains(response, SCRIPT)
