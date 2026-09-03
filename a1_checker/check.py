import argparse
import contextlib
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import verifier
from solution_config import DEFAULT_CONFIG, iter_cases, load_solution_config, resolve_checker

CHECKER = Path(__file__).resolve().parent
TEST_CASES = CHECKER / "test-cases"
MODEL_SOLUTIONS = CHECKER / "model-solutions"

TEST_ALIASES = {
    "suite_001": TEST_CASES / "suite_001",
    "suite_002": TEST_CASES / "suite_002",
    "suite_003": TEST_CASES / "suite_003",
    "suite_004": TEST_CASES / "suite_004",
}

RESULTS_FIELDS = [
    'run_at', 'suite', 'test', 'part',
    'result', 'objective', 'model_objective', 'elapsed_s',
]

PROFILE_FIELDS = [
    'run_at', 'suite', 'test', 'part',
    'total_us', 'search_us', 'solver_success', 'verified_correct',
    'lower_bound', 'construction_cost', 'final_cost', 'gap',
    'targets_us', 'construct_us', 'sa_us', 'used_fallback',
]


# ── I/O helpers ──────────────────────────────────────────────────────────────

def _read_json(path):
    with path.open(encoding='utf-8') as f:
        return json.load(f)


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2), encoding='utf-8')


def _append_csv(csv_path, fields, row):
    write_header = not csv_path.is_file()
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open('a', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        if write_header:
            writer.writeheader()
        writer.writerow({k: row.get(k, '') for k in fields})


def _append_summary(summary_path, run_record):
    if summary_path.is_file():
        data = _read_json(summary_path)
        runs = data.get('runs', [])
    else:
        runs = []
    runs.append(run_record)
    total = sum(r.get('total', 0) for r in runs)
    passed = sum(r.get('passed', r.get('correct', 0)) for r in runs)
    _write_json(summary_path, {
        'runs': runs,
        'sum': {
            'runs': len(runs),
            'total': total,
            'passed': passed,
            'pass_rate_pct': round(100 * passed / total, 2) if total else 0.0,
        },
    })


def _append_failures(failures_path, started_iso, failures):
    if failures_path.is_file():
        data = _read_json(failures_path)
        runs = data.get('runs', [])
    else:
        runs = []
    runs.append({'run_at': started_iso, 'failures': failures})
    _write_json(failures_path, {
        'runs': runs,
        'sum': {'runs': len(runs), 'total_failures': sum(len(r['failures']) for r in runs)},
    })


def _append_suboptimal(suboptimal_path, started_iso, suboptimals):
    if suboptimal_path.is_file():
        data = _read_json(suboptimal_path)
        runs = data.get('runs', [])
    else:
        runs = []
    total_gap = sum(e['gap'] for e in suboptimals if e.get('gap') is not None)
    runs.append({'run_at': started_iso, 'count': len(suboptimals), 'total_gap': total_gap, 'cases': suboptimals})
    _write_json(suboptimal_path, {
        'runs': runs,
        'sum': {
            'runs': len(runs),
            'total_suboptimal': sum(r['count'] for r in runs),
            'total_gap': sum(r['total_gap'] for r in runs),
        },
    })


# ── Argument parser ───────────────────────────────────────────────────────────

def parser():
    result = argparse.ArgumentParser(description="Check an assignment submission folder.")
    result.add_argument(
        "solution_dir",
        help="Folder containing part_a.py and/or part_b.py (default: repo root)",
        nargs="?", default=None,
    )
    result.add_argument(
        "-t", "--tests", action="append",
        help="test-folder alias/path; repeat or comma-separate values (default: all)")
    result.add_argument("-p", "--part", choices=("a", "b", "both"), default=None)
    result.add_argument("-j", "--jobs", type=int, default=None, help="number of parallel jobs")
    result.add_argument("--timeout", type=float, help="hard wall-clock limit per run")
    result.add_argument("--python", default=sys.executable)
    result.add_argument("--keep-outputs", type=Path)
    result.add_argument("--overwrite-models", "--overwrite", action="store_true")
    result.add_argument("--fail-fast", action="store_true")
    result.add_argument("--list", action="store_true", help="list test aliases and exit")
    return result


# ── Case resolution ───────────────────────────────────────────────────────────

def tokens(values):
    if not values:
        return ["all"]
    return [piece.strip() for value in values for piece in value.split(",") if piece.strip()]


def resolve_cases(values):
    selected_cases = []
    for token in tokens(values):
        if token == "all":
            for folder in TEST_ALIASES.values():
                selected_cases.extend(sorted(folder.glob("*.csv")))
        elif token in TEST_ALIASES:
            selected_cases.extend(sorted(TEST_ALIASES[token].glob("*.csv")))
        else:
            supplied = Path(token).expanduser()
            candidates = [supplied] if supplied.is_absolute() else [Path.cwd() / supplied, TEST_CASES / supplied]
            found = False
            for candidate in candidates:
                if candidate.is_dir():
                    selected_cases.extend(sorted(candidate.glob("*.csv")))
                    found = True
                    break
                elif candidate.is_file() and candidate.suffix == ".csv":
                    selected_cases.append(candidate)
                    found = True
                    break
            if not found:
                raise ValueError(f"unknown test folder, file, or alias: {token}")
    seen = set()
    result = []
    for path in selected_cases:
        path = path.resolve()
        if path not in seen:
            seen.add(path)
            result.append(path)
    return [(case.parent.name, case) for case in result]


def resolve_cases_from_config(repository, cfg):
    checker = resolve_checker(repository, cfg, CHECKER)
    cases = []
    for path in iter_cases(checker, cfg):
        cases.append((path.parent.name, path.resolve()))
    return cases


def read_budget(csv_path):
    with csv_path.open(newline="", encoding="utf-8") as source:
        return float(next(csv.DictReader(source))["T"])


# ── Verification ──────────────────────────────────────────────────────────────

def verify(csv_path, output_path):
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            instance = verifier.read_input(csv_path)
            solution = verifier.read_solution(output_path)
            valid = verifier.verify_solution(instance, solution)
        return valid, verifier.calculate_objective(instance, solution) if valid else None, ""
    except Exception as error:
        return False, None, f"{type(error).__name__}: {error}"


def model_result(folder_name, case, part):
    model_path = MODEL_SOLUTIONS / folder_name / f"{case.stem}.json"
    if not model_path.is_file():
        return None
    valid, objective, _ = verify(case, model_path)
    if valid:
        return "FEASIBLE", objective
    try:
        solution = verifier.read_solution(model_path)
    except Exception:
        return "UNKNOWN", None
    return ("INFEASIBLE", None) if solution == {} else ("UNKNOWN", None)


def is_empty_solution(output):
    try:
        return verifier.read_solution(output) == {}
    except Exception:
        return False


def compare(status, objective, output, reference):
    if reference is None or reference[0] == "UNKNOWN":
        return "PASS" if status == "PASS" else "FAIL"
    if reference[0] == "INFEASIBLE":
        return "PASS" if status == "INVALID" and is_empty_solution(output) else "FAIL"
    if status != "PASS":
        return "FAIL"
    if reference[1] is None:
        return "PASS"
    if objective < reference[1]:
        return "MORE_OPTIMAL"
    if objective > reference[1]:
        return "SUBOPTIMAL"
    return "MATCHED"


# ── Execution ─────────────────────────────────────────────────────────────────

def execute(python, part, case, timeout, temporary, script_dir, profiling=True):
    script = script_dir / f"part_{part}.py"
    output = temporary / f"{case.parent.name}_part_{part}_{case.stem}.json"
    timing_file = temporary / f"{case.parent.name}_part_{part}_{case.stem}.timing"
    if not script.is_file():
        return "MISSING_SCRIPT", None, 0.0, output, str(script), {}
    env = os.environ.copy()
    if profiling:
        env['PROFILE'] = '1'
        env['TIMING_PATH'] = str(timing_file)
    else:
        env.pop('PROFILE', None)
        env.pop('TIMING_PATH', None)
    started = time.perf_counter()
    try:
        process = subprocess.run(
            [python, str(script), str(case), str(output)], cwd=script_dir,
            env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return "TIMEOUT", None, time.perf_counter() - started, output, "", {}
    elapsed = time.perf_counter() - started
    timing = {}
    if timing_file.is_file():
        try:
            timing = json.loads(timing_file.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            pass
        timing_file.unlink(missing_ok=True)
    if process.returncode:
        detail = process.stderr.strip() or process.stdout.strip()
        return "RUNTIME_ERROR", None, elapsed, output, detail[-300:], timing
    if not output.is_file():
        return "NO_OUTPUT", None, elapsed, output, process.stdout.strip()[-300:], timing
    valid, objective, detail = verify(case, output)
    return ("PASS" if valid else "INVALID"), objective, elapsed, output, detail, timing


def _run_task_wrapper(args):
    (python_cmd, overwrite, keep_outputs, part, folder_name, case, timeout, temp_dir,
     script_dir, profiling, save_solutions, solutions_root) = args
    status, objective, elapsed, output, detail, timing = execute(
        python_cmd, part, case, timeout, temp_dir, script_dir, profiling=profiling)

    if overwrite and output.is_file():
        target = MODEL_SOLUTIONS / folder_name / f"{case.stem}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(output, target)

    reference = model_result(folder_name, case, part)
    result = compare(status, objective, output, reference)

    if save_solutions and output.is_file():
        target = solutions_root / folder_name / f"{case.stem}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(output, target)

    if keep_outputs and output.is_file():
        keep_outputs.mkdir(parents=True, exist_ok=True)
        shutil.copy2(output, keep_outputs / output.name)

    model_objective = reference[1] if result in {"MATCHED", "MORE_OPTIMAL", "SUBOPTIMAL"} else None
    return part, folder_name, case, result, objective, elapsed, detail, model_objective, timing


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    import signal

    def signal_handler(sig, frame):
        print("\nCheck interrupted by user. Shutting down instantly...", flush=True)
        os._exit(130)

    signal.signal(signal.SIGINT, signal_handler)

    arguments = parser().parse_args()
    if arguments.solution_dir is not None:
        repository = Path(arguments.solution_dir).resolve()
        if not repository.is_dir():
            parser().error(f"solution_dir not found: {repository}")
    else:
        repository = CHECKER.parent

    has_config = (repository / 'config.yaml').is_file()
    cfg = load_solution_config(repository) if has_config else dict(DEFAULT_CONFIG)
    if not has_config:
        cfg['profiling'] = True

    evaluation_dir = repository / 'evaluation'
    results_csv = evaluation_dir / 'results.csv'
    profile_csv = (repository / cfg['profile_csv']).resolve()
    summary_json = (repository / cfg['summary_json']).resolve()
    failures_json = (repository / cfg['failures_json']).resolve()
    suboptimal_json = evaluation_dir / 'suboptimal.json'
    solutions_root = (repository / cfg['solutions_dir']).resolve()

    profiling = bool(cfg.get('profiling'))
    analysis = bool(cfg.get('analysis'))
    save_solutions = bool(cfg.get('save_solutions'))
    part_choice = arguments.part or cfg.get('part', 'both')
    jobs = arguments.jobs if arguments.jobs is not None else int(cfg.get('jobs', 1))

    if arguments.list:
        for name, path in TEST_ALIASES.items():
            print(f"{name:12} {path.relative_to(CHECKER)}")
        return 0
    if arguments.timeout is not None and arguments.timeout <= 0:
        parser().error("--timeout must be positive")
    if arguments.tests:
        try:
            cases = resolve_cases(arguments.tests)
        except ValueError as error:
            parser().error(str(error))
    else:
        try:
            cases = resolve_cases_from_config(repository, cfg)
        except FileNotFoundError as error:
            parser().error(str(error))
    if not cases:
        parser().error("no CSV test cases found in the selected folder(s)")

    parts = ("a", "b") if part_choice == "both" else (part_choice,)
    print(f"Evaluation output → {evaluation_dir}", flush=True)

    rows = []
    details = []
    failures = []
    suboptimals = []
    started_iso = datetime.now(timezone.utc).isoformat()

    import concurrent.futures

    with tempfile.TemporaryDirectory(prefix="col333-check-") as temporary_name:
        temporary = Path(temporary_name)

        tasks = []
        for folder_name, case in cases:
            for part in parts:
                timeout = arguments.timeout if arguments.timeout is not None else max(0.05, read_budget(case) + 2.0)
                tasks.append((arguments.python, arguments.overwrite_models, arguments.keep_outputs,
                               part, folder_name, case, timeout, temporary, repository,
                               profiling, save_solutions, solutions_root))

        try:
            with concurrent.futures.ProcessPoolExecutor(max_workers=jobs) as executor:
                future_to_task = {executor.submit(_run_task_wrapper, task): task for task in tasks}
                for future in concurrent.futures.as_completed(future_to_task):
                    part, folder_name, case, result, objective, elapsed, detail, model_objective, timing = future.result()
                    rows.append((part.upper(), f"{folder_name}/{case.name}", result, objective, elapsed))
                    if detail:
                        details.append((part, case.name, detail))

                    ok = result != "FAIL"
                    if not ok:
                        failures.append({'suite': folder_name, 'test': case.name, 'part': part, 'result': result})
                    if result == "SUBOPTIMAL":
                        gap = (objective - model_objective) if (objective is not None and model_objective is not None) else None
                        suboptimals.append({
                            'suite': folder_name,
                            'test': case.name,
                            'part': part,
                            'our_objective': objective,
                            'model_objective': model_objective,
                            'gap': gap,
                        })

                    _append_csv(results_csv, RESULTS_FIELDS, {
                        'run_at': started_iso,
                        'suite': folder_name,
                        'test': case.name,
                        'part': part,
                        'result': result,
                        'objective': '' if objective is None else objective,
                        'model_objective': '' if model_objective is None else model_objective,
                        'elapsed_s': round(elapsed, 6),
                    })

                    if profiling and timing:
                        lb = timing.get('lower_bound')
                        final_c = timing.get('final_cost')
                        gap = (final_c - lb) if (lb is not None and final_c is not None) else ''
                        _append_csv(profile_csv, PROFILE_FIELDS, {
                            'run_at': started_iso,
                            'suite': folder_name,
                            'test': case.name,
                            'part': part,
                            'total_us': timing.get('total_us', ''),
                            'search_us': timing.get('search_us', ''),
                            'solver_success': int(bool(timing.get('solver_success'))),
                            'verified_correct': int(ok),
                            'lower_bound': '' if lb is None else lb,
                            'construction_cost': timing.get('construction_cost', ''),
                            'final_cost': '' if final_c is None else final_c,
                            'gap': gap,
                            'targets_us': timing.get('targets_us', ''),
                            'construct_us': timing.get('construct_us', ''),
                            'sa_us': timing.get('sa_us', ''),
                            'used_fallback': int(bool(timing.get('used_fallback'))),
                        })

                    model_detail = f" model_objective={model_objective}" if model_objective is not None else ""
                    print(f"{part.upper()} {folder_name}/{case.name}: {result} objective={objective}{model_detail} seconds={elapsed:.4f}", flush=True)
                    if arguments.fail_fast and result == "FAIL":
                        for f in future_to_task:
                            f.cancel()
                        break
        except KeyboardInterrupt:
            print("\nCheck interrupted by user. Shutting down workers...")
            os._exit(130)

    passed = sum(row[2] != "FAIL" for row in rows)
    total = len(rows)
    counts = {status: sum(row[2] == status for row in rows)
              for status in ("MATCHED", "MORE_OPTIMAL", "SUBOPTIMAL", "PASS", "FAIL")}
    elapsed_total = sum(row[4] for row in rows)

    if analysis:
        _append_failures(failures_json, started_iso, failures)
    _append_suboptimal(suboptimal_json, started_iso, suboptimals)
    _append_summary(summary_json, {
        'run_at': started_iso,
        'solution_dir': str(repository),
        'parts': list(parts),
        'total': total,
        'passed': passed,
        'pass_rate_pct': round(100 * passed / total, 2) if total else 0.0,
        'elapsed_s': round(elapsed_total, 4),
        'verdicts': counts,
    })

    print(f"\nSummary: {passed}/{total} runs passed")
    print("Verdicts: "
          f"MATCHED={counts['MATCHED']} "
          f"MORE OPTIMAL={counts['MORE_OPTIMAL']} "
          f"SUBOPTIMAL={counts['SUBOPTIMAL']} "
          f"PASS={counts['PASS']} "
          f"FAIL={counts['FAIL']}")
    print(f"Total time: {elapsed_total:.4f} seconds")
    print(f"Appended {results_csv}")
    if profile_csv.is_file():
        print(f"Appended {profile_csv}")
    print(f"Wrote {summary_json}")
    if analysis:
        print(f"Wrote {failures_json}")
    print(f"Wrote {suboptimal_json}")
    if save_solutions:
        print(f"Wrote solutions under {solutions_root}")
    for part, case, detail in details:
        print(f"[{part} {case}] {detail}", file=sys.stderr)
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
