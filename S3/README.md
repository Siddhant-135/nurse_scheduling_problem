# S3 — Kuhn-backed complete day solver

S3 keeps P1's outer day DFS, undo, and failure memo. For each fixed `x_B`, its
inner solver turns the exact `{B,M,A,E}` demand into a nurse/slot bipartite
graph.

The daily generator is a single completion-first search. Kuhn finds and yields
one full matching for the current constrained region. If that assignment fails
downstream, the region is split into disjoint forced/forbidden children and the
generator resumes.

Forced-prefix/forbidden-edge children are disjoint and cover every remaining
nurse-to-label assignment without permuting identical shift slots. There is no
reduced nurse pool, bounded pre-phase, or local region memoization.

```bash
python3 a1_checker/check.py S3 -p a -j 1
```

`save_solutions` is off. Profiling files are local tooling and are not part of
the submission zip.

## Ordering

- Nurses: higher remaining K, then lower `days_to_rest`; non-B slots prefer
  general nurses while preserving that order within each nurse type.
- Labels and region splits use the fixed `B, M, A, E` order.
- Residual Kuhn gives an exact Hall-feasibility check for every region.
- The outer day-state failure memo remains the only memoization layer.

## Profile

The checker writes `evaluation/profile.csv`. `PROFILE=1` also appends
`evaluation/kuhn_stats.csv`, including matching calls, region expansions, and
yielded candidates.
