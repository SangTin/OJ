import logging
import os
import re
import time
import zipfile

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.http import JsonResponse
from django.views.generic import View

from judge.judgeapi import custom_run_request
from judge.models import Language, Problem
from judge.models.problem_data import ProblemData, ProblemTestCase, problem_data_storage

logger = logging.getLogger(__name__)

MAX_SAMPLE_SIZE = 64 * 1024  # 64KB limit for sample file reads

# Judge0 status ids, kept for frontend compatibility.
JUDGE0_STATUS = {
    'AC': (3, 'Accepted'),
    'WA': (4, 'Wrong Answer'),
    'TLE': (5, 'Time Limit Exceeded'),
    'MLE': (5, 'Time Limit Exceeded'),
    'OLE': (5, 'Time Limit Exceeded'),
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


def run_custom(source_code, language, stdin='', expected_output=None):
    """Run code on the DMOJ judge via the bridge. Blocks until the result
    arrives in cache or times out. Raises RuntimeError on dispatch failure."""
    run_id = custom_run_request(source_code, language, stdin, expected_output)
    if run_id is None:
        raise RuntimeError('Judge is not available')

    key = CUSTOM_RUN_CACHE_KEY % run_id
    deadline = time.monotonic() + settings.RUN_CODE_WAIT_TIMEOUT
    while time.monotonic() < deadline:
        result = cache.get(key)
        if result is not None:
            cache.delete(key)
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
        time.sleep(0.25)
    raise RuntimeError('Timed out waiting for the judge')


def call_judge0(source_code, language, stdin='', expected_output=None):
    """Legacy name kept so existing call sites keep working."""
    return run_custom(source_code, language, stdin, expected_output)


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
    except Exception as e:
        logger.warning('Failed to read sample file %s/%s: %s', problem_code, filename, e)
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
    """Run code against sample tests or custom input via Judge0.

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

        try:
            if mode == 'sample':
                return self._run_samples(source_code, language, prob)
            else:
                custom_input = request.POST.get('input', '')
                result = run_custom(source_code, language, custom_input)
                return JsonResponse({'results': [result]})
        except Exception as e:
            logger.error('Run code failed for problem %s: %s', problem, e)
            return JsonResponse({'error': 'Execution failed. Please try again.'}, status=500)

    def _run_samples(self, source_code, language, problem):
        samples = get_sample_data(problem)
        if not samples:
            return JsonResponse({'results': [], 'no_samples': True})

        results = []
        for sample in samples:
            stdin = sample.get('input', '')
            expected = sample.get('output')
            result = run_custom(source_code, language, stdin, expected)
            result['input'] = stdin
            results.append(result)

        return JsonResponse({'results': results})
