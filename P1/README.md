# P1 — Part A solver

Max-flow + backtracking day solver (`part_a.py`).

## Run evaluation

From the repo root:

```bash
python3 COL333-A1-CHECKER/check_a.py P1
```

Configure runs in `config.yaml` (suites, profiling, output paths). Results go to `P1/evaluation/`:

| File | Contents |
|------|----------|
| `summary.json` | Run history, scores, failures, suite pass rates |
| `profile.csv` | Per-test timings (µs), appended each run |
| `failures.json` | Failure history (when `analysis: true`) |
| `solutions/` | Roster JSONs (when `save_solutions: true`) |

No `config.yaml` → all 1030 tests, profiling off.

## Single test (manual)

```bash
python3 P1/part_a.py COL333-A1-CHECKER/test-cases/suite_002/test1.csv /tmp/out.json
```

With profiling:

```bash
PROFILE=1 TIMING_PATH=/tmp/timing.json \
  python3 P1/part_a.py COL333-A1-CHECKER/test-cases/suite_002/test1.csv /tmp/out.json
```

## Profile columns

- `total_us` — parse + `Problem` setup + `search()` + timing JSON write
- `search_us` — entire `search()` (includes maxflow)
- `maxflow_us` — sum of `mf.run()` calls inside search
- `ratio` (derived) = `(total_us - search_us) / total_us` — non-search share; **does not** include final solution JSON write (that happens after the timing snapshot in `main()`)
