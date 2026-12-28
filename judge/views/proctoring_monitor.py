import json
from collections import Counter, defaultdict
from datetime import timedelta

import pyotp
from django.conf import settings
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.views.generic import DetailView, View
from reversion import revisions

from judge.models import Contest, ContestParticipation, ProctorEvent, ProctorFeature, ProctorOverride, ProctorRoom, \
    ProctorSession, make_notification
from judge.utils import proctoring_report as report
from judge.utils.proctoring import integer, require, room_totp
from judge.utils.views import TitleMixin
from judge.views.contests import ContestMixin
from judge.views.proctoring import milliseconds

FEATURES = dict(ProctorFeature.choices)
COUNTERS = dict(leave_count='enabled', leave_seconds='enabled', glance_count='enabled', paste_count='lock_clipboard',
                fullscreen_exits='fullscreen', mismatch_count='extension_check')


def clock(value):
    return timezone.localtime(value).strftime('%H:%M:%S') if value else '—'


def elapsed(seconds):
    return '%d:%02d' % divmod(int(seconds), 60)


def problem_labels(contest):
    label = contest.get_label_for_problem
    return {problem.problem.code: label(index) for index, problem in
            enumerate(contest.contest_problems.select_related('problem').order_by('order'))}


def live(contest):
    return ContestParticipation.objects.filter(contest=contest, virtual=0).select_related(
        'user__user', 'contest', 'proctor_session',
    )


def defaults(contest):
    return {key: getattr(contest, 'proctor_' + key) for key in FEATURES}


def student(part, features, own, changes, labels, now):
    session = getattr(part, 'proctor_session', None)
    current = dict(features, **own)
    current['enabled'] &= features['enabled']
    periods = list(report.off_periods(session, changes, current, now)) if session else []
    off = Counter()
    for period in periods:
        off[period['feature']] += period['seconds']
    state = report.status(session, now) if session else 'not started'
    since = None
    if state == 'finished':
        since = session.finished_at
    elif state == 'away':
        since = session.state_at
    elif state == 'offline':
        since = session.last_seen or session.started_at
    row = dict(id=part.pk, username=part.user.username, name=part.user.display_name, status=state,
               since=clock(since) if since else '', ip=session.ip or '' if session else '',
               page=report.page_name(session.page, labels.get(session.page.partition(':')[2])) if session else '',
               overrides=own,
               detail=reverse('contest_proctor_detail', args=[part.contest.key, part.pk]))
    for key, feature in COUNTERS.items():
        row[key] = dict(value=getattr(session, key, 0), enabled=current['enabled'] and current[feature],
                        off=round(off[feature], 3))
    return row, periods


def monitor_data(contest):
    own = defaultdict(dict)
    for user, feature, value in contest.proctor_overrides.values_list('user_id', 'feature', 'enabled'):
        own[user][feature] = value
    changes = defaultdict(list)
    for event in ProctorEvent.objects.filter(session__participation__contest=contest, kind='settings'):
        changes[event.session_id].append(event)
    now = timezone.now()
    features = defaults(contest)
    labels = problem_labels(contest)
    rows = []
    for part in live(contest):
        session = getattr(part, 'proctor_session', None)
        history = changes[session.pk] if session else []
        rows.append(student(part, features, own[part.user_id], history, labels, now)[0])
    return dict(features=features, rows=rows)


class TeacherView(TitleMixin, ContestMixin, DetailView):
    http_method_names = ['get']

    def get_title(self):
        return _('%s Proctoring') % self.object.name

    def get_content_title(self):
        return self.object.name

    def dispatch(self, request, *args, **kwargs):
        request.no_profile_update = True
        if not request.user.is_authenticated:
            raise Http404
        self.object = get_object_or_404(Contest, key=kwargs['contest'])
        if not self.can_edit or not self.object.is_accessible_by(request.user):
            raise Http404
        if 'participation' in kwargs:
            if kwargs['participation'] > 2147483647:
                raise Http404
            self.part = get_object_or_404(live(self.object), pk=kwargs['participation'])
        # ContestMixin.dispatch converts missing objects into HTML messages.
        return View.dispatch(self, request, *args, **kwargs)

    def get(self, request, **kwargs):
        return self.render_to_response(self.get_context_data(
            features={key: capfirst(str(label)) for key, label in FEATURES.items()},
            statuses={key: capfirst(label) for key, label in {
                'active': _('active'), 'away': _('away'), 'offline': _('offline'), 'ended': _('ended'),
                'not started': _('not started'), 'finished': _('finished'),
            }.items()},
        ))


class Monitor(TeacherView):
    template_name = 'proctor/monitor.html'

    def get_context_data(self, **kwargs):
        return super().get_context_data(initial=monitor_data(self.object), **kwargs)


class Data(TeacherView):
    def get(self, request, **kwargs):
        return JsonResponse(monitor_data(self.object))


def save_defaults(contest, user, features):
    changed = []
    for key, value in features.items():
        field = 'proctor_' + key
        if getattr(contest, field) != value:
            setattr(contest, field, value)
            changed.append(field)
    if changed:
        with revisions.create_revision():
            revisions.set_user(user)
            revisions.set_comment(_('Changed monitoring features'))
            contest.save(update_fields=changed)


def save_individual(contest, profile, payload):
    ids = payload['participations']
    require(isinstance(ids, list) and ids)
    for pk in ids:
        require(integer(pk))
    users = list(live(contest).filter(pk__in=ids).values_list('user_id', flat=True))
    require(len(users) == len(ids))
    overrides = contest.proctor_overrides.filter(user_id__in=users)
    if 'clear' in payload:
        require(set(payload) == {'participations', 'clear'} and payload['clear'] is True)
        overrides.delete()
        return
    reason = payload.get('reason', '')
    require(isinstance(reason, str) and len(reason) <= 255 and '\x00' not in reason)
    reason.encode()
    for key, value in payload['features'].items():
        if value is None:
            overrides.filter(feature=key).delete()
            continue
        for user in users:
            ProctorOverride.objects.update_or_create(contest=contest, user_id=user, feature=key, defaults=dict(
                enabled=value, set_by=profile, reason=reason,
            ))


def update_settings(request, contest):
    require(request.content_type == 'application/json')
    payload = json.loads(request.body)
    require(isinstance(payload, dict))
    individual = 'participations' in payload
    allowed = {'features', 'participations', 'reason', 'clear'} if individual else {'features'}
    require(payload.keys() <= allowed)
    features = payload.get('features')
    if 'clear' not in payload:
        require(isinstance(features, dict) and features and features.keys() <= FEATURES.keys())
        require(all(type(v) is bool or (individual and v is None) for v in features.values()))
    if individual:
        save_individual(contest, request.profile, payload)
    else:
        save_defaults(contest, request.user, features)


class Settings(TeacherView):
    http_method_names = ['post']

    def post(self, request, **kwargs):
        try:
            with transaction.atomic():
                update_settings(request, self.object)
        except (ValueError, RecursionError):
            return JsonResponse({'error': _('Invalid monitoring settings.')}, status=400)
        return JsonResponse(monitor_data(self.object))


def signal(data):
    kind, detail = (data[key] if isinstance(data.get(key), str) else '' for key in ('type', 'detail'))
    text = {
        'element': _('Something was added to the page, possibly by a browser extension'),
        'override': _('Browser functions used for monitoring were changed'),
        'size': _('The page changed size in full screen, possibly because a side panel was opened'),
        'frames': _('The page stopped updating while it was open'),
        'screenshot': _('The screenshot key was pressed'),
        'devtools': _('Developer tools were opened'),
    }.get(kind, kind)
    return ': '.join(filter(None, (text, detail)))


def is_template(event):
    # Only text that sync matched against the site's own templates is known.
    return event.kind == 'bulk_insert' and event.data.get('source') == 't' and event.data.get('known') is True


def description(event):
    data = event.data
    if event.kind == 'settings':
        return ', '.join('%s %s' % (capfirst(FEATURES[key]), _('On') if pair[1] else _('Off'))
                         for key, pair in data.items() if key in FEATURES)
    if event.kind == 'signal_mismatch':
        return signal(data)
    if type(data.get('length')) is int:
        return _('Length: %s') % data['length']
    return ''


def problems(part, session, edits, events):
    inserts = defaultdict(list)
    for event in events:
        if event.kind in ('bulk_insert', 'restore'):
            inserts[event.problem_id].append(event)
    drafts = {d.problem_id: d for d in session.drafts.prefetch_related('ops')}
    submissions = defaultdict(list)
    for item in part.submissions.select_related('submission').order_by('submission__date'):
        submissions[item.submission.problem_id].append(item)
    problems = part.contest.contest_problems.select_related('problem').order_by('order')
    for index, cp in enumerate(problems):
        draft = drafts.get(cp.problem_id)
        metrics = dict(snapshots=[])
        ops = report.replay(draft, metrics) if draft else []
        edits.extend(ops)
        if draft:
            metrics.update(report.typing_metrics(ops, inserts[cp.problem_id]))
        largest = max((len(op[3]) for at, op, known in ops if op[1] != 'c'), default=0)
        known = next((i['known'] for i in metrics.get('large_inserts', []) if i['length'] == largest), None)
        yield dict(problem=cp.problem, label=part.contest.get_label_for_problem(index), draft=draft,
                   metrics=metrics, largest=largest, known=known, submissions=submissions[cp.problem_id])


class Detail(TeacherView):
    template_name = 'proctor/detail.html'

    def get_context_data(self, **kwargs):
        part = self.part
        own = list(self.object.proctor_overrides.filter(user=part.user).select_related('set_by__user'))
        session = getattr(part, 'proctor_session', None)
        events = list(session.events.all()) if session else []
        changes = [e for e in events if e.kind == 'settings']
        row, periods = student(part, defaults(self.object), {o.feature: o.enabled for o in own},
                               changes, problem_labels(self.object), timezone.now())
        delete_after = self.object.end_time + timedelta(days=settings.PROCTOR_RETENTION_DAYS)
        context = super().get_context_data(row=row, session=session, own=own, periods=periods, clock=clock,
                                           can_reopen=session and session.finished_at and not part.ended,
                                           elapsed=elapsed, delete_after=delete_after, **kwargs)
        if not session:
            return context
        edits = []
        tasks = list(problems(part, session, edits, events))
        labels = {task['problem'].pk: task['label'] for task in tasks}
        hidden = ('leave', 'idle', 'switch', 'offline', 'glance')
        other = [e for e in events if e.kind not in hidden and not is_template(e)]
        context.update(log=report.movement_log(events, labels, edits), tasks=tasks, timeline=other,
                       kinds={e.kind: capfirst(e.get_kind_display()) for e in other}, labels=labels,
                       description=description,
                       takeovers=sum(e.kind == 'takeover' for e in events), ACE_URL=settings.ACE_URL,
                       theme=dict(ace=self.request.profile.ace_theme, dark=settings.ACE_DEFAULT_DARK_THEME,
                                  light=settings.ACE_DEFAULT_LIGHT_THEME))
        return context


class Playback(TeacherView):
    def get(self, request, problem, **kwargs):
        session = getattr(self.part, 'proctor_session', None)
        if not session:
            raise Http404
        draft = get_object_or_404(session.drafts.select_related('language'), problem__code=problem)
        batches = []
        metrics = dict(snapshots=[])
        report.replay(draft, metrics, batches)
        marks = []
        for event in session.events.filter(kind__in=['leave', 'paste_blocked']):
            if event.kind == 'leave' or event.problem_id in (None, draft.problem_id):
                marks.append(dict(at=milliseconds(event.at), kind=event.kind,
                                  label='%s %s' % (clock(event.at), event.get_kind_display())))
        for item in self.part.submissions.filter(problem__problem=draft.problem_id).select_related('submission'):
            date = item.submission.date
            marks.append(dict(at=milliseconds(date), kind='submission', label='%s %s' % (clock(date), _('Submission'))))
        return JsonResponse(dict(language=draft.language.ace if draft.language else 'text',
                                 start=milliseconds(session.started_at), batches=batches, final=draft.text,
                                 marks=sorted(marks, key=lambda m: m['at']),
                                 incomplete=metrics.get('incomplete', False)))


class Code(TeacherView):
    template_name = 'proctor/code.html'

    def get_title(self):
        return _('Room code')


class CodeData(TeacherView):
    def get(self, request, **kwargs):
        totp = room_totp(self.object)
        now = timezone.now()
        return JsonResponse(dict(code=totp.at(now), remaining_ms=60000 - milliseconds(now) % 60000),
                            headers={'Cache-Control': 'no-store'})


class Rotate(TeacherView):
    http_method_names = ['post']

    def post(self, request, **kwargs):
        ProctorRoom.objects.update_or_create(contest=self.object, defaults={'key': pyotp.random_base32()})
        return redirect('contest_proctor_code', self.object.key)


class Reopen(TeacherView):
    http_method_names = ['post']

    @transaction.atomic
    def post(self, request, **kwargs):
        session = get_object_or_404(ProctorSession.objects.select_for_update(), participation=self.part,
                                    finished_at__isnull=False)
        now = timezone.now()
        if now >= self.part.end_time:
            raise Http404
        session.finished_at = session.workspace_seen = session.last_seen = None
        session.save(update_fields=['finished_at', 'workspace_seen', 'last_seen'])
        session.events.create(kind='reopen', at=now, data={'by': request.user.username})
        transaction.on_commit(lambda: make_notification(
            [self.part.user_id], _('Your exam has been reopened.'), body=self.object.name,
            url=self.object.get_absolute_url(), data={'contest': self.object.pk},
        ))
        return redirect('contest_proctor_detail', self.object.key, self.part.pk)
