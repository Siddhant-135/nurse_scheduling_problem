# CuSP — COL333 Assignment 1: Nurse Rostering CSP

## Problem

Build a nurse roster for `D` days and `N` nurses as a Constraint Satisfaction Problem.

- Each day is surgical (`S`) or general (`G`).
- `N_s` surgical nurses (can do surgery + general care), `N_g = N - N_s` general nurses (general care only).
- Each nurse gets exactly one label per day from `{M, A, E, R, B}`:
  - `M`/`A`/`E` = morning/afternoon/evening shift
  - `B` = surgery shift, spans morning+afternoon in one slot; **surgical nurses only**, and only on `S` days
  - `R` = rest
- Hospital needs exactly `m` morning, `a` afternoon, `e` evening nurses every day (a `B` nurse counts toward both `m` and `a` that day).

Part A = hard constraints only (find *any* valid roster). Part B = same hard constraints, plus minimize a soft-constraint cost (Part B is future work, not yet implemented — see below).

## Hard constraints (Part A) — from `A1-Intro-to-AI-Release.pdf`

- **H1**: every (nurse, day) gets exactly one label from `{M,A,E,R,B}`; `B` only for surgical nurses.
- **H2**: no two consecutive morning shifts. "Morning" = `{M, B}` (B starts in the morning).
- **H3**: no morning shift (`M` or `B`) the day immediately after an evening shift (`E`).
- **H4**: exact daily coverage — `count(M)+count(B) == m`, `count(A)+count(B) == a`, `count(E) == e`. On `G` days, `count(B)` must be 0.
- **H5**: no nurse works more than 5 consecutive days — every 6-day window must contain a rest day. Not applicable if `D <= 5`.
- **H6**: a nurse assigned `B` on day `d` cannot be assigned `M` or `A` on day `d+1` (only `R` or `E` allowed).
- **H7**: every surgical (`S`) day needs at least one surgical nurse on `B`.
- **H8**: every nurse works at most `K` shifts total across all `D` days (a `B` day counts as **2** toward `K`).
- **H9**: nurses have pre-approved leave days (from the `leaves` input string); must be `R` on every leave day.

## Part B soft cost (for later)

For nurse `i`, let `C_{i,M}, C_{i,A}, C_{i,E}` be shift counts over the roster (a `B` day adds 1 to both `C_{i,M}` and `C_{i,A}`; `R` days don't count). Let `μ_i = (C_{i,M}+C_{i,A}+C_{i,E})/3`. Total cost:

```
C = 9 * Σ_i (1/3) * [(C_{i,M} - μ_i)^2 + (C_{i,A} - μ_i)^2 + (C_{i,E} - μ_i)^2]
```

Lower is better; 0 iff every nurse's M/A/E counts are equal. `C` is always an integer. Part B must first satisfy all Part A hard constraints, then minimize `C`.

## I/O format

```
python part_a.py <input_csv_path> <output_json_path>
python part_b.py <input_csv_path> <output_json_path>
```

Input CSV: header + one data row with columns `N,D,N_s,N_g,m,a,e,T,days,K,leaves`.

- `days`: length-`D` string over `{G,S}`.
- `leaves`: length-`N*D` string over `{L,W}`; the i-th block of `D` chars is nurse `i`'s calendar (`L`=on leave, `W`=available).
- Nurses `0..N_s-1` are surgical; `N_s..N-1` are general. Nurses and days are 0-indexed.
- `T` = time budget in seconds for that instance.

Output JSON: one flat object with keys `"N{i}_{j}"` (nurse `i`, day `j`) → value in `{"M","A","E","R","B"}`, for all `N*D` pairs. If no valid roster exists, write `{}`.

Evaluation: 20-minute wall clock cap for instances with `N<=50, D<=30`. Part A ~80% of grade (efficiency of producing valid rosters), Part B ~20% (validity + cost). Single CPU, 64GB RAM, **no multithreading/multiprocessing/subprocesses**, stdlib only (no extra pip packages) — the grading conda env is `python=3.10`.

## Repo layout

- `A1-starter-code/` — original unmodified starter code (verifier, visualizer, blank part_a/part_b, sample CSVs). Reference only, do not edit.
- `S1/` — an earlier attempt using local search / repair over a random seed (A*-flavored, violation-count heuristic). Superseded by `P1`; kept for reference.
- `P1/` — **current, active implementation.** `P1/part_a.py` is done and passes 1030/1030 on `COL333-A1-CHECKER`'s full test suite (suites 001-003), in ~30s total wall time for the whole suite. See `P1/version1.md` for the original design doc (automaton-based transition legality + per-day bipartite-matching solver + day-by-day DFS with backtracking and undo-deltas). Implementation notes / deviations from that doc, and lessons learned while getting to 1030/1030:
  - The doc describes grouping nurses into equivalence classes for the day-solver's matching step. The actual implementation does **per-nurse** bipartite flow instead (mathematically equivalent result at `N<=50` scale, much less code/bug surface). Class-grouping was deliberately dropped as unnecessary complexity given the problem size caps.
  - The per-day matching is a **min-cost max-flow** (SPFA/successive-shortest-augmenting-path), not plain max-flow. Cost on each nurse's source edge is `-shifts_remaining`, biasing the matching to route today's shifts through nurses with more remaining `K` budget. This is an LCV-style load-balancing heuristic and was essential, not optional: a tightly-constrained instance (few surgical nurses, `m=a=e=1` so B is the *only* route to daily M+A coverage) timed out under plain max-flow because greedy/random nurse selection kept exhausting one surgical nurse's budget instead of alternating; min-cost routing fixed it (an 18s timeout dropped to 0.04s on the same case).
  - Since a fixed x_B can still admit several different saturating matchings, and only one is computed per attempt, backtracking needs *some* way to try a different matching for the same x_B, not just a different x_B. This is done by generating `NUM_VARIANTS` (currently 5) attempts per x_B — variant 0 is the pure min-cost (load-balanced) matching, variants 1+ add small random cost jitter as a tie-breaker. Without this, several real test cases were falsely reported infeasible because the day-solver only ever explored one matching per x_B.
  - The day-by-day DFS backtracking uses a failure-memo (transposition table) keyed on `(day, sorted per-nurse (is_surgical, prev_shift, days_to_rest, shifts_remaining))`. **`is_surgical` must be part of that key** — two nurses can share identical `(prev_shift, days_to_rest, shifts_remaining)` without being interchangeable, since only a surgical nurse can ever take `B`. Omitting it caused a real, subtle bug: two different underlying states collided onto the same memo key, and a genuinely-infeasible state incorrectly poisoned a genuinely-feasible one that happened to aggregate the same way. Caught via `COL333-A1-CHECKER`, not by construction — worth remembering if the state signature is ever extended further.
  - H9 (forced rest on leave days) is handled by recomputing each nurse's rest-countdown (`days_to_rest`) on every transition into `R`, capped by `min(5, days_until_that_nurse's_next_leave_day - 1)` — this makes the countdown hit 0 exactly on the nurse's next leave day (or after 5 workdays, whichever is sooner), so eligibility for today's shift never needs a separate "is this nurse on leave today" branch beyond a redundant safety-net check. Also applies at initialization (day -1) so a leave on day 0 is handled correctly.
  - The time budget uses `T - 0.3` seconds (not some fraction of `T`) as the search deadline — a fixed fraction like `0.9*T` was too conservative and caused a real, solvable, tight instance to time out ~0.3s before it would have found a solution.
  - `version1.md`'s design targets Part A. Part B (cost-minimizing extension) is not yet built.
- `COL333-A1-CHECKER/` — grading harness. Run from repo root:
  ```
  python3 COL333-A1-CHECKER/check_a.py evaluate P1
  python3 COL333-A1-CHECKER/check_a.py evaluate P1 --analysis   # writes P1/evaluation/analysis.md
  ```
  Requires `P1/part_a.py` to exist. Results land in `P1/evaluation/`.

## Submission constraints (matters for how P1 code is structured)

Gradescope submission is a zip containing only `part_a.py`, `part_b.py`, `report.txt`, `group.txt` — **no other files**. So `P1/part_a.py` must be fully self-contained (no imports from sibling modules other than stdlib), and `P1/part_b.py` may `import part_a` (both ship together) but not any other local module. Don't factor shared logic into a separate `common.py` etc. — it won't be included in the submission zip and will break Gradescope's sanity check.

`verifier.py` and `visualizer.py` in `P1/` are provided/reference tooling, not to be modified, and not part of the submission zip.
