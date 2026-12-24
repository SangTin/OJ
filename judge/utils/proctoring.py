import json
import secrets
from datetime import timedelta
from functools import cached_property

import pyotp
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _

from judge.models import ContestParticipation, ProctorOps, ProctorRoom, ProctorSession, effective_features, \
    make_notification


class ProctorInputError(ValueError):
    pass


class ProctorRangeError(ProctorInputError):
    pass


def require(condition):
    if not condition:
        raise ProctorInputError


def integer(value, maximum=2147483647):
    require(type(value) is int and 0 <= value <= maximum)
    return value


def _units(text):
    return text.encode('utf-16-le', 'surrogatepass')


def utf16_length(text):
    return len(_units(text)) // 2


def validate_op(op, size=None):
    require(isinstance(op, list) and len(op) in (4, 5))
    integer(op[0], 86400000)
    if op[1] == 'c':
        require(len(op) == 4)
        end = max(integer(op[2]), integer(op[3]))
        if size is not None and end > size:
            raise ProctorRangeError
        return
    end = integer(op[1]) + integer(op[2])
    require(isinstance(op[3], str) and '\r' not in op[3])
    require(len(op) == 4 or op[4] in ('', 'p', 't', 'r', 'u'))
    if size is not None and end > size:
        raise ProctorRangeError


def _contains(buf, value):
    # A byte match between code units is not a text match.
    index = buf.find(value)
    while index >= 0 and index % 2:
        index = buf.find(value, index + 1)
    return index >= 0


class CutHistory:
    def __init__(self, session):
        self.session = session

    @cached_property
    def fragments(self):
        removed = []
        previous = None
        for batch in ProctorOps.objects.filter(draft__session=self.session).iterator():
            if previous != batch.draft_id:
                text = ''
                previous = batch.draft_id
            text, _ = apply_ops(text, json.loads(batch.ops), removed=removed)
        return removed


def apply_ops(text, ops, other_texts=(), *, history=None, removed=None):
    require(isinstance(text, str) and isinstance(ops, list))
    buf = bytearray(_units(text))
    deleted = []
    inserts = []
    for op in ops:
        validate_op(op, len(buf) // 2)
        if op[1] == 'c':
            continue
        ms, pos, count, value = op[:4]
        start, stop = pos * 2, (pos + count) * 2
        raw = _units(value)
        if len(value) > 40:
            known = (_contains(buf, raw) or any(_contains(part, raw) for part in deleted) or
                     any(value in other for other in other_texts) or
                     (history is not None and any(_contains(part, raw) for part in history.fragments)))
            inserts.append((ms, op[4] if len(op) == 5 else '', len(value), known))
        if count > 40:
            deleted.append(buf[start:stop])
        buf[start:stop] = raw
    try:
        result = buf.decode('utf-16-le')
    except UnicodeDecodeError as exc:
        raise ProctorInputError from exc
    require(len(result) <= 65536)
    if removed is not None:
        removed.extend(deleted)
    return result, inserts


def room_totp(contest):
    room, _created = ProctorRoom.objects.get_or_create(contest=contest, defaults={'key': pyotp.random_base32})
    return pyotp.TOTP(room.key, interval=60)


def needs_code(features, active):
    return features['require_code'] and (not active or not active.workspace_seen or
                                         active.workspace_seen < timezone.now() - timedelta(minutes=2))


def increment(key, timeout):
    cache.add(key, 0, timeout)
    return cache.incr(key)


def check_code(part, session, code, now):
    minute = int(now.timestamp()) // 60
    if increment(f'proctor_tries:{part.pk}:{minute}', 120) > 5:
        return _('Too many attempts. Wait for the next minute.')
    totp = room_totp(part.contest)
    if constant_time_compare(code, totp.at(now)) | constant_time_compare(code, totp.at(now, -1)):
        return
    if session:
        session.events.create(kind='code_failed', at=now)
    else:
        increment(f'proctor_failures:{part.pk}', max(1, int((part.end_time - now).total_seconds())))
    return _('Incorrect room code.')


def notify_takeover(part):
    contest = part.contest
    make_notification(contest.editor_ids, _('%s moved the exam to another browser.') % part.user.username,
                      url=reverse('contest_proctor_detail', args=[contest.key, part.pk]), popup=False)


def locked(part):
    if not part or not part.contest.proctor_enabled or not part.is_proctored:
        return False
    session = getattr(part, 'proctor_session', None)
    return bool(session and not session.finished_at)


def exam_notifications(request, active_features=None):
    part = getattr(request, 'participation', None)
    if active_features is None:
        if not locked(part):
            return None
        active_features = effective_features(part.contest, request.profile)
    if active_features['quiet_notifications']:
        return request.profile.notifications.filter(data__contest=part.contest_id)


def unread_count(request, active_features=None):
    notifications = exam_notifications(request, active_features)
    if notifications is None:
        return request.profile.unread_notification_count
    return notifications.filter(read=False).count()


def session_key(participation):
    return 'proctor_%s' % participation.pk


def get_active_session(request, participation, *, lock=False):
    token = request.session.get(session_key(participation))
    if not token or request.headers.get('Authorization'):
        return None
    sessions = ProctorSession.objects
    if lock:
        sessions = sessions.select_for_update()
    session = sessions.filter(participation=participation).first()
    if session and constant_time_compare(session.token, token):
        return session


def log_offline(session, now):
    if session.state == 'active' and session.last_seen and now - session.last_seen > timedelta(seconds=45):
        session.events.create(kind='offline', at=session.last_seen, ended_at=now, received_at=now)


@transaction.atomic
def start_session(request, participation, features):
    participation = ContestParticipation.objects.select_for_update().get(pk=participation.pk)
    session = ProctorSession.objects.select_for_update().filter(participation=participation).first()
    key = session_key(participation)
    if session and session.finished_at:
        return _('Your exam has ended.')
    active = session if session and constant_time_compare(session.token, request.session.get(key, '')) else None
    now = timezone.now()
    if needs_code(features, active):
        error = check_code(participation, session, request.POST.get('code', ''), now)
        if error:
            return error
    if active:
        session.workspace_seen = now
        session.save(update_fields=['workspace_seen'])
        return

    ip = request.META.get('REMOTE_ADDR') or None
    agent = request.META.get('HTTP_USER_AGENT', '')
    if session:
        log_offline(session, now)
        transaction.on_commit(lambda: notify_takeover(participation))
        kind = 'takeover'
        data = dict(ip=ip, user_agent=agent, previous_ip=session.ip, previous_user_agent=session.user_agent)
    else:
        session = ProctorSession(participation=participation, started_at=now)
        session.applied_features = features
        kind, data = 'start', {}

    session.token = secrets.token_urlsafe(32)
    session.ip = ip
    session.user_agent = agent
    session.workspace_seen = session.last_seen = session.state_at = now
    session.state = 'active'
    session.save()
    session.events.create(kind=kind, at=now, received_at=now, data=data)
    failures = f'proctor_failures:{participation.pk}'
    count = cache.get(failures)
    if count:
        session.events.create(kind='code_failed', at=now, data={'count': count})
        cache.delete(failures)
    request.session[key] = session.token


def proctor_home_url(contest):
    return reverse('contest_workspace', args=(contest.key,))


class SubmissionRejected(Exception):
    def __init__(self, title, message, status=200):
        super().__init__(message)
        self.title = title
        self.message = message
        self.status = status


class DraftMismatch(SubmissionRejected):
    pass


def check_proctored_submission(request, participation, problem, form):
    session = get_active_session(request, participation)
    if session and not session.finished_at and 'submission_file' not in form.files:
        draft = session.drafts.filter(problem=problem).first()
        source = form.cleaned_data['source'].replace('\r\n', '\n').replace('\r', '\n')
        if draft and source.strip() == draft.text.strip():
            return
    raise DraftMismatch(_('Submission rejected'), _('Submit your synced draft from the exam room.'), 403)
