from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from registration.models import RegistrationProfile
from social_core.backends.google import GoogleOAuth2
from social_django.models import UserSocialAuth

from judge.models.tests.util import create_user


@override_settings(SOCIAL_AUTH_GOOGLE_OAUTH2_KEY='id', SOCIAL_AUTH_GOOGLE_OAUTH2_SECRET='secret')
class SocialLoginActivationTestCase(TestCase):
    email = 'student@example.com'
    password = 'chosen-at-sign-up'

    def setUp(self):
        self.user = create_user('student', email=self.email)
        self.user.set_password(self.password)
        self.user.save()

    def set_registration(self, activated):
        RegistrationProfile.objects.create(user=self.user, activation_key='a' * 40, activated=activated)
        self.user.is_active = activated
        self.user.save()

    def login_with_google(self):
        account = {'email': self.email, 'name': 'Student', 'given_name': 'Student', 'family_name': ''}
        with patch.object(GoogleOAuth2, 'validate_state', return_value='state'), \
                patch.object(GoogleOAuth2, 'request_access_token', return_value={'access_token': 'token'}), \
                patch.object(GoogleOAuth2, 'user_data', return_value=account):
            response = self.client.get(reverse('social:complete', args=['google-oauth2']), {'code': 'code'})
        self.assertEqual(response.status_code, 302)
        self.user = User.objects.get(pk=self.user.pk)
        return self.client.session.get('_auth_user_id') == str(self.user.pk)

    def test_active_account_keeps_password(self):
        self.assertTrue(self.login_with_google())
        self.assertTrue(self.user.check_password(self.password))

    def test_unconfirmed_account_is_activated(self):
        self.set_registration(activated=False)
        self.assertTrue(self.login_with_google())
        self.assertTrue(self.user.is_active)
        self.assertTrue(RegistrationProfile.objects.get(user=self.user).activated)

    def test_password_set_before_confirmation_stops_working(self):
        self.set_registration(activated=False)
        self.login_with_google()
        self.assertFalse(self.user.check_password(self.password))

        # The owner of the email can still choose a password.
        self.client.logout()
        self.client.post(reverse('password_reset'), {'email': self.email})
        self.assertEqual([message.to for message in mail.outbox], [[self.email]])

    def test_banned_account_stays_banned(self):
        for confirmed in (True, False):
            with self.subTest(confirmed=confirmed):
                RegistrationProfile.objects.filter(user=self.user).delete()
                self.set_registration(activated=confirmed)
                self.user.profile.ban_user('Cheating')
                self.assertFalse(self.login_with_google())
                self.assertFalse(self.user.is_active)
                self.assertTrue(self.user.profile.is_banned)

    def test_banned_account_already_linked(self):
        UserSocialAuth.objects.create(user=self.user, provider='google-oauth2', uid=self.email)
        self.user.profile.ban_user('Cheating')
        self.assertFalse(self.login_with_google())
        self.assertTrue(self.user.profile.is_banned)

    def test_deactivated_account_stays_inactive(self):
        for registered in (False, True):
            with self.subTest(registered=registered):
                if registered:
                    self.set_registration(activated=True)
                self.user.is_active = False
                self.user.save()
                self.assertFalse(self.login_with_google())
                self.assertFalse(self.user.is_active)
