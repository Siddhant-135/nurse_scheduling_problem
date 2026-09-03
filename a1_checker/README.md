# COL333 Assignment 1 checker

Unified Part A + Part B harness with optional per-solution `config.yaml`.

## Part A (config-driven)

```bash
python3 a1_checker/check_a.py P1
```

Reads `P1/part_a.py`, the solution folder's `verifier.py`, and optional `P1/config.yaml`.

### config.yaml

```yaml
checker: ../a1_checker

suites:
  suite_001: 0   # 0 = skip, 1 = run
  suite_002: 1
  suite_003: 0
  suite_004: 0

tests: null      # or [suite_004/test_01] to override suites

profiling: true
analysis: true
save_solutions: false

summary_json: evaluation/summary.json
profile_csv: evaluation/profile.csv
failures_json: evaluation/failures.json
solutions_dir: evaluation/solutions
```

If `config.yaml` is missing: all suites 001–004 (1036 tests), profiling off, analysis on.

## Part B (CLI + config)

```bash
python3 a1_checker/check.py S3 -p b
python3 a1_checker/check.py S3 --tests suite_003 -j 4
python3 a1_checker/check.py --list
```

When `--tests` is omitted, test selection comes from `config.yaml` (`suites` or `tests`).
CLI flags override config for `--tests`, `--part`, and `--jobs`.

Part B compares objectives against model solutions (`MATCHED`, `MORE_OPTIMAL`, `SUBOPTIMAL`, `PASS`, `FAIL`).

Optional config keys for `check.py`: `part: a|b|both`, `jobs: N`.

## Outputs

Written under `<solution>/evaluation/`:

| File | Part A (`check_a.py`) | Part B (`check.py`) |
|------|----------------------|---------------------|
| `summary.json` | Run history + suite pass rates | Run history + verdict counts |
| `profile.csv` | Per-test timings | Per-test timings (with `part` column) |
| `failures.json` | When `analysis: true` | When `analysis: true` |
| `results.csv` | — | Per-run verdicts + objectives |
| `suboptimal.json` | — | Suboptimal cases + gap |
| `solutions/` | When `save_solutions: true` | When `save_solutions: true` |

## Contributing

- Add test cases under `test-cases/<suite>/`.
- Add or update model solutions under `model-solutions/<suite>/`.
- `suite_004` holds official smoke tests.
