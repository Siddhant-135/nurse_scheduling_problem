"""Nurse Rostering — Part A.

Find any roster that satisfies H1–H9. CLI:

    python part_a.py <input_csv> <output_json>

Output is a flat JSON object of keys \"N{i}_{j}\" → {M,A,E,R,B}, or {} if
no valid roster is found (or the time budget is exhausted).
"""

import csv
import json
import sys
import time
from bisect import bisect_right
from pathlib import Path


# H2 / H3 / H6 as a shift automaton. LEGAL_WITH_B is only for surgical
# nurses on surgical days (H1 + H7: B is otherwise illegal).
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
SHIFT_COST = {"M": 1, "A": 1, "E": 1, "B": 2}  # H8: B counts as two shifts


class DeadlineExceeded(Exception):
    pass


###################
# Class declarations
#
# Problem holds the static instance: coverage (H4), surgical/general split
# (H1/H7), leave calendars (H9), and the H5 rest budget implied by the next
# leave day. NurseState is the mutable search token (previous shift, days
# until a forced rest, remaining K). Frame is one day's lazy candidate
# stream so the outer DFS can undo and try the next matching.
###################

class Problem:
    def __init__(self, N, D, N_s, N_g, m, a, e, T, days, K, leaves):
        self.N = N
        self.D = D
        self.N_s = N_s
        self.N_g = N_g
        self.m = m
        self.a = a
        self.e = e
        self.T = T
        self.days = days
        self.K = K
        self.leave_days = []
        self.is_leave = []
        self.leave_suffix = []

        for i in range(N):
            block = leaves[i * D:(i + 1) * D]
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
        self.prev_shift = prev_shift
        self.days_to_rest = days_to_rest
        self.shifts_remaining = shifts_remaining

    def snapshot(self):
        return (self.prev_shift, self.days_to_rest, self.shifts_remaining)

    def restore(self, snap):
        self.prev_shift, self.days_to_rest, self.shifts_remaining = snap


class Frame:
    __slots__ = ("applied", "snapshots", "sig", "_gen")

    def __init__(self, sig):
        self.applied = False
        self.snapshots = None
        self.sig = sig
        self._gen = None


###################
# Outer DFS
#
# Variables are days, in chronological order. Each child of a node is a
# complete daily assignment (H4 already satisfied). Heuristics:
#   * H9 / H5 rest countdown is folded into days_to_rest so leave days are
#     just forced-R states, not a separate branch.
#   * On S days, try every feasible x_B ≥ 1 (H7); on G days x_B = 0.
#   * Transposition table keyed on (day, sorted nurse-state multiset),
#     including the surgical flag and remaining leave pattern — two nurses
#     with the same automaton/K are not interchangeable if only one can take B
#     or if their future leaves differ.
#   * Undo via snapshots; first failure of a signature is memoised.
###################

def nurse_domain(prev_shift, is_surgical, day_type, shifts_remaining, forced_r):
    if forced_r:
        return ("R",)
    table = LEGAL_WITH_B if (is_surgical and day_type == "S") else LEGAL_NO_B
    acts = table[prev_shift]
    if shifts_remaining < 2:
        acts = tuple(x for x in acts if x != "B")
    if shifts_remaining < 1:
        return ("R",)
    return acts


def init_states(prob):
    return [
        NurseState("R", prob.rest_budget(i, -1), prob.K)
        for i in range(prob.N)
    ]


def feasibility_precheck(prob):
    """H7 is impossible if every surgical nurse is on leave that S day."""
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
            st.prev_shift = "R"
            st.days_to_rest = prob.rest_budget(i, day)
        else:
            st.prev_shift = action
            st.days_to_rest -= 1
            st.shifts_remaining -= SHIFT_COST[action]
    return snapshots


def undo_day(states, snapshots):
    for st, snap in zip(states, snapshots):
        st.restore(snap)


def state_signature(prob, day, states):
    return tuple(sorted(
        (i < prob.N_s, st.snapshot(), prob.leave_suffix[i][day])
        for i, st in enumerate(states)
    ))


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
    frame = Frame((day, state_signature(prob, day, states)))
    frame._gen = iter_day_candidates(prob, day, states, xb_values, deadline)
    return frame


def search(prob, deadline):
    if not feasibility_precheck(prob):
        return None

    states = init_states(prob)
    roster = [[None] * prob.D for _ in range(prob.N)]
    frames = []
    infeasible_memo = set()
    day = 0

    while 0 <= day < prob.D:
        if time.time() > deadline:
            return None

        if day == len(frames):
            frame = build_frame(prob, day, states, deadline)
            if frame.sig in infeasible_memo:
                frame._gen = iter(())
            frames.append(frame)

        frame = frames[day]
        if frame.applied:
            undo_day(states, frame.snapshots)
            frame.applied = False

        try:
            found = next(frame._gen)
        except StopIteration:
            found = None
        except DeadlineExceeded:
            return None

        if found is not None:
            frame.snapshots = apply_day(prob, day, states, found)
            frame.applied = True
            for i in range(prob.N):
                roster[i][day] = found[i]
            day += 1
        else:
            infeasible_memo.add(frame.sig)
            frames.pop()
            day -= 1
            if day < 0:
                return None

    return roster


###################
# Inner DFS
#
# One day, one fixed x_B: exact {B,M,A,E} demand as a bipartite matching
# (nurses ↔ shift slots). Heuristics:
#   * Rank free nurses by remaining K (high first), then days_to_rest
#     (soon-forced-rest first) — load-balance H8 and fire H5 early.
#   * Non-B slots prefer general nurses so surgical K is kept for B.
#   * Kuhn finds one saturating matching. Witness-splitting then forbids
#     each witness edge in turn (with a growing forced prefix) so sibling
#     regions are disjoint and the generator is complete: every distinct
#     nurse-to-label assignment is produced, not every permutation of
#     identical slots.
###################

def _rank_nurses(nurses, states):
    return sorted(
        nurses,
        key=lambda i: (-states[i].shifts_remaining, states[i].days_to_rest, i),
    )


def _prepare_day(prob, day, states, x_b):
    N = prob.N
    m, a, e = prob.m, prob.a, prob.e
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
        domains.append(set(nurse_domain(
            st.prev_shift, i < prob.N_s, day_type, st.shifts_remaining, forced,
        )))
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
    N, _target, _ranked, candidates = ctx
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
    _N, target, ranked, _candidates = ctx

    def visit(forced, forbidden, remaining, available):
        if time.time() > deadline:
            raise DeadlineExceeded
        witness = _kuhn_match(
            ctx, forced, forbidden, remaining, available, deadline,
        )
        if witness is None:
            return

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
    for x_b in xb_values:
        ctx = _prepare_day(prob, day, states, x_b)
        if ctx is None:
            continue
        yield from _iter_day_matchings(ctx, deadline)


###################
# Logistics
#
# CSV / JSON I/O as specified. Malformed instances write {}.
# Deadline is T − 0.3s (fixed slack, not a fraction of T).
###################

def parse_input(input_csv):
    with open(input_csv, "r") as f:
        row = next(csv.DictReader(f))
        return (
            int(row["N"]), int(row["D"]), int(row["N_s"]), int(row["N_g"]),
            int(row["m"]), int(row["a"]), int(row["e"]), float(row["T"]),
            row["days"], int(row["K"]), row["leaves"],
        )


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


###################
# main()
###################

def main():
    if len(sys.argv) != 3:
        return
    out_path = sys.argv[2]
    start = time.time()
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

    budget = T if T > 0 else 20.0
    deadline = start + max(0.05, budget - 0.3)
    prob = Problem(N, D, Ns, Ng, m, a, e, T, days, K, leaves)
    roster = search(prob, deadline)

    if roster is None:
        write_json(out_path, {})
        return
    write_json(out_path, roster_to_json(prob, roster))


if __name__ == "__main__":
    main()
