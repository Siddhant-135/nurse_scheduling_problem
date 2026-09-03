# S3 — Kuhn-backed complete day solver

S3 keeps P1's outer day DFS, undo, and failure memo. For each fixed `x_B`, its
inner solver turns the exact `{B,M,A,E}` demand into a nurse/slot bipartite
graph.

The daily generator has two lazy phases:

1. A bounded Kuhn fast path yields up to `MAX_DAY_CANDIDATES` heuristic
   matchings.
2. If those fail downstream, a completion-first fallback asks Kuhn for a full
   matching in the current constrained region, yields it, and partitions that
   region only when the outer DFS backtracks.

Forced-prefix/forbidden-edge children are disjoint and cover every remaining
nurse-to-label assignment without permuting identical shift slots.

```bash
python3 a1_checker/check.py S3 -p a -j 1
```

`save_solutions` is off. Profiling files are local tooling and are not part of
the submission zip.

## Ordering and pruning

- Nurses: higher remaining K, then lower `days_to_rest`; non-B slots prefer
  general nurses while preserving that order within each nurse type.
- Labels: B first, then minimum `support - demand`.
- Region splits: B, scarce labels, inflexible nurses, and high-impact
  assignments first.
- Residual Kuhn gives an exact Hall-feasibility check for every region.
- Exact region results, small dead regions, and safe root-relative singleton or
  pair nogoods are memoized locally to one day context.

## Profile

The checker writes `evaluation/profile.csv`. `PROFILE=1` also appends
`evaluation/kuhn_stats.csv`, including matching calls/cache hits, region
expansions, dead/nogood prunes, learned conflicts, and fallback yields.
