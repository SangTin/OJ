import logging
import re
from operator import itemgetter
from urllib.parse import quote

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.models import User
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils.crypto import get_random_string
from django.utils.translation import gettext as _
from registration.models import RegistrationProfile
from requests import HTTPError
from reversion import revisions
from social_core.backends.github import GithubOAuth2
from social_core.exceptions import InvalidEmail, SocialAuthBaseException
from social_core.pipeline.partial import partial
from social_core.utils import PARTIAL_TOKEN_SESSION_NAME
from social_django.middleware import SocialAuthExceptionMiddleware as OldSocialAuthExceptionMiddleware

from judge.forms import ProfileForm
from judge.models import Language, Profile
from judge.utils.account_approval import hold_for_approval, notify_account_approvers

logger = logging.getLogger('judge.social_auth')


class GitHubSecureEmailOAuth2(GithubOAuth2):
    name = 'github-secure'

    def user_data(self, access_token, *args, **kwargs):
        data = self._user_data(access_token)
        try:
            emails = self._user_data(access_token, '/emails')
        except (HTTPError, ValueError, TypeError):
            emails = []

        emails = [(e.get('email'), e.get('primary'), 0) for e in emails if isinstance(e, dict) and e.get('verified')]
        emails.sort(key=itemgetter(1), reverse=True)
        emails = list(map(itemgetter(0), emails))

        if emails:
            data['email'] = emails[0]
        else:
            data['email'] = None

        return data


def slugify_username(username, renotword=re.compile(r'[^\w]')):
    return renotword.sub('', username.replace('-', '_'))


def verify_email(backend, details, *args, **kwargs):
    if not details['email']:
        raise InvalidEmail(backend)


def activate_user(user=None, is_new=False, *args, **kwargs):
    """Activate an account that was linked by email while still waiting for email confirmation.

    When a user registers via email but hasn't activated yet, and then logs in
    via OAuth (Google/GitHub/Facebook), associate_by_email links them to the
    inactive account. Since the OAuth provider has already verified the email,
    we can safely activate the account.
    """
    if not user or user.is_active or is_new:
        return

    # Banned and locked accounts are inactive too, and must stay that way.
    pending = RegistrationProfile.objects.filter(user=user, activated=False)
    if not pending.exists() or Profile.objects.filter(user=user, ban_reason__isnull=False).exists():
        return

    user.is_active = True
    # Whoever registered never proved that they own the email, so their password must not open the account.
    # A random password, unlike an unusable one, still lets the owner reset it by email.
    user.set_password(get_random_string(32))
    user.save(update_fields=['is_active', 'password'])
    pending.update(activated=True)

    logger.info('Auto-activated user %s via OAuth email verification', user.username)


class SocialPostAuthForm(forms.Form):
    username = forms.RegexField(regex=re.compile(r'^\w+$', re.ASCII), max_length=30, label='Username',
                                error_messages={'invalid': 'A username must contain letters, numbers, or underscores.'})
    password = forms.CharField(label='Password', strip=False, widget=forms.PasswordInput(),
                               help_text=password_validation.password_validators_help_text_html(),
                               validators=[password_validation.validate_password])
    password_confirm = forms.CharField(label='Retype password', widget=forms.PasswordInput(), strip=False)

    def clean_username(self):
        if User.objects.filter(username=self.cleaned_data['username']).exists():
            raise forms.ValidationError('Sorry, the username is taken.')
        return self.cleaned_data['username']

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get('password')
        password_confirm = cleaned_data.get('password_confirm')
        if password and password_confirm and password != password_confirm:
            self.add_error('password_confirm', "Passwords didn't match")


@partial
def get_username_password(backend, user, username=None, *args, **kwargs):
    if not user:
        request = backend.strategy.request
        if request.POST:
            form = SocialPostAuthForm(request.POST)
            if form.is_valid():
                return {'username': form.cleaned_data['username'],
                        'password': form.cleaned_data['password']}
        else:
            form = SocialPostAuthForm(initial={'username': username})
        return render(request, 'registration/username_select.html', {
            'title': 'Set up your account', 'form': form,
        })


def add_password(user, password=None, *args, **kwargs):
    if password:
        user.set_password(password)
        user.save()


@partial
def make_profile(backend, user, response, is_new=False, *args, **kwargs):
    if is_new:
        if not hasattr(user, 'profile'):
            profile = Profile(user=user)
            profile.language = Language.get_default_language()
            needs_approval = hold_for_approval(profile)
            logger.info('Info from %s: %s', backend.name, response)
            profile.save()
            if needs_approval:
                notify_account_approvers(profile)
            form = ProfileForm(instance=profile, user=user)
        else:
            data = backend.strategy.request_data()
            logger.info(data)
            form = ProfileForm(data, instance=user.profile, user=user)
            if form.is_valid():
                with revisions.create_revision(atomic=True):
                    form.save()
                    revisions.set_user(user)
                    revisions.set_comment('Updated on registration')
                    return
        return render(backend.strategy.request, 'registration/profile_creation.html', {
            'title': 'Create your profile', 'form': form,
        })


class SocialAuthExceptionMiddleware(OldSocialAuthExceptionMiddleware):
    def process_view(self, request, view_func, view_args, view_kwargs):
        # A paused login keeps its token in the session, and our own forms never send one. A token in the request
        # therefore comes from a link made in another browser, and resuming it would sign this browser in to that
        # person's account.
        token = request.POST.get('partial_token') or request.GET.get('partial_token')
        if token and token != request.session.get(PARTIAL_TOKEN_SESSION_NAME):
            return self.error(_('This sign-in is no longer valid. Please log in again.'))

    def process_exception(self, request, exception):
        if isinstance(exception, SocialAuthBaseException):
            return self.error(self.get_message(request, exception))

    @staticmethod
    def error(message):
        return HttpResponseRedirect('%s?message=%s' % (reverse('social_auth_error'), quote(message)))
