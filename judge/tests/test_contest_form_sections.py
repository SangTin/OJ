from django.test import TestCase
from django.urls import reverse

from judge.forms import ContestForm
from judge.models import Contest
from judge.models.tests.util import create_contest, create_user


class ContestFormSectionsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = create_user('author', user_permissions=['edit_own_contest', 'add_contest'])
        cls.admin = create_user('root', is_superuser=True, is_staff=True)
        cls.contest = create_contest('exam', authors=['author'], is_visible=True, description='Rules')

    def sections(self, contest=None, user=None, **kwargs):
        form = ContestForm(instance=contest or self.contest, user=user or self.author, **kwargs)
        return {str(section['title']): section for section in form.sections()}

    def test_every_field_is_shown_once(self):
        for user in (self.author, self.admin):
            with self.subTest(user=user.username):
                form = ContestForm(instance=self.contest, user=user)
                listed = [name for title, is_open, names in form.SECTIONS for name in names]
                self.assertEqual(len(listed), len(set(listed)))
                self.assertLessEqual(set(form.fields), set(listed))
                html = ''.join(section['table'] for section in form.sections())
                for name in form.fields:
                    self.assertEqual(html.count('id="%s"' % form[name].id_for_label), 1, name)

    def test_rare_sections_start_closed(self):
        opened = [title for title, section in self.sections().items() if section['open']]
        self.assertEqual(opened, ['General information', 'Schedule', 'Proctoring'])

    def test_closed_section_tells_what_was_set(self):
        self.assertEqual([title for title, section in self.sections().items() if section['changed']], [])
        contest = create_contest('other', access_code='secret', is_private=True, private_contestants=['author'],
                                 hide_problem_tags=not Contest._meta.get_field('hide_problem_tags').default)
        sections = self.sections(contest)
        self.assertEqual(sections['Participants and access']['changed'],
                         ['Access code', 'Private to specific users', 'Private contestants'])
        self.assertEqual(sections['Scoreboard and display']['changed'], ['Hide problem tags'])

    def test_section_with_an_error_opens(self):
        sections = self.sections(data={'format_name': 'nope', 'description': 'Rules'})
        self.assertTrue(sections['Scoreboard and display']['open'])
        self.assertFalse(sections['Participants and access']['open'])

    def test_pages(self):
        self.client.force_login(self.admin)
        for url in (reverse('contest_edit', args=['exam']), reverse('contest_new')):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), 'class="contest-section"', 6)
        response = self.client.post(reverse('contest_edit', args=['exam']), {
            'full_time_limit': 'True', 'contest_problems-TOTAL_FORMS': 0, 'contest_problems-INITIAL_FORMS': 0,
        })
        self.assertContains(response, 'Set a time limit to give late entrants the full time.')
