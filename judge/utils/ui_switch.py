import logging
from collections import Counter
from datetime import timedelta

from django.contrib.auth import get_user
from django.db import transaction
from django.urls import Resolver404, resolve
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from judge.models import UISwitch

logger = logging.getLogger('judge.ui_switch')

QUESTION_COOKIE = 'vnoj_ui_question'
QUESTION_SECONDS = 600

# Somebody counts as having tried the modern UI after this many days.
TRIAL_DAYS = 7
# Drawn as a line on the results page. Reaching it changes nothing by itself.
GOAL_PERCENT = 70

# The first group that matches the name of the URL wins.
PAGE_GROUPS = (
    (_('Home page'), ('home',)),
    (_('Submit page'), ('problem_submit',)),
    (_('Problem page'), ('problem_detail', 'problem_')),
    (_('Problem list'), ('problem_list',)),
    (_('Rankings'), ('contest_ranking', 'contest_official_ranking')),
    (_('Contests'), ('contest_',)),
    (_('Submissions'), ('all_submissions', 'submission_', 'user_submissions', 'ranked_submissions',
                        'chronological_submissions', 'all_user_submissions')),
    (_('Users'), ('user_', 'organization_', 'contributors_list')),
    (_('Blog'), ('blog_',)),
)


def record_switch(request, version):
    """
    Remember that a logged-in user changes to `version`. Returns the switch if the user should be asked why.
    Whatever goes wrong here must not keep the interface from changing.
    """
    try:
        # This runs before the authentication middleware. An administrator who acts as a user is not that user.
        user = get_user(request)
        if not user.is_authenticated or '_impersonate' in request.session:
            return None
        profile = user.profile
        with transaction.atomic():
            # Nobody is disturbed in a contest, and nobody is asked twice.
            ask = (version == UISwitch.CLASSIC and profile.current_contest_id is None and
                   not profile.ui_switches.filter(asked=True).exists())
            switch = UISwitch.objects.create(user=profile, version=version, page=request.path[:255], asked=ask)
        return switch if ask else None
    except Exception:
        logger.exception('Could not record an interface switch')
        return None


def open_question(request):
    """The switch to ask about on this page, if any. Costs a query only right after a switch."""
    switch_id = request.COOKIES.get(QUESTION_COOKIE, '')
    if not (switch_id.isascii() and switch_id.isdigit()) or len(switch_id) > 18:
        return None
    if not getattr(request, 'profile', None) or getattr(request, 'participation', None):
        return None
    if getattr(request.user, 'is_impersonate', False):
        return None
    return request.profile.ui_switches.filter(id=switch_id, asked=True, reason='').first()


def page_group(path):
    try:
        name = resolve(path).url_name or ''
    except Resolver404:
        name = ''
    for label, names in PAGE_GROUPS:
        if name in names:
            return label
    for label, names in PAGE_GROUPS:
        if any(prefix.endswith('_') and name.startswith(prefix) for prefix in names):
            return label
    return _('Other pages')


class Account:
    """All switches of one user, oldest first."""

    def __init__(self, switches):
        self.switches = switches
        self.user = switches[0].user
        self.last = switches[-1]
        self.answer = next((switch for switch in reversed(switches) if switch.asked), None)
        self.left = next((switch for switch in reversed(switches) if switch.version == UISwitch.CLASSIC), None)
        self.tried_since = next((switch.time for switch in switches if switch.version == UISwitch.MODERN), None)
        self.stays = self.last.version == UISwitch.MODERN


def summarize():
    """Every number counts people, never clicks."""
    switches = {}
    for switch in UISwitch.objects.select_related('user__user').order_by('id'):
        switches.setdefault(switch.user_id, []).append(switch)
    accounts = sorted(map(Account, switches.values()), key=lambda account: account.last.id, reverse=True)

    limit = timezone.now() - timedelta(days=TRIAL_DAYS)
    tried = [account for account in accounts if account.tried_since and account.tried_since <= limit]
    stayed = sum(account.stays for account in tried)

    answers = Counter(account.answer.reason for account in accounts if account.answer)
    reasons = [(label, answers[reason]) for reason, label in UISwitch.REASONS]
    reasons.append((_('No answer'), answers['']))
    pages = Counter(page_group(account.left.page) for account in accounts if account.left)
    return {
        'accounts': accounts,
        'tried': len(tried),
        'stayed': stayed,
        'left': len(tried) - stayed,
        'recent': sum(bool(account.tried_since and account.tried_since > limit) for account in accounts),
        'reasons': reasons,
        'pages': pages.most_common(),
    }
