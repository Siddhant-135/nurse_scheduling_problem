# Part A checker

## Evaluate a solution folder

```bash
python3 COL333-A1-CHECKER/check_a.py P1
```

Reads `P1/part_a.py` and optional `P1/config.yaml`. Output paths come from config.

### config.yaml

```yaml
checker: ../COL333-A1-CHECKER

suites:
  suite_001: 0   # 0 = skip, 1 = run
  suite_002: 1
  suite_003: 0

tests: null      # or [suite_002/test1] to override suites

profiling: true
analysis: true
save_solutions: false

summary_json: evaluation/summary.json
profile_csv: evaluation/profile.csv
failures_json: evaluation/failures.json
solutions_dir: evaluation/solutions
```

If `config.yaml` is missing: all 1030 tests, profiling off, analysis on, solutions not saved.

- `summary.json` and `failures.json` append run history.
- Failures are recorded only when `analysis: true`.
- Roster JSONs are written under `solutions_dir` only when `save_solutions: true`.
