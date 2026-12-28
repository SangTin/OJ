from urllib.parse import quote

from django.test import RequestFactory, SimpleTestCase, TestCase
from django.urls import reverse

from judge.social_auth import SocialAuthExceptionMiddleware


MESSAGE = 'This sign-in is no longer valid. Please log in again.'
REFUSED = '%s?message=%s' % (reverse('social_auth_error'), quote(MESSAGE))


class PausedLoginTests(SimpleTestCase):
    """A login paused at "choose a username" may only be resumed by the browser that started it."""

    def resume(self, session, method='get', **data):
        request = getattr(RequestFactory(), method)('/complete/google-oauth2/', data)
        request.session = session
        return SocialAuthExceptionMiddleware(lambda request: None).process_view(request, None, (), {})

    def test_token_from_another_browser_is_refused(self):
        for session in ({}, {'partial_pipeline_token': 'mine'}):
            for method in ('get', 'post'):
                with self.subTest(session=session, method=method):
                    response = self.resume(session, method, partial_token='theirs')
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(response.url, REFUSED)

    def test_own_token_is_accepted(self):
        self.assertIsNone(self.resume({'partial_pipeline_token': 'mine'}, partial_token='mine'))
        self.assertIsNone(self.resume({'partial_pipeline_token': 'mine'}, 'post', partial_token='mine'))

    def test_requests_without_a_token_are_untouched(self):
        self.assertIsNone(self.resume({}))
        self.assertIsNone(self.resume({'partial_pipeline_token': 'mine'}, 'post', username='new_user'))


class PausedLoginSiteTests(TestCase):
    link = '/complete/google-oauth2/?partial_token=theirs'

    def test_foreign_token_never_reaches_the_login_pipeline(self):
        response = self.client.post(self.link, {'username': 'attacker'})
        self.assertRedirects(response, REFUSED, fetch_redirect_response=False)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_refusal_is_explained_with_a_way_to_log_in(self):
        page = self.client.get(self.link, follow=True)
        self.assertContains(page, MESSAGE)
        self.assertContains(page, '<a href="%s">Log in</a>' % reverse('auth_login'), html=True)

    def test_other_login_errors_keep_their_message(self):
        page = self.client.get(reverse('social_auth_error'), {'message': 'Authentication process canceled'})
        self.assertContains(page, 'Authentication process canceled')
        self.assertContains(page, 'Go back')
        self.assertContains(page, '<a href="%s">Log in</a>' % reverse('auth_login'), html=True)

    def test_ordinary_pages_still_open(self):
        self.assertEqual(self.client.get(reverse('auth_login')).status_code, 200)
