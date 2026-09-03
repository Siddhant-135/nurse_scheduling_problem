"""
Nurse Rostering — Part A.
"""

# ##############################################################################
# 1. LOGISTICS
# ##############################################################################
# (1) imports  (2) knobs / tables that aren't the automaton  (3) profiling
# then parse_input.

import csv
import json
import os
import sys
import time
from bisect import bisect_right
from pathlib import Path

WORK       = ("B", "M", "A", "E")
WORK_INDEX = {lab: idx for idx, lab in enumerate(WORK)}
SHIFT_COST = {"M": 1, "A": 1, "E": 1, "B": 2}   # H8: B eats 2 of K
AUGPATH_WARMUP_VARIANTS = 2

PROFILE = {
    "search_us": 0,
    "day_search_us": 0,
    "day_attempts": 0,
    "AugPath_matching_calls": 0,
    "region_expansions": 0,
    "candidates_yielded": 0,
}
PROFILING = os.environ.get("PROFILE") == "1"


class DeadlineExceeded(Exception):
    pass


def parse_input(input_csv):
    with open(input_csv, "r") as f:
        row = next(csv.DictReader(f))
        return (
            int(row["N"]), int(row["D"]), int(row["N_s"]), int(row["N_g"]),
            int(row["m"]), int(row["a"]), int(row["e"]), float(row["T"]),
            row["days"], int(row["K"]), row["leaves"],
        )


# ##############################################################################
# 2. CLASSES
# ##############################################################################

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


class Frame:
    __slots__ = ("applied", "snapshots", "sig", "_gen")

    def __init__(self, sig):
        self.applied = False
        self.snapshots = None
        self.sig      = sig
        self._gen     = None


# ##############################################################################
# 3. NURSE-LEVEL CONSTRAINTS
# ##############################################################################
#
# Hard constraints, where they actually live:
#
#   H1  one label in {M,A,E,R,B} per (nurse, day). B = surgical only.
#       domain here; matching fills every nurse; B-list is surgical-only.
#   H2  no two consecutive mornings.  {M,B} both count as morning.
#       automaton: after M/B, next is A/E/R (no M, no B).
#   H3  no morning after evening.
#       automaton: after E, next is A/E/R.
#   H4  exact daily m / a / e. B counts toward both m and a.
#       NOT here — that's the day's target tuple + saturating matching.
#   H5  no 6 consecutive work days. D<=5: ignore.
#       days_to_rest, forced R when it hits 0. leave days also reset it.
#   H6  B today => tomorrow is R or E, not M/A.
#       automaton after B: only E, R.
#   H7  every S day has ≥1 B.
#       xb_values starts at 1 on S days. precheck: some surgical not on leave.
#   H8  ≤K shift-units total. B costs 2.
#       shifts_remaining; drop B if <2, force R if <1.
#   H9  leave day => R.
#       forced_r in nurse_domain; leave calendar on Problem.
#
# So this section is H1/H2/H3/H5/H6/H8/H9 on a single nurse.
# H4 + H7 need the whole day; they fire in §4 / matching.
# apply_day is where the automaton actually walks forward.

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


def _rank_nurses(nurses, states):
    """
    Base pool ordering for AugPath_matching.
    Priority (ascending key = higher priority):
      1. More remaining K budget first (load-balance).
      2. Fewer days until forced rest (use soon-constrained nurses early).
      3. Lower nurse index as tiebreaker.
    """
    return sorted(
        nurses,
        key=lambda i: (-states[i].shifts_remaining, states[i].days_to_rest, i),
    )


# ##############################################################################
# 4. DAY-LEVEL MACHINERY
# ##############################################################################
# H4 lives in _prepare_day (the (B, M, A, E) demand).
# H7: S day => x_B >= 1, and the precheck below.
# apply/undo walk H2/H3/H5/H6/H8 into the next day's NurseState.

def feasibility_precheck(prob):
    """Structural check: every S day has at least one non-leave surgical nurse."""
    for d, day_type in enumerate(prob.days):
        if day_type != "S":
            continue
        if not any(not prob.is_leave[i][d] for i in range(prob.N_s)):
            return False
    return True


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


def _prepare_day(prob, day, states, x_b):
    """Build the static graph for one day and one fixed B count."""
    N = prob.N
    day_type = prob.days[day]
    target = (x_b, prob.m - x_b, prob.a - x_b, prob.e)
    workers = prob.m + prob.a + prob.e - x_b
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


# ##############################################################################
# 5. AUGPATH MACHINERY
# ##############################################################################
# One saturating matching, or none. Warmup = 2 rotations of the ranked pool.
# _iter_day_matchings is the complete leftover generator (witness split).

def _AugPath_matching(ctx, forced, forbidden, remaining, available, deadline):
    """Return one matching inside a forced/forbidden daily region."""
    N, _target, _ranked, candidates = ctx
    if PROFILING:
        PROFILE["AugPath_matching_calls"] += 1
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


def _rotated_context(ctx, order, n_s):
    """Reorder each label's candidates while preserving its eligibility set."""
    N, target, _ranked, candidates = ctx
    candidate_sets = tuple(set(group) for group in candidates)
    rotated = []
    for lab_idx, lab in enumerate(WORK):
        group = [nurse for nurse in order if nurse in candidate_sets[lab_idx]]
        if lab != "B":
            group.sort(key=lambda nurse: 0 if nurse >= n_s else 1)
        rotated.append(tuple(group))
    return N, target, tuple(order), tuple(rotated)


def _iter_AugPath_warmup(ctx, prob, deadline):
    """Yield up to five distinct rotated AugPath_matching assignments."""
    _N, target, ranked, _candidates = ctx
    workers = sum(target)
    seen = set()
    variant_count = min(AUGPATH_WARMUP_VARIANTS, max(1, len(ranked)))

    for rotation in range(variant_count):
        order = ranked[rotation:] + ranked[:rotation]
        rotated_ctx = _rotated_context(ctx, order, prob.N_s)
        assignment = None
        for pool in (order[:workers], order):
            assignment = _AugPath_matching(
                rotated_ctx, (), frozenset(), target, pool, deadline,
            )
            if assignment is not None:
                break
        if assignment is None:
            if rotation == 0:
                return
            continue
        key = tuple(assignment)
        if key in seen:
            continue
        seen.add(key)
        if PROFILING:
            PROFILE["candidates_yielded"] += 1
        yield assignment


def _iter_day_matchings(ctx, deadline, skip):
    """Lazily enumerate every daily assignment by disjoint matching regions."""
    _N, target, ranked, _candidates = ctx

    def visit(forced, forbidden, remaining, available):
        if time.time() > deadline:
            raise DeadlineExceeded
        witness = _AugPath_matching(
            ctx, forced, forbidden, remaining, available, deadline,
        )
        if witness is None:
            return

        if PROFILING:
            PROFILE["region_expansions"] += 1
        if tuple(witness) not in skip:
            if PROFILING:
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


# ##############################################################################
# 6. FORWARD PRUNE HEURISTICS
# ##############################################################################
# Sound. If these fail, that assignment cannot finish the remaining S days.
# Aggregate: leftover surgical K//2 vs leftover S days.
# Interval: same idea, but consecutive-B + leave, every [L,R] window.

def _aggregate_b_capacity_feasible(prob, next_day, states):
    """Check that surgical K can pay for one B on every remaining S day."""
    remaining_s = prob.days.count("S", next_day)
    capacity = sum(
        states[i].shifts_remaining // 2 for i in range(prob.N_s)
    )
    return capacity >= remaining_s


def _interval_b_capacity_feasible(prob, next_day, states):
    """
    Check every future interval against an optimistic surgical B capacity.

    Every non-B day is treated as rest, so capacity is overestimated. A failed
    check is therefore a sound proof that the state cannot be completed.
    """
    if next_day >= prob.D:
        return True

    D = prob.D
    s_prefix = [0] * (D + 1)
    for d in range(next_day, D):
        s_prefix[d + 1] = s_prefix[d] + (prob.days[d] == "S")
    if s_prefix[D] == 0:
        return True

    capacity = [[0] * D for _ in range(D)]
    for i in range(prob.N_s):
        st = states[i]
        k_cap = st.shifts_remaining // 2
        if k_cap == 0:
            continue

        allowed = [False] * D
        for d in range(next_day, D):
            if prob.days[d] != "S" or prob.is_leave[i][d]:
                continue
            if d == next_day and (
                st.days_to_rest == 0
                or "B" not in nurse_domain(
                    st.prev_shift, True, "S", st.shifts_remaining, False,
                )
            ):
                continue
            allowed[d] = True

        for left in range(next_day, D):
            prev_two = 0
            prev_one = 0
            for right in range(left, D):
                best = prev_one
                if allowed[right]:
                    best = max(best, prev_two + 1)
                capacity[left][right] += min(k_cap, best)
                prev_two, prev_one = prev_one, best

    for left in range(next_day, D):
        for right in range(left, D):
            demand = s_prefix[right + 1] - s_prefix[left]
            if capacity[left][right] < demand:
                return False
    return True


def _b_capacity_feasible(prob, day, states, assignment):
    """Temporarily apply one day and run both sound future B checks."""
    snapshots = apply_day(prob, day, states, assignment)
    next_day = day + 1
    try:
        return (
            _aggregate_b_capacity_feasible(prob, next_day, states)
            and _interval_b_capacity_feasible(prob, next_day, states)
        )
    finally:
        undo_day(states, snapshots)


# ##############################################################################
# 7. THE SEARCH BEGINS
# ##############################################################################

def iter_day_candidates(prob, day, states, xb_values, deadline):
    """Try the AugPath warmup, then enumerate all remaining daily assignments."""
    seen = set()

    for x_b in xb_values:
        if PROFILING:
            PROFILE["day_attempts"] += 1
        ctx = _prepare_day(prob, day, states, x_b)
        if ctx is None:
            continue
        for assignment in _iter_AugPath_warmup(ctx, prob, deadline):
            seen.add(tuple(assignment))
            if _b_capacity_feasible(prob, day, states, assignment):
                yield assignment

    for x_b in xb_values:
        if PROFILING:
            PROFILE["day_attempts"] += 1
        ctx = _prepare_day(prob, day, states, x_b)
        if ctx is None:
            continue
        for assignment in _iter_day_matchings(ctx, deadline, seen):
            seen.add(tuple(assignment))
            if _b_capacity_feasible(prob, day, states, assignment):
                yield assignment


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


# ##############################################################################
# 8. FINAL LOGISTICS
# ##############################################################################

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
    out = Path(__file__).resolve().parent / "evaluation" / "AugPath_matching_stats.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_header = not out.is_file()
    with out.open("a", newline="", encoding="utf-8") as f:
        if write_header:
            f.write(
                "suite,test,day_search_us,day_attempts,AugPath_matching_calls,"
                "region_expansions,candidates_yielded\n"
            )
        f.write(
            f"{p.parent.name},{p.name},{PROFILE['day_search_us']},{PROFILE['day_attempts']},"
            f"{PROFILE['AugPath_matching_calls']},{PROFILE['region_expansions']},"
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
            "AugPath_matching_calls": 0,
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
