from django.db import models
from django.db.models import CASCADE, SET_NULL
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from judge.models.contest import Contest, ContestParticipation
from judge.models.problem import Problem
from judge.models.profile import EncryptedNullCharField, Profile
from judge.models.runtime import Language

__all__ = ['ProctorFeature', 'ProctorEventKind', 'effective_features', 'ProctorSession', 'ProctorEvent',
           'ProctorDraft', 'ProctorOps', 'ProctorOverride', 'ProctorRoom']


class ProctorFeature(models.TextChoices):
    ENABLED = 'enabled', _('proctored contest')
    REQUIRE_CODE = 'require_code', _('require room code')
    QUIET_NOTIFICATIONS = 'quiet_notifications', _('quiet notifications')
    LOCK_CLIPBOARD = 'lock_clipboard', _('lock clipboard')
    BLOCK_SHORTCUTS = 'block_shortcuts', _('block keyboard shortcuts')
    FULLSCREEN = 'fullscreen', _('require full screen')
    IDLE_CHECK = 'idle_check', _('check for inactivity')
    EXTENSION_CHECK = 'extension_check', _('check browser extensions')
    PROTECT_STATEMENT = 'protect_statement', _('protect problem statements')


class ProctorEventKind(models.TextChoices):
    START = 'start', _('start')
    TAKEOVER = 'takeover', _('takeover')
    SWITCH = 'switch', _('switch')
    LEAVE = 'leave', _('leave')
    GLANCE = 'glance', _('glance')
    OFFLINE = 'offline', _('offline')
    PASTE_BLOCKED = 'paste_blocked', _('paste blocked')
    BULK_INSERT = 'bulk_insert', _('bulk insert')
    FULLSCREEN_EXIT = 'fullscreen_exit', _('fullscreen exit')
    RESTORE = 'restore', _('restore')
    SIGNAL_MISMATCH = 'signal_mismatch', _('signal mismatch')
    IDLE = 'idle', _('idle')
    SETTINGS = 'settings', _('settings')
    CODE_FAILED = 'code_failed', _('code failed')
    FINISH = 'finish', _('finish')
    REOPEN = 'reopen', _('reopen')


def effective_features(contest, user) -> dict[str, bool]:
    if not contest.proctor_enabled:
        return dict.fromkeys(ProctorFeature.values, False)

    features = {key: getattr(contest, 'proctor_' + key) for key in ProctorFeature.values}
    features.update(contest.proctor_overrides.filter(user=user).values_list('feature', 'enabled'))
    if not features[ProctorFeature.ENABLED]:
        return dict.fromkeys(ProctorFeature.values, False)
    return features


# Kept apart from Contest so that the key never ends up in revisions, clones or contest forms.
class ProctorRoom(models.Model):
    contest = models.OneToOneField(Contest, related_name='proctor_room', on_delete=CASCADE)
    key = EncryptedNullCharField(max_length=32)


class ProctorSession(models.Model):
    participation = models.OneToOneField(ContestParticipation, verbose_name=_('participation'),
                                         related_name='proctor_session', on_delete=CASCADE)
    token = models.CharField(verbose_name=_('token'), max_length=64)
    started_at = models.DateTimeField(verbose_name=_('start time'), default=timezone.now)
    last_seen = models.DateTimeField(verbose_name=_('last seen'), null=True, blank=True)
    ip = models.GenericIPAddressField(verbose_name=_('IP address'), null=True, blank=True)
    user_agent = models.TextField(verbose_name=_('user agent'), blank=True, default='')
    state = models.CharField(verbose_name=_('state'), max_length=10, default='active',
                             choices=(('active', _('active')), ('away', _('away'))))
    state_at = models.DateTimeField(verbose_name=_('state changed at'), null=True, blank=True)
    page = models.CharField(verbose_name=_('page'), max_length=100, blank=True, default='')
    leave_count = models.PositiveIntegerField(verbose_name=_('leave count'), default=0)
    leave_seconds = models.PositiveIntegerField(verbose_name=_('leave seconds'), default=0)
    glance_count = models.PositiveIntegerField(verbose_name=_('glance count'), default=0)
    paste_count = models.PositiveIntegerField(verbose_name=_('paste count'), default=0)
    fullscreen_exits = models.PositiveIntegerField(verbose_name=_('fullscreen exits'), default=0)
    mismatch_count = models.PositiveIntegerField(verbose_name=_('mismatch count'), default=0)
    applied_features = models.JSONField(verbose_name=_('applied features'), default=dict, blank=True)
    finished_at = models.DateTimeField(verbose_name=_('finished at'), null=True, blank=True)
    workspace_seen = models.DateTimeField(verbose_name=_('workspace last seen'), null=True, blank=True)

    class Meta:
        verbose_name = _('proctoring session')
        verbose_name_plural = _('proctoring sessions')


class ProctorEvent(models.Model):
    session = models.ForeignKey(ProctorSession, verbose_name=_('session'), related_name='events', on_delete=CASCADE)
    kind = models.CharField(verbose_name=_('event kind'), max_length=20, choices=ProctorEventKind.choices)
    at = models.DateTimeField(verbose_name=_('event time'))
    ended_at = models.DateTimeField(verbose_name=_('end time'), null=True, blank=True)
    received_at = models.DateTimeField(verbose_name=_('received at'), default=timezone.now)
    from_page = models.CharField(verbose_name=_('from page'), max_length=100, blank=True, default='')
    to_page = models.CharField(verbose_name=_('to page'), max_length=100, blank=True, default='')
    problem = models.ForeignKey(Problem, verbose_name=_('problem'), related_name='+', null=True, blank=True,
                                on_delete=SET_NULL)
    data = models.JSONField(verbose_name=_('event data'), default=dict, blank=True)
    client_id = models.CharField(verbose_name=_('client ID'), max_length=36, null=True, blank=True)

    class Meta:
        verbose_name = _('proctoring event')
        verbose_name_plural = _('proctoring events')
        unique_together = ('session', 'client_id')
        indexes = [models.Index(fields=['session', 'at'])]
        ordering = ('at', 'id')


class ProctorDraft(models.Model):
    session = models.ForeignKey(ProctorSession, verbose_name=_('session'), related_name='drafts', on_delete=CASCADE)
    problem = models.ForeignKey(Problem, verbose_name=_('problem'), related_name='+', on_delete=CASCADE)
    language = models.ForeignKey(Language, verbose_name=_('language'), related_name='+', null=True, blank=True,
                                 on_delete=SET_NULL)
    text = models.TextField(verbose_name=_('draft text'), blank=True, default='')
    version = models.PositiveIntegerField(verbose_name=_('version'), default=0)
    updated_at = models.DateTimeField(verbose_name=_('last updated'), auto_now=True)

    class Meta:
        verbose_name = _('proctored draft')
        verbose_name_plural = _('proctored drafts')
        unique_together = ('session', 'problem')


class ProctorOps(models.Model):
    draft = models.ForeignKey(ProctorDraft, verbose_name=_('draft'), related_name='ops', on_delete=CASCADE)
    version = models.PositiveIntegerField(verbose_name=_('version'))
    started_at = models.DateTimeField(verbose_name=_('start time'))
    ops = models.TextField(verbose_name=_('operations (JSON)'))

    class Meta:
        verbose_name = _('draft operation batch')
        verbose_name_plural = _('draft operation batches')
        unique_together = ('draft', 'version')
        ordering = ('draft', 'version')


class ProctorOverride(models.Model):
    contest = models.ForeignKey(Contest, verbose_name=_('contest'), related_name='proctor_overrides', on_delete=CASCADE)
    user = models.ForeignKey(Profile, verbose_name=_('user'), related_name='+', on_delete=CASCADE)
    feature = models.CharField(verbose_name=_('feature'), max_length=20, choices=ProctorFeature.choices)
    enabled = models.BooleanField(verbose_name=_('enabled'))
    reason = models.CharField(verbose_name=_('reason'), max_length=255, blank=True, default='')
    set_by = models.ForeignKey(Profile, verbose_name=_('set by'), related_name='+', null=True, on_delete=SET_NULL)
    set_at = models.DateTimeField(verbose_name=_('set at'), auto_now=True)

    class Meta:
        verbose_name = _('proctoring override')
        verbose_name_plural = _('proctoring overrides')
        unique_together = ('contest', 'user', 'feature')
