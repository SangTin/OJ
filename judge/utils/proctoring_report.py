import json
import re
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from datetime import timedelta
from statistics import median

from django.db.models import Prefetch
from django.utils import timezone
from django.utils.translation import gettext as _

from judge.models import ProctorEvent, ProctorFeature, ProctorSession
from judge.utils.proctoring import apply_ops, utf16_length


def sessions(contest):
    return ProctorSession.objects.filter(participation__contest=contest).select_related(
        'participation__contest', 'participation__user__user',
    )


def timestamp(value):
    return value.isoformat() if value else None


def duration(event):
    return (event.ended_at - event.at).total_seconds() if event.ended_at else None


def status(session, now):
    if session.finished_at:
        return 'finished'
    if now >= session.participation.end_time:
        return 'ended'
    if not session.last_seen:
        return 'not started'
    if session.state == 'away':
        return 'away'
    if now - (session.last_seen or session.started_at) > timedelta(seconds=45):
        return 'offline'
    return session.state


def counters(session):
    counts = Counter()
    longest = 0
    for event in session.events.all():
        counts[event.kind] += 1
        if event.kind == 'leave':
            longest = max(longest, duration(event) or 0)
        if event.kind in ('bulk_insert', 'restore') and event.data.get('known') is False:
            counts['unknown'] += 1
    return dict(leave_count=session.leave_count, leave_seconds=session.leave_seconds, longest_leave_seconds=longest,
                glance_count=session.glance_count, blocked_paste_count=session.paste_count,
                fullscreen_exits=session.fullscreen_exits, mismatch_count=session.mismatch_count,
                takeover_count=counts['takeover'], offline_count=counts['offline'], idle_count=counts['idle'],
                large_insert_count=counts['bulk_insert'] + counts['restore'],
                unknown_large_insert_count=counts['unknown'])


def page(rows, arguments, item):
    limit, offset = arguments.get('limit', 50), arguments.get('offset', 0)
    rows = list(rows[offset:offset + limit + 1])
    return {'items': [item(row) for row in rows[:limit]],
            'next_offset': offset + limit if len(rows) > limit else None}


def summary(contest, arguments):
    now = timezone.now()
    disabled = defaultdict(list)
    for user_id, feature in contest.proctor_overrides.filter(enabled=False).values_list('user_id', 'feature'):
        disabled[user_id].append(feature)
    rows = []
    samples = defaultdict(list)
    logs = ProctorEvent.objects.only('session_id', 'kind', 'at', 'ended_at', 'data').order_by()
    for session in sessions(contest).prefetch_related(Prefetch('events', queryset=logs)):
        stats = counters(session)
        for key, value in stats.items():
            samples[key].append(value)
        participant = session.participation
        rows.append(dict(stats, username=participant.user.user.username, started_at=timestamp(session.started_at),
                         last_seen=timestamp(session.last_seen), status=status(session, now),
                         disabled_features=sorted(disabled[participant.user_id])))
    rows.sort(key=lambda row: (-row['unknown_large_insert_count'], -row['leave_seconds'], row['username']))
    return dict(page(rows, arguments, lambda row: row), key=contest.key, name=contest.name,
                proctored=contest.proctor_enabled, medians={key: median(values) for key, values in samples.items()})


def public_data(value):
    if isinstance(value, list):
        return [public_data(item) for item in value]
    if not isinstance(value, dict):
        return value
    private = ('ip', 'ipaddress', 'useragent', 'email', 'realname', 'firstname', 'lastname', 'fullname', 'token',
               'browser', 'password')
    return {key: public_data(item) for key, item in value.items()
            if not re.sub('[^a-z]', '', key.lower()).endswith(private)}


def event_item(event):
    return dict(kind=event.kind, at=timestamp(event.at), ended_at=timestamp(event.ended_at), seconds=duration(event),
                from_page=event.from_page, to_page=event.to_page, problem=event.problem.code if event.problem else None,
                data=public_data(event.data))


def events(session, arguments):
    return page(session.events.select_related('problem'), arguments, event_item)


def snapshots(count):
    if count <= 8:
        return set(range(count))
    return {round(i * (count - 1) / 7) for i in range(8)}


def clipped(key, text, limit=8000):
    result = {key: text[:limit]}
    if len(text) > limit:
        result['truncated'] = True
    return result


def replay(draft, report, playback=None):
    text = ''
    batches = list(draft.ops.all())
    selected = snapshots(len(batches))
    edits = []
    for index, batch in enumerate(batches):
        try:
            ops = json.loads(batch.ops)
            if batch.version != index + 1:
                raise ValueError
            text, inserts = apply_ops(text, ops)
        except (ValueError, RecursionError):
            report['incomplete'] = True
            break
        if playback is not None:
            playback.append(dict(at=int(batch.started_at.timestamp() * 1000), ops=ops))
        large = iter(inserts)
        for op in ops:
            at = batch.started_at + timedelta(milliseconds=op[0])
            known = next(large)[3] if op[1] != 'c' and len(op[3]) > 40 else None
            edits.append((at, op, known))
        if index in selected:
            at = edits[-1][0] if ops else batch.started_at
            report['snapshots'].append(dict(clipped('text', text), version=batch.version, at=timestamp(at)))
    if len(batches) != draft.version or (playback is not None and text != draft.text):
        report['incomplete'] = True
    report.update(clipped('final_text', text))
    return edits


def recorded_inserts(rows):
    # Sync also recognizes cuts from other batches and text in other drafts.
    recorded = defaultdict(deque)
    for event in rows:
        data = event.data
        recorded[data.get('source'), data.get('length')].append(data.get('known'))
    return recorded


def edit_metrics(edits, recorded):
    typed = deleted = pasted = jumps = 0
    first = last = previous_end = None
    large = []
    for at, op, known in edits:
        if op[1] == 'c':
            continue
        first = first or at
        last = at
        source = op[4] if len(op) == 5 else ''
        value = op[3]
        deleted += op[2]
        if not source:
            typed += len(value)
        if source == 'p':
            pasted += len(value)
        jumps += previous_end is not None and op[1] != previous_end
        previous_end = op[1] + utf16_length(value)
        if known is not None:
            flags = recorded[source, len(value)]
            large.append(dict(clipped('text', value, 500), at=timestamp(at), length=len(value), source=source,
                              known=flags.popleft() if flags else known))
    return dict(first_edit=timestamp(first), last_edit=timestamp(last), typed_chars=typed, deleted_chars=deleted,
                pasted_chars=pasted, cursor_jumps=jumps, large_inserts=large)


def timing(edits, typed):
    active = 0
    pauses = []
    for previous, current in zip(edits, edits[1:]):
        gap = (current[0] - previous[0]).total_seconds()
        if gap >= 30:
            pauses.append({'from': timestamp(previous[0]), 'seconds': gap})
        elif gap > 0:
            active += gap
    pauses.sort(key=lambda row: -row['seconds'])
    return dict(active_seconds=active, chars_per_minute=typed * 60 / active if active >= 60 else None,
                longest_pauses=pauses[:5])


def next_minute(events, edits):
    inserts = sorted((at, len(op[3])) for at, op, _ in edits if op[1] != 'c')
    times = [at for at, length in inserts]
    for event in events:
        if not event.ended_at:
            yield None, None
            continue
        start = bisect_left(times, event.ended_at)
        stop = bisect_left(times, event.ended_at + timedelta(seconds=60))
        lengths = [length for at, length in inserts[start:stop]]
        yield sum(lengths), max(lengths, default=0)


def after_absences(session, edits):
    leaves = list(session.events.filter(kind='leave'))
    return [dict(at=timestamp(event.at), seconds=duration(event), chars_added_next_60s=added)
            for event, (added, largest) in zip(leaves, next_minute(leaves, edits))]


def typing_metrics(edits, rows):
    metrics = edit_metrics(edits, recorded_inserts(rows))
    metrics.update(timing(edits, metrics['typed_chars']))
    return metrics


def typing(draft):
    report = {'snapshots': []}
    edits = replay(draft, report)
    rows = draft.session.events.filter(problem=draft.problem_id, kind__in=['bulk_insert', 'restore'])
    report.update(typing_metrics(edits, rows))
    report['after_absences'] = after_absences(draft.session, edits)
    submissions = draft.session.participation.submissions.filter(problem__problem=draft.problem_id)
    report['submissions'] = [dict(at=timestamp(row.submission.date), result=row.submission.result, points=row.points)
                             for row in submissions.select_related('submission').order_by('submission__date')]
    return report


def page_name(page, label=None):
    name, separator, code = page.partition(':')
    if name == 'contest_workspace':
        return ' '.join(filter(None, [_('Exam room'), label or code]))
    if name == 'contest_all_submissions' or name.startswith('submission_'):
        return _('Submissions')
    if name.startswith('notification_'):
        return _('Notifications')
    if name.startswith('problem_') and code:
        return '%s %s' % (_('Problem'), code)
    return {'contest_ranking': _('Rankings'), 'contest_view': _('Contest page'), 'contest_list': _('Contests'),
            'contest_proctor_start': _('Exam session'), 'problem_list': _('Problems'),
            'home': _('Home')}.get(name, name.replace('_', ' '))


def off_periods(session, changes, current, now):
    end = min(now, session.participation.end_time)
    changes = [e for e in changes if session.started_at <= e.at <= end]
    # The first old value for each feature describes the start of the session.
    state = dict(current, **session.applied_features)
    for event in reversed(changes):
        state.update({key: pair[0] for key, pair in event.data.items()})
    opened = {}
    for at, data in [(session.started_at, {})] + [(e.at, e.data) for e in changes] + [(end, None)]:
        if data:
            state.update({key: pair[1] for key, pair in data.items()})
        for key in ProctorFeature.values:
            if data is not None and (not state['enabled'] or not state[key]):
                opened.setdefault(key, at)
            elif key in opened:
                start = opened.pop(key)
                yield dict(feature=key, start=start, end=at, seconds=(at - start).total_seconds())


def movement_log(events, labels, edits):
    rows, idle = [], []
    counts = Counter()
    visit = None
    follow = [e for e in events if e.kind in ('leave', 'idle')]
    additions = iter(next_minute(follow, edits))
    kinds = {'glance': _('Glance'), 'offline': _('Connection lost'), 'switch': _('OJ visit'), 'idle': _('Idle')}
    for event in events:
        room = event.to_page.partition(':')[0] == 'contest_workspace'
        if visit and room:
            visit['back'] = event.ended_at or event.at
            visit = None
        kind = event.kind
        if kind == 'switch' and (room or visit or event.from_page.partition(':')[0] != 'contest_workspace'):
            continue
        if kind != 'leave' and kind not in kinds:
            continue
        label = labels.get(event.problem_id)
        row = dict(at=event.at, back=event.ended_at, origin=page_name(event.from_page, label),
                   target=page_name(event.to_page, label), kind=kind, title=kinds.get(kind))
        if kind == 'switch':
            visit = row
            row['back'] = None
        if kind == 'leave':
            via = event.data.get('via')
            row['title'] = {'hidden': _('Tab hidden'), 'blur': _('Lost focus')}.get(str(via), _('Left the page'))
        if kind in ('leave', 'idle'):
            row['added'], row['largest'] = next(additions)
        counts[kind] += 1
        (idle if kind == 'idle' else rows).append(row)
    for row in rows + idle:
        if row['back']:
            row['seconds'] = round((row['back'] - row['at']).total_seconds(), 3)
    total = sum(row.get('seconds', 0) for row in rows if row['kind'] == 'leave')
    return dict(rows=rows, idle=idle, counts=counts, total=round(total, 3))
