import argparse
import contextlib
import csv
import importlib
import io
import json
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

CHECKER = Path(__file__).resolve().parent


@dataclass
class RunConfig:
    root: Path
    checker: Path = CHECKER
    evaluation_root: Path | None = None
    write_analysis: bool = False

    def __post_init__(self):
        self.root = self.root.resolve()
        if self.evaluation_root is None:
            self.evaluation_root = self.root / 'evaluation'

    @property
    def uses_evaluation_dir(self):
        return self.evaluation_root != self.checker / 'solutions'

    def solutions_dir(self, suite_name):
        if self.uses_evaluation_dir:
            return self.evaluation_root / 'solutions' / suite_name
        return self.checker / 'solutions' / suite_name

    def ensure_layout(self):
        if not self.uses_evaluation_dir:
            return
        self.evaluation_root.mkdir(parents=True, exist_ok=True)
        (self.evaluation_root / 'solutions').mkdir(parents=True, exist_ok=True)
        analysis_path = self.evaluation_root / 'analysis.md'
        if not analysis_path.exists():
            analysis_path.write_text(
                '# Evaluation analysis\n\n'
                'Run with `--analysis` to generate a failure breakdown here, '
                'or add notes manually after reviewing results.\n',
                encoding='utf-8',
            )


def resolve_config(solution_dir=None, write_analysis=False):
    if solution_dir is None:
        root = CHECKER.parent
        evaluation_root = CHECKER / 'solutions'
    else:
        root = Path(solution_dir)
        evaluation_root = root / 'evaluation'
    if not (root / 'part_a.py').is_file():
        raise FileNotFoundError(f'part_a.py not found in {root}')
    return RunConfig(root=root, evaluation_root=evaluation_root, write_analysis=write_analysis)


def load_verifier(root):
    root = str(root.resolve())
    if root not in sys.path:
        sys.path.insert(0, root)
    if 'verifier' in sys.modules:
        return importlib.reload(sys.modules['verifier'])
    import verifier
    return verifier


def read_json(path):
    with path.open(encoding='utf-8') as file:
        return json.load(file)


def suites(config):
    test_root = config.checker / 'test-cases'
    if not test_root.is_dir():
        return []
    return sorted(path for path in test_root.iterdir() if path.is_dir() and any(path.glob('*.csv')))


def expected_type(config, input_path):
    model_path = config.checker / 'model-solutions' / input_path.parent.name / f'{input_path.stem}.json'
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


def is_correct(config, verifier, instance, input_path, solution):
    if expected_type(config, input_path) == 'empty':
        return solution == {}
    return verify_solution(verifier, instance, solution)


def timeout_for(input_path):
    try:
        with input_path.open(newline='', encoding='utf-8') as file:
            timeout = float(next(csv.DictReader(file))['T'])
        return max(1.0, timeout + 1.0)
    except (KeyError, OSError, StopIteration, ValueError):
        return 30.0


def solve_to_temp(config, input_path, directory, timeout=None):
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    temporary_path = directory / f'.{input_path.stem}.{uuid.uuid4().hex}.tmp'
    command = [
        sys.executable,
        str(config.root / 'part_a.py'),
        str(input_path.resolve()),
        str(temporary_path),
    ]
    timeout = timeout or timeout_for(input_path)
    try:
        completed = subprocess.run(
            command,
            cwd=config.root,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        temporary_path.unlink(missing_ok=True)
        return None, f'timeout after {timeout:g}s'
    if completed.returncode != 0 or not temporary_path.exists():
        temporary_path.unlink(missing_ok=True)
        detail = completed.stderr.strip() if completed.returncode != 0 and completed.stderr.strip() else 'solver failed'
        return None, detail
    try:
        solution = read_json(temporary_path)
    except (OSError, json.JSONDecodeError):
        temporary_path.unlink(missing_ok=True)
        return None, 'invalid JSON'
    return (temporary_path, solution), None


@dataclass
class CaseResult:
    suite: str
    test: str
    status: str
    correct: bool
    error: str | None = None


@dataclass
class EvaluationReport:
    solution_dir: str
    started_at: str
    duration_seconds: float
    total: int = 0
    correct: int = 0
    suites: dict = field(default_factory=dict)
    failures: list = field(default_factory=list)

    @property
    def pass_rate(self):
        return (self.correct / self.total) if self.total else 0.0

    def to_dict(self):
        return {
            'solution_dir': self.solution_dir,
            'started_at': self.started_at,
            'duration_seconds': round(self.duration_seconds, 2),
            'total': self.total,
            'correct': self.correct,
            'pass_rate': round(self.pass_rate, 4),
            'suites': self.suites,
            'failures': self.failures,
        }


def write_report_files(config, report):
    if not config.uses_evaluation_dir:
        return
    summary_path = config.evaluation_root / 'summary.json'
    report_path = config.evaluation_root / 'report.txt'
    summary_path.write_text(json.dumps(report.to_dict(), indent=2), encoding='utf-8')
    lines = [
        f'Solution folder: {report.solution_dir}',
        f'Started at: {report.started_at}',
        f'Duration: {report.duration_seconds:.2f}s',
        f'Correct: {report.correct}/{report.total} ({100 * report.pass_rate:.1f}%)',
        '',
    ]
    for suite_name, stats in report.suites.items():
        lines.append(f'{suite_name}: {stats["correct"]}/{stats["total"]} ({100 * stats["pass_rate"]:.1f}%)')
    if report.failures:
        lines.extend(['', 'Failures:'])
        for failure in report.failures:
            detail = failure['error'] or 'incorrect solver output'
            lines.append(f"- {failure['suite']}/{failure['test']}: {detail}")
    report_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def write_analysis(config, report):
    if not config.write_analysis or not config.uses_evaluation_dir:
        return
    failures_by_suite = {}
    for failure in report.failures:
        failures_by_suite.setdefault(failure['suite'], []).append(failure)
    lines = [
        '# Evaluation analysis',
        '',
        f'- Solution folder: `{report.solution_dir}`',
        f'- Run at: {report.started_at}',
        f'- Duration: {report.duration_seconds:.2f}s',
        f'- Score: **{report.correct}/{report.total}** ({100 * report.pass_rate:.1f}%)',
        '',
        '## Suite breakdown',
        '',
        '| Suite | Correct | Total | Pass rate |',
        '| --- | ---: | ---: | ---: |',
    ]
    for suite_name, stats in report.suites.items():
        lines.append(
            f'| {suite_name} | {stats["correct"]} | {stats["total"]} | {100 * stats["pass_rate"]:.1f}% |'
        )
    lines.extend(['', '## Failures by suite', ''])
    if not report.failures:
        lines.append('All tests passed.')
    else:
        for suite_name in sorted(failures_by_suite):
            items = failures_by_suite[suite_name]
            lines.append(f'### {suite_name} ({len(items)} failures)')
            lines.append('')
            for item in items:
                detail = item['error'] or 'incorrect solver output'
                lines.append(f'- `{item["test"]}`: {detail}')
            lines.append('')
        lines.extend([
            '## Notes',
            '',
            'Add manual investigation notes below.',
            '',
        ])
    (config.evaluation_root / 'analysis.md').write_text('\n'.join(lines), encoding='utf-8')


def overwrite_models(config):
    verifier = load_verifier(config.root)
    started_at = time.time()
    updated = 0
    failures = 0
    attempted = 0
    for suite in suites(config):
        model_dir = config.checker / 'model-solutions' / suite.name
        for input_path in sorted(suite.glob('*.csv')):
            attempted += 1
            result, error = solve_to_temp(config, input_path, model_dir, timeout=60)
            if error:
                failures += 1
                print(f'FAIL {suite.name}/{input_path.name}: {error}')
                print(f'Progress: {updated} out of {attempted} correct so far in {time.time() - started_at:.2f} seconds', flush=True)
                continue
            temporary_path, solution = result
            instance = verifier.read_input(str(input_path))
            if not is_correct(config, verifier, instance, input_path, solution):
                temporary_path.unlink(missing_ok=True)
                failures += 1
                print(f'FAIL {suite.name}/{input_path.name}: solver output is not correct')
                print(f'Progress: {updated} out of {attempted} correct so far in {time.time() - started_at:.2f} seconds', flush=True)
                continue
            temporary_path.replace(model_dir / f'{input_path.stem}.json')
            updated += 1
            print(f'Progress: {updated} out of {attempted} correct so far in {time.time() - started_at:.2f} seconds', flush=True)
        print(f'{suite.name}: overwritten')
    print(f'Model solutions updated: {updated}; failures: {failures}')
    return failures == 0


def evaluate(config):
    verifier = load_verifier(config.root)
    config.ensure_layout()
    started_at = time.time()
    started_iso = datetime.now(timezone.utc).isoformat()
    correct = 0
    attempted = 0
    report = EvaluationReport(
        solution_dir=str(config.root),
        started_at=started_iso,
        duration_seconds=0.0,
    )
    for suite in suites(config):
        suite_correct = 0
        suite_total = 0
        solution_dir = config.solutions_dir(suite.name)
        for input_path in sorted(suite.glob('*.csv')):
            suite_total += 1
            attempted += 1
            result, error = solve_to_temp(config, input_path, solution_dir)
            case = CaseResult(
                suite=suite.name,
                test=input_path.name,
                status='fail' if error else 'unknown',
                correct=False,
                error=error,
            )
            if error:
                print(f'FAIL {suite.name}/{input_path.name}: {error}')
                print(f'Progress: {correct} out of {attempted} correct so far in {time.time() - started_at:.2f} seconds', flush=True)
                report.failures.append({'suite': suite.name, 'test': input_path.name, 'error': error})
                continue
            temporary_path, candidate = result
            temporary_path.replace(solution_dir / f'{input_path.stem}.json')
            instance = verifier.read_input(str(input_path))
            candidate_correct = is_correct(config, verifier, instance, input_path, candidate)
            case.correct = candidate_correct
            case.status = 'pass' if candidate_correct else 'fail'
            if candidate_correct:
                correct += 1
                suite_correct += 1
            else:
                print(f'FAIL {suite.name}/{input_path.name}: incorrect solver output')
                report.failures.append({'suite': suite.name, 'test': input_path.name, 'error': None})
            print(f'Progress: {correct} out of {attempted} correct so far in {time.time() - started_at:.2f} seconds', flush=True)
        suite_rate = (suite_correct / suite_total) if suite_total else 0.0
        report.suites[suite.name] = {
            'correct': suite_correct,
            'total': suite_total,
            'pass_rate': round(suite_rate, 4),
        }
        print(f'{suite.name}: correct {suite_correct}/{suite_total}')
    report.total = attempted
    report.correct = correct
    report.duration_seconds = time.time() - started_at
    write_report_files(config, report)
    write_analysis(config, report)
    print(f'Correct: {correct}/{attempted}')
    if config.uses_evaluation_dir:
        print(f'Evaluation output: {config.evaluation_root}')
    return correct == attempted


def build_parser():
    parser = argparse.ArgumentParser(description='Evaluate Part A solutions against COL333 test cases.')
    subparsers = parser.add_subparsers(dest='command', required=True)

    evaluate_parser = subparsers.add_parser('evaluate', help='Run the solver on all test cases and verify outputs.')
    evaluate_parser.add_argument(
        'solution_dir',
        nargs='?',
        default=None,
        help='Folder containing part_a.py (default: parent directory of the checker). '
             'Outputs are written to <solution_dir>/evaluation/.',
    )
    evaluate_parser.add_argument(
        '--analysis',
        action='store_true',
        help='Write failure breakdown to <solution_dir>/evaluation/analysis.md.',
    )

    overwrite_parser = subparsers.add_parser('overwrite', help='Regenerate checker model solutions using a solver folder.')
    overwrite_parser.add_argument(
        'solution_dir',
        nargs='?',
        default=None,
        help='Folder containing part_a.py (default: parent directory of the checker).',
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = resolve_config(
            solution_dir=args.solution_dir,
            write_analysis=getattr(args, 'analysis', False),
        )
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.command == 'overwrite':
        return 0 if overwrite_models(config) else 1
    return 0 if evaluate(config) else 1


if __name__ == '__main__':
    raise SystemExit(main())
