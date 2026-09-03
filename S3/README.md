# S3 — AugPath_matching-backed complete day solver

S3 keeps P1's outer day DFS, undo, and failure memo. For each fixed `x_B`, its
inner solver turns the exact `{B,M,A,E}` demand into a nurse/slot bipartite
graph.

The daily generator starts with an **AugPath warmup**: five deterministic
rotations of the ranked nurse pool, each trying the smallest possible pool
before the full pool. If those candidates fail downstream, AugPath_matching
finds and yields one full matching for each constrained region. The region is
then split into disjoint forced/forbidden children and the generator resumes.

Forced-prefix/forbidden-edge children are disjoint and cover every remaining
nurse-to-label assignment without permuting identical shift slots. Warmup
results are skipped when complete enumeration reaches them. There is no local
region memoization.

```bash
python3 a1_checker/check.py S3 -p a -j 1
```

`save_solutions` is off. Profiling files are local tooling and are not part of
the submission zip.

## Ordering

- Nurses: higher remaining K, then lower `days_to_rest`; non-B slots prefer
  general nurses while preserving that order within each nurse type.
- Labels and region splits use the fixed `B, M, A, E` order.
- Residual AugPath_matching gives an exact Hall-feasibility check for every region.
- The outer day-state failure memo remains the only memoization layer.

## Profile

The checker writes `evaluation/profile.csv`. `PROFILE=1` also appends
`evaluation/AugPath_matching_stats.csv`, including matching calls, region
expansions, and yielded candidates.
