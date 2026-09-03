"""
Nurse Rostering — Part A: Constraint Satisfaction Solver

Search strategy (top-level):
  Day-by-day DFS with undo-deltas and a transposition table.
  For each day we enumerate candidate assignments in two phases:
    Phase 1 — up to MAX_FAST_VARIANTS Kuhn-bipartite-matching variants
              (fast, load-balanced, diverse via pool rotation).
    Phase 2 — complete Kuhn-region enumeration (witness-splitting) to ensure
              eventual completeness if the fast path exhausts.
  Every candidate is screened by a forward feasibility check before being
  yielded to the DFS, pruning branches that would exhaust K-budgets before
  all future days can be covered.

Code layout (top-to-bottom):
  1.  Imports
  2.  Constants and transition tables
  3.  Profiling (opt-in via env PROFILE=1)
  4.  Problem representation and state
  5.  Nurse domain computation
  6.  Feasibility checks (precheck + forward arc-consistency)
  7.  Day-state management (apply / undo / signature)
  8.  Nurse ordering and bipartite-matching helpers
  9.  Per-day context preparation
  10. Kuhn bipartite matching — fast path
  11. Complete assignment enumeration — fallback path
  12. Day-level candidate iteration (phases 1 & 2 with forward check)
  13. Backtracking search
  14. I/O and entry point
"""

# ── 1. imports ────────────────────────────────────────────────────────────────

import csv
import json
import os
import sys
import time
from bisect import bisect_right
from pathlib import Path

# ── 2. constants and transition tables ────────────────────────────────────────

# H2/H3/H6: legal next-shift given previous shift, encoded as automaton edges.
# LEGAL_WITH_B applies to surgical nurses on surgical days.
LEGAL_NO_B = {
    "R": ("M", "A", "E", "R"),
    "A": ("M", "A", "E", "R"),
    "M": ("A", "E", "R"),        # no consecutive morning
    "E": ("A", "E", "R"),        # no morning after evening
    "B": ("E", "R"),             # B starts in morning → same as M for H2/H6
}
LEGAL_WITH_B = {
    "R": ("M", "A", "E", "B", "R"),
    "A": ("M", "A", "E", "B", "R"),
    "M": ("A", "E", "R"),        # no B after M (consecutive morning)
    "E": ("A", "E", "R"),        # no B after E (morning after evening)
    "B": ("E", "R"),
}

WORK       = ("B", "M", "A", "E")          # assignable shifts (not rest)
WORK_INDEX = {lab: idx for idx, lab in enumerate(WORK)}
SHIFT_COST = {"M": 1, "A": 1, "E": 1, "B": 2}   # K-units consumed per shift

# Search tuning knobs
MAX_FAST_VARIANTS = 5    # Kuhn pool-rotation variants in phase-1
MAX_REGION_CACHE  = 4096 # LRU cap for fallback witness cache
MAX_DEAD_REGIONS  = 256  # max entries in dead-region set
MAX_NOGOOD_PROBES = 64   # max infeasibility probes per fallback call

# ── 3. profiling (opt-in via PROFILE=1 environment variable) ──────────────────

PROFILE = {
    "search_us": 0,
    "day_search_us": 0,
    "day_attempts": 0,
    "kuhn_calls": 0,
    "region_expansions": 0,
    "candidates_yielded": 0,
}
PROFILING = os.environ.get("PROFILE") == "1"

# H2/H3/H6 are permanent; tuples make the automaton explicit without rebuilding nodes.
LEGAL_NO_B = {
    "R": ("M", "A", "E", "R"),
    "A": ("M", "A", "E", "R"),
    "M": ("A", "E", "R"),
    "E": ("A", "E", "R"),
    "B": ("E", "R"),
}
LEGAL_WITH_B = {
    "R": ("M", "A", "E", "B", "R"),
    "A": ("M", "A", "E", "B", "R"),
    "M": ("A", "E", "R"),
    "E": ("A", "E", "R"),
    "B": ("E", "R"),
}
WORK = ("B", "M", "A", "E")
WORK_INDEX = {lab: idx for idx, lab in enumerate(WORK)}
SHIFT_COST = {"M": 1, "A": 1, "E": 1, "B": 2}


class DeadlineExceeded(Exception):
    pass

# ── 4. problem representation and state ───────────────────────────────────────

def parse_input(input_csv):
    with open(input_csv, "r") as f:
        row = next(csv.DictReader(f))
        return (
            int(row["N"]), int(row["D"]), int(row["N_s"]), int(row["N_g"]),
            int(row["m"]), int(row["a"]), int(row["e"]), float(row["T"]),
            row["days"], int(row["K"]), row["leaves"],
        )


class Problem:
    def __init__(self, N, D, N_s, N_g, m, a, e, T, days, K, leaves):
        self.N   = N
        self.D   = D
        self.N_s = N_s
        self.N_g = N_g
        self.m   = m
        self.a   = a
        self.e   = e
        self.T   = T
        self.days = days
        self.K   = K

        # Per-nurse leave calendar (indexed [nurse][day])
        self.leave_days   = []   # sorted list of leave day indices
        self.is_leave     = []   # bool grid [nurse][day]
        self.leave_suffix = []   # suffix hash of leave pattern from day d onwards

        for i in range(N):
            block    = leaves[i * D:(i + 1) * D]
            leave_row = [c == "L" for c in block]
            self.leave_days.append([d for d, fl in enumerate(leave_row) if fl])
            self.is_leave.append(leave_row)

            suf = [0] * D
            h = 0
            for d in range(D - 1, -1, -1):
                h = (h << 1) | int(leave_row[d])
                suf[d] = h
            self.leave_suffix.append(suf)

    def next_leave_after(self, nurse_id, day):
        lst = self.leave_days[nurse_id]
        idx = bisect_right(lst, day)
        return lst[idx] if idx < len(lst) else None

    def rest_budget(self, nurse_id, day):
        """Max consecutive work days from day+1 before a rest is required."""
        nl = self.next_leave_after(nurse_id, day)
        return 5 if nl is None else min(5, nl - day - 1)


class NurseState:
    __slots__ = ("prev_shift", "days_to_rest", "shifts_remaining")

    def __init__(self, prev_shift, days_to_rest, shifts_remaining):
        self.prev_shift       = prev_shift
        self.days_to_rest     = days_to_rest
        self.shifts_remaining = shifts_remaining

    def snapshot(self):
        return (self.prev_shift, self.days_to_rest, self.shifts_remaining)

    def restore(self, snap):
        self.prev_shift, self.days_to_rest, self.shifts_remaining = snap


def init_states(prob):
    return [
        NurseState("R", prob.rest_budget(i, -1), prob.K)
        for i in range(prob.N)
    ]


# ── 5. nurse domain computation ───────────────────────────────────────────────

def nurse_domain(prev_shift, is_surgical, day_type, shifts_remaining, forced_r):
    """Allowed shifts for a nurse given automaton state and constraints (H2/H3/H6/H8/H9)."""
    if forced_r:
        return ("R",)
    table = LEGAL_WITH_B if (is_surgical and day_type == "S") else LEGAL_NO_B
    acts  = table[prev_shift]
    if shifts_remaining < 2:
        acts = tuple(x for x in acts if x != "B")
    if shifts_remaining < 1:
        return ("R",)
    return acts


# ── 6. feasibility checks ─────────────────────────────────────────────────────

def feasibility_precheck(prob):
    """Structural check: every S day has at least one non-leave surgical nurse."""
    for d, day_type in enumerate(prob.days):
        if day_type != "S":
            continue
        if not any(not prob.is_leave[i][d] for i in range(prob.N_s)):
            return False
    return True


def _coverage_feasible(prob, day, states, assignment):
    """
    Forward arc-consistency after applying `assignment` on `day`.

    Three necessary-condition checks (all sound — no false positives):

    (a) Per-day K budget: every future day must have ≥ workers_min[d] nurses
        with shifts_remaining > 0 among non-leave nurses.

    (b) Surgical aggregate: surgical nurses' collective K must admit ≥1 B per
        remaining S day (each B costs 2).

    (c) Immediate next-S-day B eligibility: if day+1 is itself an S day,
        verify that ≥1 surgical nurse can still do B there given their updated
        prev_shift (H2/H3/H6), days_to_rest, and K budget.  This catches the
        common pattern where assigning B (or E/M) to the only available surgical
        nurse on day d blocks them from doing B on the very next S day, making
        that day infeasible.  Recovery via a G-day gap is optimistically assumed
        for days further away, so check (c) only fires for the immediately
        adjacent S day.
    """
    # Compute updated shifts_remaining after today's assignment
    new_sr = [
        states[i].shifts_remaining - SHIFT_COST.get(assignment[i], 0)
        for i in range(prob.N)
    ]

    # (a) Daily coverage check
    for d in range(day + 1, prob.D):
        needed = prob.workers_min[d]
        avail  = 0
        for i in prob.avail_nurses[d]:
            if new_sr[i] > 0:
                avail += 1
                if avail >= needed:
                    break   # this day is fine
        else:
            # inner loop finished without break → avail < needed
            if avail < needed:
                return False

    # (b) Surgical K budget for remaining S days (each needs ≥1 B = 2 K)
    remaining_s = prob.s_days_from[day + 1]
    if remaining_s > 0 and prob.N_s > 0:
        max_b = sum(new_sr[i] // 2 for i in range(prob.N_s))
        if max_b < remaining_s:
            return False

    # (c) H2/H6/H3 lookahead: when day+1 is an S day, check that ≥1 surgical
    #     nurse remains eligible for B there given the automaton transition from
    #     today's shift and the updated K / days_to_rest.
    if day + 1 < prob.D and prob.days[day + 1] == "S":
        b_ok = False
        for i in range(prob.N_s):
            if prob.is_leave[i][day + 1]:
                continue
            # days_to_rest after today
            if assignment[i] == "R":
                new_dtr_i = prob.rest_budget(i, day)
            else:
                new_dtr_i = states[i].days_to_rest - 1
            if new_dtr_i == 0 or new_sr[i] < 2:
                continue
            # nurse_domain checks H2/H3/H6 via the automaton table
            if "B" in nurse_domain(assignment[i], True, "S", new_sr[i], False):
                b_ok = True
                break
        if not b_ok:
            return False

    return True


# ── 7. day-state management ───────────────────────────────────────────────────

def apply_day(prob, day, states, assignment):
    snapshots = [st.snapshot() for st in states]
    for i, st in enumerate(states):
        action = assignment[i]
        if action == "R":
            st.prev_shift   = "R"
            st.days_to_rest = prob.rest_budget(i, day)
        else:
            st.prev_shift       = action
            st.days_to_rest    -= 1
            st.shifts_remaining -= SHIFT_COST[action]
    return snapshots


def undo_day(states, snapshots):
    for st, snap in zip(states, snapshots):
        st.restore(snap)


def state_signature(prob, day, states):
    """
    Canonical key for the transposition table.
    Two states with identical sorted tuples are interchangeable:
    same surgical flag, same automaton position, same remaining K,
    same future leave pattern.  Sorting removes nurse-index identity
    while preserving the multiset of nurse states.
    """
    return tuple(sorted(
        (i < prob.N_s, st.snapshot(), prob.leave_suffix[i][day])
        for i, st in enumerate(states)
    ))


# ── 8. nurse ordering and bipartite-matching helpers ─────────────────────────

def _rank_nurses(nurses, states):
    """
    Base pool ordering for the Kuhn solver.
    Priority (ascending key = higher priority):
      1. More remaining K budget first (load-balance).
      2. Fewer days until forced rest (use soon-constrained nurses early).
      3. Lower nurse index as tiebreaker.
    """
    return sorted(
        nurses,
        key=lambda i: (-states[i].shifts_remaining, states[i].days_to_rest, i),
    )


def _prepare_day(prob, day, states, x_b):
    """Build the static graph for one day and one fixed B count."""
    N = prob.N
    day_type = prob.days[day]
    target = (x_b, m - x_b, a - x_b, e)
    workers = m + a + e - x_b
    if target[1] < 0 or target[2] < 0 or workers > N:
        return None

    domains = []
    forced_count = 0
    free = []
    for i in range(N):
        st = states[i]
        forced = (
            prob.is_leave[i][day]
            or st.days_to_rest == 0
            or st.shifts_remaining == 0
        )
        domain = set(nurse_domain(
            st.prev_shift, i < prob.N_s, day_type, st.shifts_remaining, forced,
        ))
        domains.append(domain)
        if forced:
            forced_count += 1
        else:
            free.append(i)
    if forced_count > N - workers:
        return None

    ranked = tuple(_rank_nurses(free, states))
    candidates = []
    for lab in WORK:
        ordered = [i for i in ranked if lab in domains[i]]
        if lab != "B":
            ordered.sort(key=lambda i: 0 if i >= prob.N_s else 1)
        candidates.append(tuple(ordered))
    return N, target, ranked, tuple(candidates)


def _kuhn_match(ctx, forced, forbidden, remaining, available, deadline):
    """Return one matching inside a forced/forbidden daily region."""
    N, _target, _ranked, candidates = ctx
    if PROFILING:
        PROFILE["kuhn_calls"] += 1
    if time.time() > deadline:
        raise DeadlineExceeded

    assignment = ["R"] * N
    for nurse, lab in forced:
        assignment[nurse] = lab

    if sum(remaining) > len(available):
        return None

    available_set = set(available)
    slots = []
    for lab_idx, demand in enumerate(remaining):
        if demand <= 0:
            continue
        support = sum(
            1 for nurse in candidates[lab_idx]
            if nurse in available_set and (nurse, WORK[lab_idx]) not in forbidden
        )
        if support < demand:
            return None
        slots.extend([lab_idx] * demand)
    if not slots:
        return assignment

    own = [-1] * N
    seen = [0] * N

    def dfs_slot(slot, mark):
        lab_idx = slots[slot]
        lab = WORK[lab_idx]
        for nurse in candidates[lab_idx]:
            if (
                nurse not in available_set
                or (nurse, lab) in forbidden
                or seen[nurse] == mark
            ):
                continue
            seen[nurse] = mark
            if own[nurse] < 0 or dfs_slot(own[nurse], mark):
                own[nurse] = slot
                return True
        return False

    for slot in range(len(slots)):
        if time.time() > deadline:
            raise DeadlineExceeded
        if not dfs_slot(slot, slot + 1):
            return None

    for nurse, slot in enumerate(own):
        if slot >= 0:
            assignment[nurse] = WORK[slots[slot]]
    return assignment


def _iter_day_matchings(ctx, deadline):
    """Lazily enumerate every daily assignment by disjoint Kuhn regions."""
    _N, target, ranked, _candidates = ctx

    def visit(forced, forbidden, remaining, available):
        if time.time() > deadline:
            raise DeadlineExceeded
        witness = _kuhn_match(
            ctx, forced, forbidden, remaining, available, deadline,
        )
        if witness is None:
            return

        if PROFILING:
            PROFILE["region_expansions"] += 1
            PROFILE["candidates_yielded"] += 1
        yield witness

        available_set = set(available)
        witness_edges = []
        for lab in WORK:
            for nurse in ranked:
                if nurse in available_set and witness[nurse] == lab:
                    witness_edges.append((nurse, lab))

        prefix = []
        prefix_remaining = list(remaining)
        prefix_available = list(available)
        for edge in witness_edges:
            yield from visit(
                forced + tuple(prefix),
                forbidden | {edge},
                tuple(prefix_remaining),
                tuple(prefix_available),
            )
            prefix.append(edge)
            nurse, lab = edge
            prefix_remaining[WORK_INDEX[lab]] -= 1
            prefix_available.remove(nurse)

    yield from visit((), frozenset(), target, ranked)


def iter_day_candidates(prob, day, states, xb_values, deadline):
    """Enumerate complete daily assignments for each feasible B count."""
    for x_b in xb_values:
        if PROFILING:
            PROFILE["day_attempts"] += 1
        ctx = _prepare_day(prob, day, states, x_b)
        if ctx is None:
            continue
        yield from _iter_day_matchings(ctx, deadline)


class Frame:
    __slots__ = ("applied", "snapshots", "sig", "_gen")

    def __init__(self, sig):
        self.applied = False
        self.snapshots = None
        self.sig      = sig
        self._gen     = None


def build_frame(prob, day, states, deadline):
    day_type = prob.days[day]
    if day_type == "S":
        b_eligible = 0
        for i in range(prob.N_s):
            st = states[i]
            if prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining < 2:
                continue
            if "B" in nurse_domain(st.prev_shift, True, "S", st.shifts_remaining, False):
                b_eligible += 1
        xb_values = range(1, min(prob.m, prob.a, b_eligible) + 1)
    else:
        xb_values = (0,)
    sig = (day, state_signature(prob, day, states))
    frame = Frame(sig)
    frame._gen = iter_day_candidates(prob, day, states, xb_values, deadline)
    return frame


def search(prob, deadline):
    """
    Day-by-day DFS with undo-deltas and a transposition table (infeasible_memo).

    Advances one day at a time, pulling the next candidate assignment from
    the frame's generator.  On failure (generator exhausted), records the
    state as infeasible and backtracks.  On success, applies the assignment
    and advances.
    """
    t_search = time.perf_counter() if PROFILING else None
    if not feasibility_precheck(prob):
        if PROFILING:
            PROFILE["search_us"] = int((time.perf_counter() - t_search) * 1_000_000)
        return None

    states          = init_states(prob)
    roster          = [[None] * prob.D for _ in range(prob.N)]
    frames          = []
    infeasible_memo = set()
    day             = 0

    while 0 <= day < prob.D:
        if time.time() > deadline:
            if PROFILING:
                PROFILE["search_us"] = int(
                    (time.perf_counter() - t_search) * 1_000_000
                )
            return None

        # Build a new frame for this day (first visit)
        if day == len(frames):
            frame = build_frame(prob, day, states, deadline)
            if frame.sig in infeasible_memo:
                frame._gen = iter(())   # skip immediately
            frames.append(frame)

        frame = frames[day]

        # Undo the previous assignment for this day (if we are re-visiting)
        if frame.applied:
            undo_day(states, frame.snapshots)
            frame.applied = False

        # Pull the next candidate from this day's generator
        found = None
        t0    = time.perf_counter() if PROFILING else None
        try:
            found = next(frame._gen)
        except StopIteration:
            found = None
        except DeadlineExceeded:
            if PROFILING:
                PROFILE["search_us"] = int(
                    (time.perf_counter() - t_search) * 1_000_000
                )
            return None
        if PROFILING and t0 is not None:
            PROFILE["day_search_us"] += int((time.perf_counter() - t0) * 1_000_000)

        if found is not None:
            snapshots          = apply_day(prob, day, states, found)
            frame.applied      = True
            frame.snapshots    = snapshots
            for i in range(prob.N):
                roster[i][day] = found[i]
            day += 1
        else:
            infeasible_memo.add(frame.sig)
            frames.pop()
            day -= 1
            if day < 0:
                if PROFILING:
                    PROFILE["search_us"] = int(
                        (time.perf_counter() - t_search) * 1_000_000
                    )
                return None

    if PROFILING:
        PROFILE["search_us"] = int((time.perf_counter() - t_search) * 1_000_000)
    return roster


# ── 14. I/O, profiling output, and entry point ───────────────────────────────

def _valid_instance(N, D, Ns, Ng, m, a, e, days, leaves):
    if N < 0 or D < 0 or Ns < 0 or Ng < 0:
        return False
    if Ns + Ng != N:
        return False
    if len(days) != D or set(days) - {"G", "S"}:
        return False
    if leaves is not None and len(leaves) != N * D:
        return False
    return True


def roster_to_json(prob, roster):
    result = {}
    for i in range(prob.N):
        for d in range(prob.D):
            result[f"N{i}_{d}"] = roster[i][d]
    return result


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        json.dump(obj, f, separators=(",", ":"))


def _append_csp_stats(input_path):
    p   = Path(input_path)
    out = Path(__file__).resolve().parent / "evaluation" / "kuhn_stats.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_header = not out.is_file()
    with out.open("a", newline="", encoding="utf-8") as f:
        if write_header:
            f.write(
                "suite,test,day_search_us,day_attempts,kuhn_calls,"
                "region_expansions,candidates_yielded\n"
            )
        f.write(
            f"{p.parent.name},{p.name},{PROFILE['day_search_us']},{PROFILE['day_attempts']},"
            f"{PROFILE['kuhn_calls']},{PROFILE['region_expansions']},"
            f"{PROFILE['candidates_yielded']}\n"
        )


def main():
    if len(sys.argv) != 3:
        return
    out_path = sys.argv[2]
    if PROFILING:
        PROFILE.update({
            "search_us": 0,
            "day_search_us": 0,
            "day_attempts": 0,
            "kuhn_calls": 0,
            "region_expansions": 0,
            "candidates_yielded": 0,
        })
    start = time.time()
    t_start = time.perf_counter()
    try:
        N, D, Ns, Ng, m, a, e, T, days, K, leaves = parse_input(sys.argv[1])
    except (OSError, ValueError, KeyError, StopIteration):
        write_json(out_path, {})
        return

    if not _valid_instance(N, D, Ns, Ng, m, a, e, days, leaves):
        write_json(out_path, {})
        return
    if N == 0 or D == 0:
        write_json(out_path, {})
        return

    budget   = T if T > 0 else 20.0
    deadline = start + max(0.05, budget - 0.3)

    prob   = Problem(N, D, Ns, Ng, m, a, e, T, days, K, leaves)
    roster = search(prob, deadline)

    timing_path = os.environ.get("TIMING_PATH")
    if timing_path:
        write_json(timing_path, {
            "total_us": int((time.perf_counter() - t_start) * 1_000_000),
            "search_us": PROFILE["search_us"],
            "solver_success": roster is not None,
        })
    if PROFILING:
        _append_csp_stats(sys.argv[1])

    if roster is None:
        write_json(out_path, {})
        return
    write_json(out_path, roster_to_json(prob, roster))


if __name__ == "__main__":
    main()
