import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import unescape

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, RequestDataTooBig
from django.db import transaction
from django.db.models import Count, Max, Q, prefetch_related_objects
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views import View
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.views.generic.detail import SingleObjectMixin

from judge.models import ContestParticipation, ProctorDraft, ProctorEvent, ProctorSession, effective_features
from judge.utils.proctoring import CutHistory, DraftMismatch, ProctorRangeError, SubmissionRejected, apply_ops, \
    get_active_session, integer, log_offline, needs_code, proctor_home_url, require, start_session, unread_count, \
    utf16_length, validate_op
from judge.views.contests import contest_statements
from judge.views.problem import ProblemDeleted, ProblemMixin, ProblemSubmitMixin
from judge.views.submission import SubmissionTestCaseQuery


def in_exam(participation, contest):
    return participation and participation.contest.key == contest and participation.is_proctored


@login_required
@require_http_methods(['GET', 'POST'])
def start(request, contest):
    participation = request.participation
    if not in_exam(participation, contest):
        return redirect('contest_view', contest)
    features = effective_features(participation.contest, request.profile)
    message = None
    if request.method == 'POST':
        if getattr(request.user, 'is_impersonate', False) or request.headers.get('Authorization'):
            return HttpResponseForbidden()
        message = start_session(request, participation, features)
        if not message:
            return redirect(proctor_home_url(participation.contest))
    active = get_active_session(request, participation)
    return render(request, 'proctor/start.html', {
        'title': _('Exam session'),
        'contest': participation.contest,
        'end_time': participation.end_time,
        'features': features, 'active': active,
        'needs_code': needs_code(features, active), 'code_error': message,
        'existing': ProctorSession.objects.filter(participation=participation).exists(),
    })


def error(message, status):
    return JsonResponse({'error': message}, status=status)


def submission_stats(participation, problem=None):
    submissions = participation.submissions.filter(submission__user=participation.user)
    if problem:
        submissions = submissions.filter(problem__problem=problem)
    rows = submissions.values('problem__problem_id').annotate(
        latest=Max('submission_id'), used=Count('pk', filter=~Q(submission__status='IE')),
        solved=Count('pk', filter=Q(submission__result='AC')),
    )
    return {row['problem__problem_id']: row for row in rows}


def progress(stats, limit):
    state = None
    if stats:
        state = 'solved' if stats['solved'] else 'attempted'
    return dict(state=state, submissions_left=None if limit is None else max(0, limit - stats.get('used', 0)))


def room_languages(problems):
    groups = {p.pk: list(p.usable_languages.filter(file_only=False)) for p in problems}
    languages = {lang.pk: lang for group in groups.values() for lang in group}
    prefetch_related_objects(list(languages.values()), 'runtimeversion_set')
    options = {}
    for lang in languages.values():
        info = lang.info or unescape(render_to_string('runtime-version-fragment.html', {
            'runtime_versions': lang.runtime_versions(),
        }))
        options[lang.pk] = dict(id=lang.pk, name=lang.name, ace=lang.ace, template=lang.template, info=info)
    return {pk: [options[lang.pk] for lang in group] for pk, group in groups.items()}


def room_problem(problem, label, profile, draft, stats, languages):
    ids = [language['id'] for language in languages]
    preferred = [draft.language_id if draft else None, profile.language_id]
    language = next((pk for pk in preferred + ids if pk in ids), None)
    return dict(
        code=problem.code, label=label, name=problem.i18n_name or problem.name, points=problem.points,
        time_limit=problem.time_limit, memory_limit=problem.memory_limit, max_submissions=problem.max_submissions,
        languages=languages, language=language, latest=stats.get('latest'),
        draft=dict(text=draft.text, version=draft.version, language=draft.language_id) if draft else None,
        run_url=reverse('problem_run_code', args=[problem.code]),
        normal_url=reverse('problem_submit', args=[problem.code]),
        submit_url=reverse('contest_proctor_submit', args=[profile.current_contest.contest.key, problem.code]),
        **progress(stats, problem.max_submissions),
    )


@login_required
@require_GET
def workspace(request, contest):
    participation = request.participation
    if not in_exam(participation, contest):
        return redirect('contest_view', contest)
    session = get_active_session(request, participation)
    features = effective_features(participation.contest, request.profile)
    if not session or session.finished_at or needs_code(features, session):
        return redirect('contest_proctor_start', contest)
    session.workspace_seen = timezone.now()
    session.save(update_fields=['workspace_seen'])

    exam = participation.contest
    context = contest_statements(request, exam)
    exam_problems = context['contest_problems']
    prefetch_related_objects(exam_problems, 'data_files')
    languages = room_languages(exam_problems)
    drafts = {draft.problem_id: draft for draft in session.drafts.all()}
    stats = submission_stats(participation)
    problems = [
        room_problem(problem, exam.get_label_for_problem(index), request.profile, drafts.get(problem.pk),
                     stats.get(problem.pk, {}), languages[problem.pk])
        for index, problem in enumerate(exam_problems)
    ]
    context.update(title=exam.name, contest=exam, ACE_URL=settings.ACE_URL, ignore_user_script=True, room=dict(
        ace_theme=request.profile.ace_theme, light_theme=settings.ACE_DEFAULT_LIGHT_THEME,
        dark_theme=settings.ACE_DEFAULT_DARK_THEME,
        session=session.pk, problems=problems, now=milliseconds(timezone.now()),
        leave_count=session.leave_count, features=features, contest_url=exam.get_absolute_url(),
        finish_url=reverse('contest_proctor_finish', args=[contest]),
        end_time=milliseconds(participation.end_time), sync_url=reverse('contest_proctor_sync', args=[contest]),
        result_url=reverse('contest_proctor_result', args=[contest, 0]),
        devtools_url=static('proctor/devtools.js'),
        statements_url=reverse('contest_proctor_statements', args=[contest]) if features['protect_statement'] else None,
    ))
    return render(request, 'proctor/workspace.html', context)


# POST only, so that opening the address in a tab does not show the problems.
@login_required
@require_POST
def statements(request, contest):
    participation = request.participation
    if not in_exam(participation, contest):
        return error('session', 403)
    session = get_active_session(request, participation)
    features = effective_features(participation.contest, request.profile)
    if not session or session.finished_at or needs_code(features, session):
        return error('session', 403)
    context = contest_statements(request, participation.contest)
    prefetch_related_objects(context['contest_problems'], 'data_files')
    return JsonResponse({
        problem.code: render_to_string('proctor/statement.html', dict(context, problem=problem), request=request)
        for problem in context['contest_problems']
    })


class Result(SubmissionTestCaseQuery):
    http_method_names = ['get']

    def get(self, request, contest, submission):
        participation = request.participation
        if not in_exam(participation, contest) or not get_active_session(request, participation):
            return error('session', 403)
        self.object = self.get_object(self.get_queryset().filter(user=request.profile,
                                                                 contest__participation=participation))
        html = render_to_string(self.template_name, self.get_context_data(), request=request)
        stats = submission_stats(participation, self.object.problem).get(self.object.problem_id, {})
        return JsonResponse(dict(graded=self.object.is_graded, html=html,
                                 **progress(stats, self.object.contest.problem.max_submissions)))


class Submit(LoginRequiredMixin, ProblemMixin, ProblemSubmitMixin, SingleObjectMixin, View):
    http_method_names = ['post']

    def post(self, request, contest, problem):
        if request.participation is None:
            return error('ended', 409)
        if not in_exam(request.participation, contest):
            raise Http404
        try:
            self.object = self.get_object()
        except ProblemDeleted:
            raise Http404
        if self.contest_problem is None:
            raise Http404
        form = self.get_submit_form()
        if not form.is_valid():
            return error(next(iter(form.errors.values()))[0], 400)
        try:
            self.check_submission(request, form)
            submission = self.create_submission(request, form)
        except DraftMismatch as exc:
            return JsonResponse({'error': exc.message, 'code': 'draft'}, status=403)
        except SubmissionRejected as exc:
            return error(exc.message, 403 if exc.status == 200 else exc.status)
        except PermissionDenied:
            return error(_('You are not allowed to submit to this problem.'), 403)
        return JsonResponse({'submission_id': submission.pk})


def milliseconds(value):
    return int(value.timestamp() * 1000)


def epoch(value):
    return integer(value, 253402300799999)


class Clock:
    def __init__(self, session, now, client_now):
        self.start = session.started_at
        self.now = now
        self.client_now = epoch(client_now)

    def convert(self, value):
        delta = min(epoch(value) - self.client_now, 0)
        if delta < (self.start - self.now).total_seconds() * 1000:
            return self.start
        return self.now + timedelta(milliseconds=delta)


def page(value):
    require(isinstance(value, str) and len(value) <= 100)
    value.encode()
    return value


def problem_for(problems, code):
    require(isinstance(code, str) and code in problems)
    return problems[code]


def parse_event(item, problems, clock):
    require(isinstance(item, dict))
    client_id = item['id']
    require(isinstance(client_id, str) and re.fullmatch('[A-Za-z0-9-]{1,36}', client_id))
    require(item['kind'] in ('switch', 'leave', 'glance', 'paste_blocked', 'fullscreen_exit',
                             'signal_mismatch', 'idle'))
    data = item.get('data', {})
    require(isinstance(data, dict) and 'closed' not in data)
    serialized = json.dumps(data, ensure_ascii=False, allow_nan=False)
    require(len(serialized) <= 500)
    serialized.encode()
    at = clock.convert(item['at'])
    end = item.get('end')
    if end is not None:
        end = clock.convert(end)
        require(item['end'] >= item['at'])
    problem = problem_for(problems, item['problem']) if item.get('problem') is not None else None
    return ProctorEvent(client_id=client_id, kind=item['kind'], at=at, ended_at=end, received_at=clock.now,
                        from_page=page(item.get('from', '')), to_page=page(item.get('to', '')),
                        data=data, problem=problem)


def parse_state(state, clock):
    require(isinstance(state, dict) and state['value'] in ('active', 'away'))
    return state['value'], clock.convert(state['at']), page(state['page'])


@dataclass
class Batch:
    version: int
    language: int | None
    started_at: datetime
    ops: list
    length: int
    text: str | None = None
    inserts: tuple = ()

    def validate_edits(self, session, problem, history):
        draft = session.drafts.filter(problem=problem).first()
        if not self.ops or self.version != (draft.version if draft else 0):
            return
        others = list(session.drafts.exclude(problem=problem).values_list('text', flat=True))
        others += [text.replace('\r\n', '\n').replace('\r', '\n') for text in
                   problem.usable_languages.filter(file_only=False).values_list('template', flat=True)]
        try:
            self.text, inserts = apply_ops(draft.text if draft else '', self.ops, others, history=history)
        except ProctorRangeError:
            return
        self.inserts = tuple(inserts)
        integer(self.version + 1)

    def is_resend(self, draft):
        if self.version != draft.version - 1:
            return False
        # Database text comparisons can be case insensitive.
        last = draft.ops.filter(version=draft.version).first()
        return last and json.loads(last.ops) == self.ops


def parse_batches(session, items, problems, clock):
    require(isinstance(items, list))
    batches = {}
    history = CutHistory(session)
    count = 0
    for item in items:
        require(isinstance(item, dict) and isinstance(item['ops'], list))
        problem = problem_for(problems, item['problem'])
        require(problem not in batches)
        count += len(item['ops'])
        require(count <= 5000)
        for op in item['ops']:
            validate_op(op)
        integer(item['version'])
        integer(item['length'])
        language = item.get('language')
        if language is not None:
            require(problem.usable_languages.filter(pk=integer(language), file_only=False).exists())
        batch = Batch(item['version'], language, clock.convert(item['started_at']), item['ops'], item['length'])
        batch.validate_edits(session, problem, history)
        batches[problem] = batch
    return batches


def close_open_leaves(session, at, reason):
    for event in session.events.filter(kind='leave', ended_at=None, at__lte=at):
        event.ended_at = at
        event.data['closed'] = reason
        event.save(update_fields=['ended_at', 'data'])


def normalize_event(event, limit):
    if limit and event.ended_at and event.ended_at >= limit:
        event.ended_at = limit
        event.data['closed'] = 'no_return'
    if event.kind == 'glance' and event.ended_at and event.ended_at - event.at >= timedelta(seconds=2):
        event.kind = 'leave'


def record_event(session, event, limit):
    if limit and event.at >= limit:
        return
    existing = session.events.filter(client_id=event.client_id).first()
    if existing:
        if not event.ended_at or (existing.ended_at and 'closed' not in existing.data):
            return
        delayed = abs(existing.at - event.at) > timedelta(seconds=5)
        existing.at = min(existing.at, event.at) if delayed else event.at
        existing.ended_at = max(existing.at, event.ended_at)
        existing.to_page = event.to_page
        existing.data.pop('closed', None)
        if existing.kind == 'leave' and event.kind in ('glance', 'switch'):
            existing.kind = event.kind
        if delayed and existing.kind == 'glance':
            existing.kind = 'leave'
        normalize_event(existing, limit)
        existing.save()
        return

    normalize_event(event, limit)
    if event.kind == 'leave':
        close_open_leaves(session, event.at, 'seen')
        # An older opening message can arrive after the following absence.
        following = session.events.filter(kind='leave', at__gt=event.at).first()
        if following and not event.ended_at:
            event.ended_at = following.at
            event.data['closed'] = 'seen'
    event.session = session
    event.save()


def recount(session):
    counts = {'leave': 'leave_count', 'glance': 'glance_count', 'paste_blocked': 'paste_count',
              'fullscreen_exit': 'fullscreen_exits', 'signal_mismatch': 'mismatch_count'}
    for field in counts.values():
        setattr(session, field, 0)
    duration = timedelta()
    for kind, at, end in session.events.filter(kind__in=counts).values_list('kind', 'at', 'ended_at'):
        field = counts[kind]
        setattr(session, field, getattr(session, field) + 1)
        if kind == 'leave' and end:
            duration += end - at
    session.leave_seconds = integer(int(duration.total_seconds()))


def update_presence(session, now, events, state, limit):
    if not limit:
        log_offline(session, now)
        session.last_seen = now
    for event in events:
        record_event(session, event, limit)
    if limit:
        close_open_leaves(session, limit, 'no_return')
    elif state and (not session.state_at or state[1] > session.state_at):
        session.state, session.state_at, session.page = state
        if session.state == 'active':
            close_open_leaves(session, session.state_at, 'seen')
    if events or limit or state:
        recount(session)
    session.save()


def save_batch(session, problem, batch, now):
    draft, _ = ProctorDraft.objects.get_or_create(session=session, problem=problem)
    result = {'version': draft.version}
    if not batch.ops:
        draft.language_id = batch.language or draft.language_id
        draft.save(update_fields=['language'])
        return result
    if batch.is_resend(draft):
        return result
    if batch.text is None or utf16_length(batch.text) != batch.length:
        return dict(result, text=draft.text)

    draft.language_id = batch.language or draft.language_id
    draft.version += 1
    draft.text = batch.text
    draft.save()
    start = batch.started_at
    draft.ops.create(version=draft.version, started_at=start, ops=json.dumps(batch.ops, separators=(',', ':')))
    for elapsed, source, length, known in batch.inserts:
        session.events.create(kind='restore' if source == 'r' else 'bulk_insert', problem=problem,
                              at=min(now, start + timedelta(milliseconds=elapsed)), received_at=now,
                              data={'source': source, 'length': length, 'known': known})
    return {'version': draft.version}


def update_features(session, features, now):
    old = session.applied_features
    changes = {key: [old.get(key), value] for key, value in features.items() if old.get(key) != value}
    if changes:
        session.events.create(kind='settings', at=now, received_at=now, data=changes)
        session.applied_features = features
        session.save(update_fields=['applied_features'])


@transaction.atomic
def process_sync(request, contest):
    profile = request.profile
    participation = get_object_or_404(ContestParticipation.objects.select_related('contest'), contest__key=contest,
                                      user=profile, virtual=ContestParticipation.LIVE)
    session = get_active_session(request, participation, lock=True)
    if not session:
        return error('session', 409)
    if session.finished_at:
        return JsonResponse({'status': 'ended'})
    now = timezone.now()
    payload = json.loads(request.body)
    require(isinstance(payload, dict))
    clock = Clock(session, now, payload['now'])
    features = effective_features(participation.contest, profile)
    if not features['enabled']:
        update_features(session, features, now)
        return JsonResponse({'status': 'off', 'features': features})
    limit = participation.end_time if now >= participation.end_time else None
    if not limit and profile.current_contest_id != participation.pk:
        update_features(session, features, now)
        return JsonResponse({'error': 'left', 'disqualified': participation.is_disqualified}, status=409)

    items = payload.get('events', [])
    require(isinstance(items, list) and len(items) <= 100)
    problems = {}
    if items or payload.get('batches'):
        problems = {p.code: p for p in participation.contest.problems.only('code', 'storage')}
    events = [parse_event(item, problems, clock) for item in items]
    state = parse_state(payload['state'], clock) if 'state' in payload and not limit else None
    batches = {} if limit else parse_batches(session, payload.get('batches', []), problems, clock)
    update_features(session, features, now)
    if not limit and 'batches' in payload:
        session.workspace_seen = now
    update_presence(session, now, events, state, limit)
    if limit:
        return JsonResponse({'status': 'ended'})

    drafts = {problem.code: save_batch(session, problem, batch, now) for problem, batch in batches.items()}
    response = dict(now=milliseconds(now), end_time=milliseconds(participation.end_time), features=features,
                    leave_count=session.leave_count,
                    unread=unread_count(request, features), drafts=drafts)
    if any('text' in draft for draft in drafts.values()):
        return JsonResponse(dict(response, error='conflict'), status=409)
    return JsonResponse(dict(response, status='ok'))


@login_required
@require_POST
def sync(request, contest):
    try:
        return process_sync(request, contest)
    except (ValueError, KeyError, RecursionError, RequestDataTooBig):
        return error('invalid', 400)


def normalized(text):
    return (text or '').replace('\r\n', '\n').replace('\r', '\n').strip()


def finish_rows(part, session):
    drafts = {draft.problem_id: normalized(draft.text) for draft in session.drafts.all()}
    scores = part.submissions.filter(submission__user=part.user).values('problem_id').annotate(
        points=Max('points'), submissions=Count('pk'), latest=Max('submission_id'),
    )
    stats = {row['problem_id']: row for row in scores}
    sources = dict(part.submissions.filter(submission_id__in=[row['latest'] for row in stats.values()])
                   .values_list('problem_id', 'submission__source__source'))
    problems = part.contest.contest_problems.select_related('problem').order_by('order')
    for index, cp in enumerate(problems):
        draft = drafts.get(cp.problem_id)
        changed = bool(draft and draft != normalized(sources.get(cp.pk)))
        if changed:
            templates = cp.problem.usable_languages.values_list('template', flat=True)
            changed = all(draft != normalized(text) for text in templates)
        row = stats.get(cp.pk, {})
        yield dict(code=cp.problem.code, label=part.contest.get_label_for_problem(index), name=cp.problem.name,
                   points=row.get('points', 0), max_points=cp.points, submissions=row.get('submissions', 0),
                   unsubmitted=changed)


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def finish(request, contest):
    part = get_object_or_404(ContestParticipation, contest__key=contest, user=request.profile,
                             virtual=ContestParticipation.LIVE)
    session = get_active_session(request, part, lock=request.method == 'POST')
    if not session or getattr(request.user, 'is_impersonate', False):
        return error(_('This browser has no active exam session.'), 403)
    if not session.finished_at or request.method == 'GET':
        if (request.participation != part or not part.is_proctored or session.finished_at or
                timezone.now() >= part.end_time):
            return error(_('The exam is no longer active.'), 409)
        if request.method == 'GET':
            return JsonResponse({'rows': list(finish_rows(part, session))})
        session.finished_at = timezone.now()
        close_open_leaves(session, session.finished_at, 'finish')
        recount(session)
        session.save()
        session.events.create(kind='finish', at=session.finished_at)
        request.profile.remove_contest()
    return JsonResponse(dict(status='finished', finished_at=timezone.localtime(session.finished_at).strftime('%H:%M'),
                             url=part.contest.get_absolute_url()))
