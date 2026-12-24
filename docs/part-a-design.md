# Nurse Scheduling — Design & Abstracted Pseudocode

This document captures the finalized design for the automaton + day-solver + backtracking search approach to Part A (and the Part B hooks). This is structure/pseudocode, not runnable code.

## 1. The Permanent Automaton (built once, reused for every test case)

**Node = (prev_shift, day_type, nurse_type, days_to_rest, shift_bucket)**

- `prev_shift ∈ {M, A, E, B, R, START}` — what the nurse did the previous day
- `day_type ∈ {S, G}` — surgical or general day (today)
- `nurse_type ∈ {surgical, general}`
- `days_to_rest ∈ {0, 1, 2, 3, 4, 5}` — consecutive workdays left before mandatory rest (H5)
- `shift_bucket ∈ {0, 1, ≥2}` — how many shifts of budget K are left (H8), bucketed so the graph doesn't depend on K

Total size: 6 × 2 × 2 × 6 × 3 = 432 (small, safe to fully enumerate).

### Edges (the only legal transitions)

- From any node, **taking R** → resets `days_to_rest` to 5, `prev_shift` becomes R. Always legal (no budget cost).
- From a node with `days_to_rest = j ≥ 1` and `shift_bucket ≠ 0`, **taking M/A/E** → `days_to_rest` becomes `j − 1`, `shift_bucket` decrements by 1 (rebucketed).
- **Taking B** (only if `nurse_type = surgical` and `day_type = S`) → same `days_to_rest` decrement, but `shift_bucket` decrements by 2, and only legal if `shift_bucket = ≥2` beforehand.
- From `days_to_rest = 0` → **only R is legal** (H5 forces rest).
- H2 / H3 / H6 filters on top of the above: block M after M, block M after E, block M or A the day after B.

### Do NOT add

- Self-loops on `days_to_rest` while working
- Jumps of more than 1 step
- Leave-schedule-conditioned edges

None of these are ever legal under H5 alone.

## 2. Per-Nurse Runtime Vector (this actually exists per test case)

For nurse `i`, maintain:

```
nurse[i] = {
  current_node: (prev_shift, day_type, nurse_type, days_to_rest, shift_bucket),
  real_shifts_remaining: exact integer (not bucketed),
  leave_days: set of days nurse i is on leave (static, from input)
}
```

The graph only ever answers "is this transition legal." The real integer `real_shifts_remaining` is the source of truth — always decrement it exactly (by 1 or 2), then recompute which bucket it falls into. **Never** derive the new bucket from the old bucket alone.

## 3. The `days_to_rest = 0` Recompute (H9 folded in)

Whenever a nurse's `days_to_rest` hits 0 (forcing R that day), recompute the *next* value at the moment they leave R, using their static leave calendar:

```
next_days_to_rest = min(5, days_until_this_nurse's_next_leave_day − 1)
```

This is safe (doesn't forbid any legal schedule) because leave was always going to force R on that day regardless of the counter — this just makes the counter reach 0 exactly when the forced rest happens, instead of carrying unused slack. It also means you don't need a separate "is today a leave day" filter layered on top — one mechanism covers both H5 and H9.

Recompute is cheap: only triggered when a nurse actually resets, only requires checking that one nurse's leave list.

## 4. Equivalence Classes (why the search stays small)

Group all nurses currently sharing the same `current_node` into one class:

```
classes = { node_signature: [list of nurse_ids in this state] }
```

Nurses within a class are interchangeable for every hard constraint (H1–H9) — same legal transitions, same eligibility. **Never branch over which specific nurse from a class fills a slot** for Part A; pick a canonical representative. This is the main thing that keeps the search small — you're deciding *counts per class*, not identities.

## 5. Day Solver (satisfies H4, H7)

Input: today's class counts, `day_type`, staffing targets `(m, a, e)`.

```
for x_B in candidate_range(day_type, m, a, eligible_surgical_count):
    # candidate_range: if day_type == S, x_B from 1 to min(m, a, eligible surgical nurses)
    #                  if day_type == G, x_B = 0 only

    build bipartite graph:
        left nodes  = eligible nurses (or class-representatives)
        right nodes = M (capacity m − x_B), A (capacity a − x_B),
                      E (capacity e), B (capacity x_B, edges only from eligible surgical nurses)
        edge (nurse, shift) exists iff automaton says it's legal from nurse's current node

    run max-flow / bipartite b-matching

    if all capacities saturated:
        leftover unmatched nurses -> assign R
        return this as a candidate valid day-assignment
    else:
        try next x_B

if no x_B works:
    this day has no feasible assignment -> signal failure upward
```

For Part B, when choosing which nurse-in-a-class fills the matching's slot, prefer the nurse whose personal `(C_M, C_A, C_E)` history is most unbalanced toward needing this shift type (this is where symmetry between same-class nurses legitimately breaks).

## 6. Outer Search Loop (day-by-day DFS with backtracking)

```
stack = []                      # one frame per day, holds resumable state
day = 0
initialize all nurse[i] at day −1 as prev_shift = R, days_to_rest = 5

while day < D:
    frame = get_or_create_frame(day)

    result = day_solver.try_next_option(frame)   # resumable: tries next untried x_B
                                                    # (and next untried matching if needed)

    if result is SUCCESS:
        apply result: update each nurse[i].current_node, real_shifts_remaining
        push undo-delta for changed nurses onto frame
        record result as part of the answer roster
        day += 1
    else:
        # day_solver exhausted all options for this day
        pop frame, discard its partial answer entries
        if stack is empty:
            report INFEASIBLE
        day -= 1
        restore nurse states using the undo-deltas from the popped frame
        # loop continues: the day we backtracked into will now try its NEXT option
```

### Key points this makes explicit

- **Each day's frame is a resumable iterator**, not a fresh recomputation — it remembers which `x_B` values (and which matchings, if tie-breaking search is used) it has already tried, so backtracking into a day tries the *next* option, not the same one again.
- **Undo via deltas**, not full snapshots: only nurses that actually changed state that day need to be restored on backtrack.
- The accumulated answer (`record result as part of the answer roster`) is the final output buffer — on backtrack, discard only the entries for the day being undone.

## 7. Optional but Recommended Additions

- **Transposition table**: key = `(day, sorted class-count signature)`. If a day+state combination already failed to lead anywhere, skip re-exploring it.
- **Feasibility pre-check** before search starts: for each surgical day, check that enough surgical nurses could *possibly* be available (not all on leave / not all forced to rest by H5 in the worst case) to cover `x_B ≥ 1`. If impossible for any day, report infeasible immediately without searching.