import os
import tempfile
import zipfile
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from judge.models import Language, Problem, ProblemGroup, ProblemType
from judge.models.tests.util import create_problem, create_user
from judge.utils.codeforces_polygon import PolygonImporter


class PolygonSaveTests(TestCase):
    def setUp(self):
        self.uncategorized = ProblemGroup.objects.create(name='first', full_name='first')
        self.default_type = ProblemType.objects.create(name='first', full_name='first')
        self.languages = [Language.objects.create(key=key, name=key, extension='txt', include_in_problem=True)
                          for key in ('ONE', 'TWO')]
        self.owner, self.curator, self.uploader = (create_user(name).profile
                                                   for name in ('owner', 'curator', 'uploader'))

    def save(self, code, authors=(), curators=()):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'tests.zip')
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('1.in', '1')
                archive.writestr('1.out', '1')
            importer = PolygonImporter.__new__(PolygonImporter)
            importer.interactive = False
            importer.meta = {
                'code': code, 'name': 'From package', 'time_limit': 3, 'memory_limit': 1024, 'description': 'new',
                'partial': True, 'authors': list(authors), 'curators': list(curators), 'translations': [],
                'tutorial': '', 'zipfile': path, 'grader': 'standard', 'checker': 'standard', 'grader_args': {},
                'batches': {}, 'normal_cases': [0],
                'cases_data': [{'input_file': '1.in', 'output_file': '1.out', 'points': 1}],
            }
            storage = 'judge.models.problem_data.problem_data_storage.'
            with patch('judge.utils.codeforces_polygon.ProblemDataCompiler.generate'), \
                    patch(storage + 'save', side_effect=lambda name, *args, **kwargs: name), \
                    patch(storage + 'size', return_value=1):
                importer.update_or_create_problem()
        return Problem.objects.get(code=code)

    def names(self, people):
        return sorted(people.values_list('user__username', flat=True))

    def existing(self):
        problem = create_problem('task', points=7, group='graphs', authors=('owner',), curators=('curator',),
                                 allowed_languages=('ONE',))
        problem.types.set([ProblemType.objects.create(name='dp', full_name='dp')])
        return problem

    def test_update_brings_the_package_and_keeps_the_rest(self):
        self.existing()
        problem = self.save('task')
        self.assertEqual((problem.name, problem.time_limit, problem.memory_limit, problem.description, problem.partial),
                         ('From package', 3, 1024, 'new', True))
        self.assertEqual((problem.points, problem.group.name), (7, 'graphs'))
        self.assertEqual((self.names(problem.authors), self.names(problem.curators)), (['owner'], ['curator']))
        self.assertEqual([t.name for t in problem.types.all()], ['dp'])
        self.assertEqual([lang.key for lang in problem.allowed_languages.all()], ['ONE'])
        self.assertEqual(problem.cases.count(), 1)

    def test_people_named_for_an_update_are_used(self):
        self.existing()
        problem = self.save('task', authors=[self.uploader])
        self.assertEqual((self.names(problem.authors), self.names(problem.curators)), (['uploader'], ['curator']))

    def test_new_problem_gets_the_defaults(self):
        problem = self.save('fresh', authors=[self.uploader])
        self.assertEqual((problem.name, problem.points, problem.group), ('From package', 0.01, self.uncategorized))
        self.assertEqual((self.names(problem.authors), self.names(problem.curators)), (['uploader'], []))
        self.assertEqual(list(problem.types.all()), [self.default_type])
        self.assertEqual(problem.allowed_languages.count(), 2)

    def upload(self, url, **data):
        admin = create_user('admin', is_superuser=True, is_staff=True)
        self.client.force_login(admin)
        data.update({'package': SimpleUploadedFile('p.zip', b'zip'), 'statements-TOTAL_FORMS': 0,
                     'statements-INITIAL_FORMS': 0})
        with patch('judge.views.problem.PolygonImporter') as importer:
            self.assertEqual(self.client.post(url, data).status_code, 302)
        return importer.call_args.kwargs['do_update'], importer.call_args.kwargs['authors'], admin.profile

    def test_page_names_the_uploader_only_for_a_new_problem(self):
        create_problem('task')
        self.assertEqual(self.upload(reverse('problem_update_polygon', args=['task']))[:2], (True, []))
        do_update, authors, admin = self.upload(reverse('problem_import_polygon'), code='fresh')
        self.assertEqual((do_update, authors), (False, [admin]))
