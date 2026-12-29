import logging
import os
import re
import time
import uuid
import zipfile

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.http import JsonResponse
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import View

from judge.judgeapi import CustomRunRejected, custom_run_request
from judge.models import Language, Problem
from judge.models.problem_data import ProblemData, ProblemTestCase, problem_data_storage

logger = logging.getLogger(__name__)

MAX_SAMPLE_SIZE = 64 * 1024  # 64KB limit for sample file reads

# Judge0 status ids, kept for frontend compatibility.
JUDGE0_STATUS = {
    'AC': (3, 'Accepted'),
    'WA': (4, 'Wrong Answer'),
    'TLE': (5, 'Time Limit Exceeded'),
    # Judge0 has no status of its own for these two.
    'MLE': (15, 'Memory Limit Exceeded'),
    'OLE': (16, 'Output Limit Exceeded'),
    'RTE': (12, 'Runtime Error (NZEC)'),
    'IR': (12, 'Runtime Error (NZEC)'),
    'CE': (6, 'Compilation Error'),
    'IE': (13, 'Internal Error'),
    'AB': (13, 'Internal Error'),
}


def _judge0_status(dmoj_status, exit_code=None):
    id_, desc = JUDGE0_STATUS.get(dmoj_status, (13, 'Internal Error'))
    return {'id': id_, 'description': desc}


def check_rate_limit(user_id):
    """Allow up to RUN_CODE_MAX_REQUESTS per RUN_CODE_WINDOW seconds."""
    key = 'run_code:%d' % user_id
    try:
        count = cache.incr(key)
    except ValueError:
        # Key doesn't exist yet — initialize it
        cache.set(key, 1, settings.RUN_CODE_WINDOW)
        return True
    return count <= settings.RUN_CODE_MAX_REQUESTS


CUSTOM_RUN_CACHE_KEY = 'custom_run:%s'

ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')


def store_custom_run_result(run_id, result):
    """Called by the bridge when a custom run finishes (any thread)."""
    cache.set(CUSTOM_RUN_CACHE_KEY % run_id, result, settings.RUN_CODE_RESULT_TTL)


def format_result(result):
    # Exit code comes from the judge (parsed from process feedback);
    # fall back to Judge0 semantics only when it is missing.
    if result.get('exit_code') is None:
        result['exit_code'] = 0 if result['status'] == 'AC' else 1
    result['status'] = _judge0_status(result['status'], result.get('exit_code'))
    # stderr carries the runtime-error detail (exception, signal);
    # surface it in compile_output so both frontends show it.
    stderr = result.get('stderr') or ''
    if stderr and not result.get('compile_output'):
        result['compile_output'] = stderr
    # g++ colors its diagnostics; the site renders plain text.
    if result.get('compile_output'):
        result['compile_output'] = ANSI_RE.sub('', result['compile_output'])
    return result


# --- Run jobs ---
# A job is one press of the Run button. No request waits for the judge: starting a job sends its
# first run and returns a token, and every poll of that token collects a finished run and sends the next.
# Submissions go first: while they keep every judge busy the run waits, and each poll offers it again.

RUN_JOB_CACHE_KEY = 'run_job:%s'
RUN_JOB_LOCK_KEY = 'run_job_lock:%s'


class RunFailed(Exception):
    pass


class JudgeBusy(RunFailed):
    pass


def _save_job(token, job):
    # Each run may wait for a free judge and then for its result.
    longest = 2 * settings.RUN_CODE_WAIT_TIMEOUT * (len(job['pending']) + 1)
    cache.set(RUN_JOB_CACHE_KEY % token, job, longest + settings.RUN_CODE_RESULT_TTL)


def _send_next(job):
    """Offer the next run to the judge. It stays pending, with no run_id, while every judge is busy."""
    now = time.time()
    if job.get('run_id'):
        job.update(run_id=None, deadline=now + settings.RUN_CODE_WAIT_TIMEOUT)
    run = job['pending'][0]
    language = Language.objects.get(id=job['language'])
    try:
        run_id = custom_run_request(job['source'], language, run['input'], run.get('output'))
    except CustomRunRejected:
        if now > job['deadline']:
            raise JudgeBusy('No judge was free in time')
        return
    if run_id is None:
        raise RunFailed('Judge is not available')
    job['pending'].pop(0)
    job.update(run_id=run_id, input=run['input'], deadline=time.time() + settings.RUN_CODE_WAIT_TIMEOUT)


def _collect_result(job):
    """Move the result of the current run into the job. Returns False while the judge is still running it."""
    key = CUSTOM_RUN_CACHE_KEY % job['run_id']
    result = cache.get(key)
    if result is None:
        if time.time() > job['deadline']:
            raise RunFailed('Timed out waiting for the judge')
        return False
    cache.delete(key)
    result = format_result(result)
    if job['show_input']:
        result['input'] = job['input']
    job['results'].append(result)
    return True


def start_run_job(user, source_code, language, runs, show_input=False):
    """Send the first of the runs ({'input': str, 'output': str|None}) to the judge and return the job token."""
    job = {'user': user.id, 'source': source_code, 'language': language.id, 'pending': list(runs), 'results': [],
           'show_input': show_input, 'run_id': None, 'deadline': time.time() + settings.RUN_CODE_WAIT_TIMEOUT}
    _send_next(job)
    token = uuid.uuid4().hex
    _save_job(token, job)
    return token


def poll_run_job(user, token):
    """Return the results once every run has finished, or None while the job is still running."""
    key = RUN_JOB_CACHE_KEY % token
    job = cache.get(key)
    if job is None or job['user'] != user.id:
        raise KeyError(token)
    lock = RUN_JOB_LOCK_KEY % token
    if not cache.add(lock, 1, 10):
        # Another poll of this job is collecting a result right now.
        return None
    try:
        # Another poll may have moved the job on before this one got the lock.
        job = cache.get(key)
        if job is None:
            raise KeyError(token)
        if job['run_id'] and not _collect_result(job):
            return None
        if not job['pending']:
            cache.delete(key)
            return job['results']
        _send_next(job)
        _save_job(token, job)
        return None
    except RunFailed:
        cache.delete(key)
        raise
    finally:
        cache.delete(lock)


def job_response(token):
    return JsonResponse({'job': token, 'poll': reverse('run_code_result', args=[token])}, status=202)


# --- Sample data reading ---

def _find_zipfile(problem_code):
    """Find the zip archive for a problem's test data."""
    try:
        data = ProblemData.objects.get(problem__code=problem_code)
        if data.zipfile:
            zf_path = problem_data_storage.path(data.zipfile.name)
            if os.path.exists(zf_path):
                return zf_path
    except ProblemData.DoesNotExist:
        pass
    return None


def _read_file(problem_code, filename, zf=None):
    """Read a test file from direct storage or an already-opened zip."""
    try:
        file_path = '%s/%s' % (problem_code, filename)
        if problem_data_storage.exists(file_path):
            with problem_data_storage.open(file_path) as f:
                return f.read(MAX_SAMPLE_SIZE).decode('utf-8', errors='replace')

        if zf and filename in zf.namelist():
            with zf.open(filename) as f:
                return f.read(MAX_SAMPLE_SIZE).decode('utf-8', errors='replace')
    except Exception:
        logger.warning('Failed to read sample file %s/%s', problem_code, filename, exc_info=True)
    return None


def get_sample_data(problem):
    """Get sample input/output for a problem.

    Priority:
    1. Test cases marked as is_sample=True
    2. Inline sample_input/sample_output on ProblemData

    Returns list of {'order': int, 'input': str, 'output': str|None}
    Output is kept server-side only — never sent to the browser.
    """
    sample_cases = ProblemTestCase.objects.filter(
        dataset=problem, is_sample=True,
    ).order_by('order')[:settings.DMOJ_PROBLEM_MAX_SAMPLE_CASES]

    if sample_cases.exists():
        zf_path = _find_zipfile(problem.code)
        zf = zipfile.ZipFile(zf_path) if zf_path else None
        try:
            samples = []
            for case in sample_cases:
                sample = {'order': case.order}
                if case.input_file:
                    sample['input'] = _read_file(problem.code, case.input_file, zf)
                if case.output_file:
                    sample['output'] = _read_file(problem.code, case.output_file, zf)
                if sample.get('input') is not None:
                    samples.append(sample)
        finally:
            if zf:
                zf.close()
        if samples:
            return samples

    # Fallback to inline sample fields
    try:
        data = ProblemData.objects.get(problem=problem)
        if data.sample_input:
            return [{
                'order': 1,
                'input': data.sample_input,
                'output': data.sample_output or None,
            }]
    except ProblemData.DoesNotExist:
        pass

    return []


# --- Views ---

class ProblemRunCodeView(LoginRequiredMixin, View):
    """Start a run against the sample tests or custom input. The reply carries the URL to poll for results.

    POST params:
        source: source code
        language: language ID
        input: custom input (used when mode=custom)
        mode: 'sample' (run all samples) or 'custom' (run with custom input)
    """

    def post(self, request, problem):
        if not check_rate_limit(request.user.id):
            return JsonResponse({'error': 'Too many requests. Please try again later.'}, status=429)

        try:
            prob = Problem.objects.get(code=problem)
        except Problem.DoesNotExist:
            return JsonResponse({'error': 'Problem not found'}, status=404)

        if not prob.is_accessible_by(request.user):
            return JsonResponse({'error': 'Access denied'}, status=403)

        source_code = request.POST.get('source', '')
        language_id = request.POST.get('language')
        mode = request.POST.get('mode', 'custom')

        if not source_code:
            return JsonResponse({'error': 'No source code provided'}, status=400)
        if not language_id:
            return JsonResponse({'error': 'No language selected'}, status=400)

        try:
            language = Language.objects.get(id=language_id)
        except Language.DoesNotExist:
            return JsonResponse({'error': 'Invalid language'}, status=400)

        if mode == 'sample':
            runs = [{'input': sample.get('input', ''), 'output': sample.get('output')}
                    for sample in get_sample_data(prob)]
            if not runs:
                return JsonResponse({'results': [], 'no_samples': True})
        else:
            runs = [{'input': request.POST.get('input', '')}]

        try:
            return job_response(start_run_job(request.user, source_code, language, runs, show_input=mode == 'sample'))
        except Exception:
            logger.exception('Run code failed for problem %s', problem)
            return JsonResponse({'error': 'Execution failed. Please try again.'}, status=500)


class RunCodeResultView(LoginRequiredMixin, View):
    """Poll a job started by ProblemRunCodeView or the custom test page."""

    def get(self, request, job):
        try:
            results = poll_run_job(request.user, job)
        except KeyError:
            return JsonResponse({'error': 'Run not found'}, status=404)
        except JudgeBusy:
            return JsonResponse({'error': _('The judge is busy grading. Please try again in a moment.')}, status=503)
        except Exception:
            logger.exception('Run code failed for job %s', job)
            return JsonResponse({'error': 'Execution failed. Please try again.'}, status=500)
        if results is None:
            return JsonResponse({'pending': True})
        return JsonResponse({'results': results})
