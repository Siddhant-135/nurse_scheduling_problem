# S2 — swap-first CSP day solver

P1 outer day DFS + undo + failure memo. Inner min-cost max-flow replaced by
systematic swap search over an exact daily `{B,M,A,E,R}` multiset (H4 is
invariant). Course-aligned: L04 backtracking / MRV / LCV / forward checking.

```bash
python3 COL333-A1-CHECKER/check_a.py S2
```

`save_solutions` is off. Strip `csp_stats.csv` writes before any submission zip.

## Heuristics (also in-code)

- **B first** — smallest specialist domain, mandatory on S-days, costs 2 toward K.
- **MRV** — fill the remaining shift with least slack (`support - demand`).
- **LCV / nurse order** — keep yesterday's label if legal; then least-flexible
  domain; general nurses for non-B; larger remaining K; id.
- **Carry-forward** — seed from yesterday; never a lock (H2 forbids M/B stay).
- **Forward check + zero slack** — prune if a shift cannot meet remaining demand;
  force a shift when `support == demand`.
- **Repeated-token rank** — combinations, not permutations, of identical labels.

## Profile

Harness `profile.csv`: `total_us`, `search_us`; `maxflow_*` left at 0.
`PROFILE=1` also appends `evaluation/csp_stats.csv` (nodes / prunes / backtracks).

# failed cases - 615.csv - after like 10 seconds