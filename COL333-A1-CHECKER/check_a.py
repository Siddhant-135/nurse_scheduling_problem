import argparse
import contextlib
import csv
import importlib
import io
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from solution_config import iter_cases, load_solution_config, resolve_checker

CHECKER = Path(__file__).resolve().parent

PROFILE_FIELDS = [
    'run_at',
    'suite',
    'test',
    'total_us',
    'maxflow_us',
    'search_us',
    'maxflow_calls',
    'solver_success',
    'verified_correct',
]


def resolve_config(solution_dir):
    root = Path(solution_dir).resolve()
    if not (root / 'part_a.py').is_file():
        raise FileNotFoundError(f'part_a.py not found in {root}')
    return root, root / 'evaluation', load_solution_config(root)


def load_verifier(root):
    root_str = str(root.resolve())
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    if 'verifier' in sys.modules:
        return importlib.reload(sys.modules['verifier'])
    import verifier
    return verifier


def read_json(path):
    with path.open(encoding='utf-8') as file:
        return json.load(file)


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding='utf-8')


def expected_type(checker, input_path):
    model_path = checker / 'model-solutions' / input_path.parent.name / f'{input_path.stem}.json'
    try:
        return 'empty' if read_json(model_path) == {} else 'valid'
    except (OSError, json.JSONDecodeError):
        return 'valid'


def verify_solution(verifier, instance, solution):
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return verifier.verify_solution(instance, solution)
    except (KeyError, TypeError, ValueError):
        return False


def is_correct(checker, verifier, instance, input_path, solution):
    if expected_type(checker, input_path) == 'empty':
        return solution == {}
    return verify_solution(verifier, instance, solution)


def timeout_for(input_path):
    try:
        with input_path.open(newline='', encoding='utf-8') as file:
            timeout = float(next(csv.DictReader(file))['T'])
        return max(1.0, timeout + 1.0)
    except (KeyError, OSError, StopIteration, ValueError):
        return 30.0


def run_solver(root, input_path, out_path, timing_path, profiling):
    out_path = out_path.resolve()
    timing_path = timing_path.resolve()
    env = os.environ.copy()
    if profiling:
        env['PROFILE'] = '1'
        env['TIMING_PATH'] = str(timing_path)
    else:
        env.pop('PROFILE', None)
        env.pop('TIMING_PATH', None)
    command = [
        sys.executable,
        str(root / 'part_a.py'),
        str(input_path.resolve()),
        str(out_path.resolve()),
    ]
    timeout = timeout_for(input_path)
    try:
        completed = subprocess.run(
            command,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        out_path.unlink(missing_ok=True)
        timing_path.unlink(missing_ok=True)
        return None, f'timeout after {timeout:g}s'
    if completed.returncode != 0 or not out_path.is_file():
        out_path.unlink(missing_ok=True)
        timing_path.unlink(missing_ok=True)
        detail = completed.stderr.strip() if completed.stderr.strip() else 'solver failed'
        return None, detail
    try:
        return read_json(out_path), None
    except (OSError, json.JSONDecodeError):
        out_path.unlink(missing_ok=True)
        timing_path.unlink(missing_ok=True)
        return None, 'invalid JSON'


def append_profile(csv_path, row):
    write_header = not csv_path.is_file()
    with csv_path.open('a', newline='', encoding='utf-8') as file:
        writer = csv.DictWriter(file, fieldnames=PROFILE_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow({key: row.get(key, '') for key in PROFILE_FIELDS})


def suite_stats(suite_correct, suite_total):
    rate = (suite_correct / suite_total) if suite_total else 0.0
    return {
        'correct': suite_correct,
        'total': suite_total,
        'pass_rate': round(rate, 4),
        'pass_rate_pct': round(rate * 100, 2),
        'complete': suite_correct == suite_total and suite_total > 0,
    }


def build_run_record(root, started_at, duration, total, correct, suites_out, failures, analysis):
    pass_rate = (correct / total) if total else 0.0
    complete_count = sum(1 for stats in suites_out.values() if stats['complete'])
    suite_count = len(suites_out)
    complete_pct = (100 * complete_count / suite_count) if suite_count else 0.0
    record = {
        'run_at': started_at,
        'solution_dir': str(root),
        'duration_seconds': round(duration, 2),
        'total': total,
        'correct': correct,
        'pass_rate': round(pass_rate, 4),
        'pass_rate_pct': round(pass_rate * 100, 2),
        'suites': suites_out,
        'suites_complete': complete_count,
        'suites_total': suite_count,
        'suites_complete_pct': round(complete_pct, 2),
    }
    if analysis:
        record['failures'] = failures
    return record


def aggregate_runs(runs):
    total_tests = sum(run['total'] for run in runs)
    total_correct = sum(run['correct'] for run in runs)
    rate = (total_correct / total_tests) if total_tests else 0.0
    return {
        'runs': len(runs),
        'total_tests': total_tests,
        'correct': total_correct,
        'pass_rate': round(rate, 4),
        'pass_rate_pct': round(rate * 100, 2),
    }


def append_summary(summary_path, run_record):
    if summary_path.is_file():
        data = read_json(summary_path)
        runs = data.get('runs', [])
    else:
        runs = []
    runs.append(run_record)
    write_json(summary_path, {'runs': runs, 'sum': aggregate_runs(runs)})


def append_failures(failures_path, started_at, failures):
    if failures_path.is_file():
        data = read_json(failures_path)
        runs = data.get('runs', [])
    else:
        runs = []
    runs.append({'run_at': started_at, 'failures': failures})
    total_failures = sum(len(run['failures']) for run in runs)
    write_json(failures_path, {
        'runs': runs,
        'sum': {'runs': len(runs), 'total_failures': total_failures},
    })


def evaluate_folder(root, evaluation_root, solution_cfg):
    evaluation_root.mkdir(parents=True, exist_ok=True)
    checker = resolve_checker(root, solution_cfg, CHECKER)
    verifier = load_verifier(root)

    summary_path = (root / solution_cfg['summary_json']).resolve()
    profile_csv = (root / solution_cfg['profile_csv']).resolve()
    failures_path = (root / solution_cfg['failures_json']).resolve()
    solutions_root = (root / solution_cfg['solutions_dir']).resolve()

    started_iso = datetime.now(timezone.utc).isoformat()
    t0 = time.time()
    correct = 0
    attempted = 0
    failures = []
    suites_out = {}
    profiling = bool(solution_cfg.get('profiling'))
    analysis = bool(solution_cfg.get('analysis'))
    save_solutions = bool(solution_cfg.get('save_solutions'))

    for input_path in iter_cases(checker, solution_cfg):
        suite = input_path.parent.name
        test = input_path.name
        suites_out.setdefault(suite, {'correct': 0, 'total': 0})

        attempted += 1
        suites_out[suite]['total'] += 1

        token = uuid.uuid4().hex
        out_path = evaluation_root / f'.{input_path.stem}.{token}.out'
        timing_path = evaluation_root / f'.{input_path.stem}.{token}.timing'

        solution, error = run_solver(root, input_path, out_path, timing_path, profiling)
        if save_solutions and solution is not None:
            write_json(solutions_root / suite / f'{input_path.stem}.json', solution)
        out_path.unlink(missing_ok=True)

        instance = verifier.read_input(str(input_path))
        if error:
            ok = False
            fail_error = error
        else:
            ok = is_correct(checker, verifier, instance, input_path, solution)
            fail_error = None if ok else 'incorrect'

        if ok:
            correct += 1
            suites_out[suite]['correct'] += 1
        elif analysis:
            failures.append({'suite': suite, 'test': test, 'error': fail_error})

        if profiling and timing_path.is_file():
            timing = read_json(timing_path)
            timing_path.unlink(missing_ok=True)
            append_profile(profile_csv, {
                'run_at': started_iso,
                'suite': suite,
                'test': test,
                'total_us': timing.get('total_us', ''),
                'maxflow_us': timing.get('maxflow_us', ''),
                'search_us': timing.get('search_us', ''),
                'maxflow_calls': timing.get('maxflow_calls', ''),
                'solver_success': int(bool(timing.get('solver_success'))),
                'verified_correct': int(ok),
            })
        else:
            timing_path.unlink(missing_ok=True)

        print(f"{'PASS' if ok else 'FAIL'} {suite}/{test}", flush=True)

    suites_final = {
        name: suite_stats(stats['correct'], stats['total'])
        for name, stats in sorted(suites_out.items())
    }
    duration = time.time() - t0
    run_record = build_run_record(
        root, started_iso, duration, attempted, correct, suites_final, failures, analysis,
    )
    append_summary(summary_path, run_record)
    if analysis:
        append_failures(failures_path, started_iso, failures)

    print(f'Correct: {correct}/{attempted}')
    print(f'Wrote {summary_path}')
    if profiling:
        print(f'Appended {profile_csv}')
    if analysis:
        print(f'Wrote {failures_path}')
    if save_solutions:
        print(f'Wrote solutions under {solutions_root}')
    return correct == attempted


def build_parser():
    parser = argparse.ArgumentParser(description='Evaluate a Part A solution folder against COL333 test cases.')
    parser.add_argument(
        'solution_dir',
        help='Folder containing part_a.py and optional config.yaml.',
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        root, evaluation_root, solution_cfg = resolve_config(args.solution_dir)
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0 if evaluate_folder(root, evaluation_root, solution_cfg) else 1


if __name__ == '__main__':
    raise SystemExit(main())
