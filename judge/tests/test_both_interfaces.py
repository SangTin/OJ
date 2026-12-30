from datetime import timedelta

from django.test import TestCase
from django.urls import NoReverseMatch, URLPattern, get_resolver, reverse
from django.utils import timezone

from judge.models import ContestTag, License, OrganizationRequest, Submission, SubmissionSource, Tag, TagGroup, \
    TagProblem, Ticket, TicketMessage
from judge.models.tests.util import create_blogpost, create_contest, create_contest_participation, \
    create_organization, create_problem, create_user
from urlshortener.models import URLShortener

# These end the session, or are the same page in both interfaces
SKIPPED = ('admin/', 'api/', 'o/', 'impersonate/', 'accounts/logout/', 'martor/', '500/')


def patterns(entries, prefix=''):
    for entry in entries:
        route = prefix + str(entry.pattern)
        if route.startswith(SKIPPED):
            continue
        if isinstance(entry, URLPattern):
            yield entry
        else:
            yield from patterns(entry.url_patterns, route)


class BothInterfacesTest(TestCase):
    """A page that opens in the Classic UI opens in the Modern UI too."""

    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        cls.admin = create_user(username='boss', is_superuser=True, is_staff=True)
        cls.student = create_user(username='student')
        organization = create_organization(name='school', admins=('boss',))
        problem = create_problem(code='sum', is_public=True, authors=('boss',))
        contest = create_contest(key='week', is_visible=True, authors=('boss',), start_time=now - timedelta(days=2),
                                 end_time=now + timedelta(days=2))
        participation = create_contest_participation(contest=contest, user=cls.student.profile)
        submission = Submission.objects.create(user=cls.student.profile, problem=problem, status='D', result='AC',
                                               language=cls.student.profile.language)
        SubmissionSource.objects.create(submission=submission, source='int main() {}')
        post = create_blogpost(title='news', authors=('boss',), visible=True)
        tag_problem = TagProblem.objects.create(code='cf_1', name='A', link='https://example.com/1')
        Tag.objects.create(code='dp', name='DP', group=TagGroup.objects.create(code='g', name='G'))
        ticket = Ticket.objects.create(title='Help', user=cls.student.profile, linked_item=problem)
        TicketMessage.objects.create(ticket=ticket, user=cls.student.profile, body='Hello')
        request = OrganizationRequest.objects.create(user=cls.student.profile, organization=organization, state='P',
                                                     reason='Please')
        URLShortener.objects.create(original_url='https://example.com/', short_code='abc')
        License.objects.create(key='cc', name='CC', link='https://example.com/', text='Text')
        ContestTag.objects.create(name='tag', color='#0a55c4')

        cls.arguments = {
            'problem': problem.code, 'contest': contest.key, 'user': cls.student.username, 'submission': submission.id,
            'slug': organization.slug, 'tagproblem': tag_problem.code, 'short_code': 'abc', 'key': 'cc',
            'participation': participation.id, 'rpk': request.id, 'page': 1, 'year': now.year, 'month': now.month,
        }
        cls.special = {
            'ticket': {'pk': ticket.id}, 'contest_tag': {'pk': ContestTag.objects.get().id},
            'blog_post': {'id': post.id, 'slug': post.slug}, 'blog_post_modern': {'id': post.id, 'slug': post.slug},
            'blog_post_edit': {'id': post.id, 'slug': post.slug},
        }

    def urls(self):
        for entry in patterns(get_resolver().url_patterns):
            arguments = self.special.get(entry.name)
            if arguments is None:
                names = entry.pattern.regex.groupindex if hasattr(entry.pattern, 'regex') else {}
                if not set(names) <= set(self.arguments):
                    continue
                arguments = {name: self.arguments[name] for name in names}
            try:
                yield reverse(entry.name, kwargs=arguments)
            except NoReverseMatch:
                continue

    def status(self, version, url):
        self.client.cookies['vnoj_ui_version'] = version
        return self.client.get(url).status_code

    def check(self, minimum):
        self.client.raise_request_exception = False
        opened = 0
        for url in sorted(set(self.urls())):
            with self.subTest(url=url):
                classic = self.status('classic', url)
                self.assertEqual(self.status('modern', url), classic)
                opened += classic == 200
        # Guards against a change that quietly leaves the test without pages
        self.assertGreater(opened, minimum)

    def test_administrator(self):
        self.client.force_login(self.admin)
        self.check(75)

    def test_student(self):
        self.client.force_login(self.student)
        self.check(40)

    def test_guest(self):
        self.check(25)
