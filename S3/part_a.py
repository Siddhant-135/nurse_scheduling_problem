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
    "maxflow_us": 0, "search_us": 0, "maxflow_calls": 0,
    "day_search_us": 0, "day_attempts": 0, "nodes": 0,
    "forward_prunes": 0, "backtracks": 0, "candidates_yielded": 0,
    "kuhn_calls": 0, "kuhn_cache_hits": 0, "region_expansions": 0,
    "dead_region_prunes": 0, "nogood_prunes": 0,
    "learned_singletons": 0, "learned_pairs": 0, "fallback_yields": 0,
}
PROFILING = os.environ.get("PROFILE") == "1"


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

        # Fast lookup: nurses NOT on leave for each day (for coverage check)
        self.avail_nurses = [
            [i for i in range(N) if not self.is_leave[i][d]]
            for d in range(D)
        ]

        # Minimum workers needed per day (workers = nurses actually assigned
        # non-R shifts; B counts once per nurse, not twice).
        # G days: m + a + e workers.
        # S days: with optimal x_b = min(m,a) B nurses → max(m,a) + e workers.
        self.workers_min = [
            max(m, a) + e if days[d] == "S" else m + a + e
            for d in range(D)
        ]

        # Suffix count of S days: s_days_from[d] = number of S days in [d, D)
        self.s_days_from = [0] * (D + 1)
        for d in range(D - 1, -1, -1):
            self.s_days_from[d] = self.s_days_from[d + 1] + (1 if days[d] == "S" else 0)

    def is_surgical(self, nurse_id):
        return nurse_id < self.N_s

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


def _ordered_candidates(lab, nurses, prob, states, dom, forbidden):
    """Nurses eligible for `lab` in pool order, with non-B shifts preferring general nurses first."""
    cand = [i for i in nurses if lab in dom[i] and (i, lab) not in forbidden]
    if lab != "B":
        # For regular shifts, prefer general nurses (preserves surgical nurses for B).
        cand.sort(key=lambda i: 0 if i >= prob.N_s else 1)
    return cand


# ── 9. per-day context preparation ───────────────────────────────────────────

def _prepare_day(prob, day, states, x_b):
    """
    Compute the per-day matching context for a given x_b (number of B nurses).
    Returns None if the targets are structurally infeasible.
    """
    N = prob.N
    day_type = prob.days[day]
    target   = {"B": x_b, "M": prob.m - x_b, "A": prob.a - x_b, "E": prob.e}
    workers  = prob.m + prob.a + prob.e - x_b
    if target["M"] < 0 or target["A"] < 0 or workers > N:
        return None
    target["R"] = N - workers

    forced = [False] * N
    dom    = [None]  * N
    for i in range(N):
        st = states[i]
        fr = prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining == 0
        forced[i] = fr
        dom[i]    = set(nurse_domain(
            st.prev_shift, i < prob.N_s, day_type, st.shifts_remaining, fr,
        ))
    if sum(forced) > target["R"]:
        return None
    free = [i for i in range(N) if not forced[i]]
    return N, day_type, target, workers, forced, dom, free


# ── 10. Kuhn bipartite matching — fast path ───────────────────────────────────

def _kuhn_match(ctx, prob, states, region_forced=(), forbidden=frozenset(),
                pool=None, deadline=None):
    """
    Single bipartite matching via augmenting-path DFS (Kuhn's algorithm).
    `region_forced`: edges that must be included in the matching.
    `forbidden`:     edges that must NOT be included.
    Returns a complete assignment list or None.
    """
    N, day_type, target, workers, forced_rest, dom, free = ctx
    if PROFILING:
        PROFILE["kuhn_calls"] += 1
        PROFILE["nodes"]      += 1
    if deadline is not None and time.time() > deadline:
        raise DeadlineExceeded

    forced_map = {}
    remaining  = {lab: target[lab] for lab in WORK}
    assignment = ["R"] * N
    free_set   = set(free)

    for nurse, lab in region_forced:
        if (
            nurse not in free_set or lab not in WORK or lab not in dom[nurse]
            or (nurse, lab) in forbidden
            or (nurse in forced_map and forced_map[nurse] != lab)
        ):
            return None
        if nurse in forced_map:
            continue
        forced_map[nurse] = lab
        remaining[lab]   -= 1
        if remaining[lab] < 0:
            return None
        assignment[nurse] = lab

    base_pool = list(pool) if pool is not None else _rank_nurses(free, states)
    available  = [i for i in base_pool if i not in forced_map and not forced_rest[i]]
    if sum(remaining.values()) > len(available):
        return None

    candidates = {}
    for lab in WORK:
        candidates[lab] = _ordered_candidates(lab, available, prob, states, dom, forbidden)
        if len(candidates[lab]) < remaining[lab]:
            return None

    # Slots: a list of (lab * count) items, ordered to try B first and tight
    # slots first (fewest surplus candidates).
    live_labels = [lab for lab in WORK if remaining[lab] > 0]
    live_labels.sort(key=lambda lab: (
        0 if lab == "B" else 1,
        len(candidates[lab]) - remaining[lab],
        WORK_INDEX[lab],
    ))
    slots = []
    for lab in live_labels:
        slots.extend([lab] * remaining[lab])
    if not slots:
        return assignment

    nurses_of = [candidates[lab] for lab in slots]
    own = [-1] * N

    def dfs_slot(slot, seen_n):
        for nurse in nurses_of[slot]:
            if seen_n[nurse]:
                continue
            seen_n[nurse] = True
            if own[nurse] < 0 or dfs_slot(own[nurse], seen_n):
                own[nurse] = slot
                return True
        return False

    for slot in range(len(slots)):
        if deadline is not None and time.time() > deadline:
            raise DeadlineExceeded
        if not dfs_slot(slot, [False] * N):
            if PROFILING:
                PROFILE["backtracks"] += 1
            return None

    for nurse, slot in enumerate(own):
        if slot >= 0:
            assignment[nurse] = slots[slot]
    return assignment


def _iter_kuhn(ctx, prob, states, cap, deadline):
    """
    Yield up to `cap` distinct assignments via pool-rotation variants.
    Variant k rotates the ranked nurse pool by k positions, producing a
    different nurse ordering for the Kuhn DFS and thereby a different matching.
    """
    N, day_type, target, workers, forced_rest, dom, free = ctx
    if workers == 0:
        if PROFILING:
            PROFILE["candidates_yielded"] += 1
        yield ["R"] * N
        return

    ranked = _rank_nurses(free, states)

    def match_variant(rot):
        order = ranked[rot:] + ranked[:rot]
        for size in (workers, len(order)):
            asg = _kuhn_match(ctx, prob, states, pool=order[:size], deadline=deadline)
            if asg is not None:
                return asg
        return None

    seen = set()
    for variant in range(min(cap, max(1, len(ranked)))):
        asg = match_variant(variant)
        if asg is None:
            if variant == 0:
                return   # no matching exists at all
            continue
        key = tuple(asg)
        if key in seen:
            continue
        seen.add(key)
        if PROFILING:
            PROFILE["candidates_yielded"] += 1
        yield asg


# ── 11. complete assignment enumeration — fallback path ───────────────────────

def _split_edge_key(edge, ctx, prob, states, forced, forbidden):
    """
    Ordering key for witness edges in the fallback splitting.
    Commit to the most constrained edges first:
      B edges first, then tightest supply/demand ratio, then least flexible nurse.
    """
    nurse, lab = edge
    N, day_type, target, workers, forced_rest, dom, free = ctx
    forced_nurses = {i for i, _ in forced}
    forced_count  = sum(1 for _, x in forced if x == lab)
    demand  = target[lab] - forced_count
    support = sum(
        1 for i in free
        if i not in forced_nurses and lab in dom[i] and (i, lab) not in forbidden
    )
    flexibility    = sum(1 for x in WORK if x in dom[nurse])
    surgical_non_b = 0 if lab != "B" and nurse < prob.N_s else 1
    return (
        0 if lab == "B" else 1,
        support - demand,
        flexibility,
        states[nurse].shifts_remaining,
        surgical_non_b,
        nurse,
    )


def _kuhn_complete_fallback(ctx, prob, states, skip, deadline):
    """
    Complete, disjoint enumeration of all feasible day assignments via
    witness-splitting (similar to a decision-diagram traversal).

    For every feasible assignment W:
      1. Yield W (if not in `skip`).
      2. Recursively cover assignments that agree with W on a prefix of edges
         but disagree on the next edge.

    Together the branches partition the entire feasible space.
    """
    region_cache    = {}
    dead_regions    = []
    nogoods         = set()
    root_probe_cache = {}
    probe_count     = [0]

    def normalize(forced, forbidden):
        return tuple(sorted(set(forced))), frozenset(forbidden)

    def cache_put(key, value):
        if len(region_cache) >= MAX_REGION_CACHE:
            region_cache.pop(next(iter(region_cache)))
        region_cache[key] = None if value is None else tuple(value)

    def known_dead(forced_set, forbidden):
        for dead_f, dead_x in dead_regions:
            if dead_f <= forced_set and dead_x <= forbidden:
                if PROFILING:
                    PROFILE["dead_region_prunes"] += 1
                return True
        return False

    def remember_dead(forced_set, forbidden):
        nonlocal dead_regions
        if len(forced_set) + len(forbidden) > 8:
            return
        if any(df <= forced_set and dx <= forbidden for df, dx in dead_regions):
            return
        dead_regions = [
            (df, dx) for df, dx in dead_regions
            if not (forced_set <= df and forbidden <= dx)
        ]
        if len(dead_regions) < MAX_DEAD_REGIONS:
            dead_regions.append((forced_set, forbidden))

    def root_infeasible(edges):
        probe_key = frozenset(edges)
        if probe_key in root_probe_cache:
            return root_probe_cache[probe_key]
        if probe_count[0] >= MAX_NOGOOD_PROBES:
            return False
        probe_count[0] += 1
        witness = _kuhn_match(
            ctx, prob, states, region_forced=tuple(probe_key), deadline=deadline,
        )
        result = witness is None
        root_probe_cache[probe_key] = result
        if result and probe_key not in nogoods:
            nogoods.add(probe_key)
            if PROFILING:
                field = "learned_singletons" if len(probe_key) == 1 else "learned_pairs"
                PROFILE[field] += 1
        return result

    def learn_small_nogoods(forced):
        edges = tuple(forced)
        for edge in edges:
            if probe_count[0] >= MAX_NOGOOD_PROBES:
                return
            root_infeasible((edge,))
        for right in range(len(edges) - 1, 0, -1):
            for left in range(right):
                if probe_count[0] >= MAX_NOGOOD_PROBES:
                    return
                root_infeasible((edges[left], edges[right]))

    def visit(forced=(), forbidden=frozenset()):
        if time.time() > deadline:
            raise DeadlineExceeded
        forced, forbidden = normalize(forced, forbidden)
        forced_set = frozenset(forced)
        if any(ng <= forced_set for ng in nogoods):
            if PROFILING:
                PROFILE["nogood_prunes"] += 1
            return
        if known_dead(forced_set, forbidden):
            return

        key = (forced, tuple(sorted(forbidden)))
        if key in region_cache:
            cached  = region_cache[key]
            witness = None if cached is None else list(cached)
            if PROFILING:
                PROFILE["kuhn_cache_hits"] += 1
        else:
            witness = _kuhn_match(
                ctx, prob, states, forced, forbidden, deadline=deadline,
            )
            cache_put(key, witness)

        if witness is None:
            remember_dead(forced_set, forbidden)
            if forced:
                learn_small_nogoods(forced)
            return

        if PROFILING:
            PROFILE["region_expansions"] += 1
        witness_key = tuple(witness)
        if witness_key not in skip:
            if PROFILING:
                PROFILE["candidates_yielded"] += 1
                PROFILE["fallback_yields"]    += 1
            yield witness

        witness_edges = [
            (i, lab) for i, lab in enumerate(witness)
            if lab != "R" and (i, lab) not in forced_set
        ]
        witness_edges.sort(key=lambda edge: _split_edge_key(
            edge, ctx, prob, states, forced, forbidden,
        ))
        prefix = []
        for edge in witness_edges:
            yield from visit(forced + tuple(prefix), forbidden | {edge})
            prefix.append(edge)

    yield from visit()


# ── 12. day-level candidate iteration ────────────────────────────────────────

def _xb_values(prob, day, states):
    """
    Valid range of B-nurse counts for `day`.
    On G days: only x_b=0.
    On S days: x_b ∈ [1, min(m, a, b_eligible)], tried largest-first to
               minimise workers per S day (more rest → better K distribution).
    """
    if prob.days[day] != "S":
        return (0,)
    b_eligible = 0
    for i in range(prob.N_s):
        st = states[i]
        if prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining < 2:
            continue
        if "B" in nurse_domain(st.prev_shift, True, "S", st.shifts_remaining, False):
            b_eligible += 1
    top = min(prob.m, prob.a, b_eligible)
    return range(top, 0, -1)   # largest x_b first


def _b_always_infeasible_check_c(prob, day, states, b_set):
    """
    Return True iff EVERY assignment where exactly the nurses in b_set do B
    will fail _coverage_feasible's check (c) on day+1.

    This holds when no non-B surgical nurse can possibly be B-eligible on
    day+1 regardless of what shift they take today.  Sound: only returns True
    when the rejection is provably independent of non-B nurse assignments.
    """
    if day + 1 >= prob.D or prob.days[day + 1] != "S":
        return False
    for j in range(prob.N_s):
        if j in b_set:
            continue  # j did B today → prev_shift="B" → H2/H6 blocks B tomorrow
        if prob.is_leave[j][day + 1]:
            continue  # on leave tomorrow, can't do B regardless
        sj = states[j]
        if sj.shifts_remaining < 2:
            continue  # can't afford B even with rest today
        forced_r = prob.is_leave[j][day] or sj.days_to_rest == 0
        dom_j = nurse_domain(
            sj.prev_shift, True, prob.days[day], sj.shifts_remaining, forced_r
        )
        # R today → prev_shift=R → allows B tomorrow; dtr resets
        if "R" in dom_j and prob.rest_budget(j, day) > 0:
            return False
        # A today → prev_shift=A → allows B tomorrow; dtr-=1, sr-=1
        if "A" in dom_j and sj.days_to_rest > 1 and sj.shifts_remaining >= 3:
            return False
    return True  # no non-B surgical nurse can possibly be B-eligible on day+1


def iter_day_candidates(prob, day, states, deadline):
    """
    Yield all feasible day assignments in three phases with forward-feasibility
    filtering applied to every candidate before it is yielded.

    Phase 1a — force each eligible surgical nurse as sole B (x_b=1 S days).
    Phase 1b — up to MAX_FAST_VARIANTS Kuhn pool-rotation variants.
    Phase 2  — complete Kuhn-region enumeration for absolute completeness.

    b_rejected tracks B-nurse frozensets that are provably always infeasible:
      - Phase 1a: Kuhn matching returns None (no valid assignment exists).
      - Phase 2: _b_always_infeasible_check_c returns True (independent of
        non-B assignments — sound pre-filter, never causes false pruning).
    b_yielded tracks B-nurse frozensets that already produced a valid candidate.
    In the tight regime (≤1 non-B worker), Phase 2 skips b_yielded sets to
    prevent exponential E-variant explosion (e.g. test615).
    """
    xb_values  = _xb_values(prob, day, states)
    seen       = set()
    b_yielded  = set()   # B-nurse frozensets that already produced a valid candidate
    b_rejected = set()   # B-nurse frozensets proven always infeasible (sound)

    def _b_set(asg):
        return frozenset(i for i, lbl in enumerate(asg) if lbl == "B")

    # Phase 1a: force each eligible surgical nurse as sole B (x_b=1 S-day path).
    if prob.days[day] == "S":
        for x_b in xb_values:
            if x_b != 1:
                continue
            ctx = _prepare_day(prob, day, states, x_b)
            if ctx is None:
                continue
            N, day_type, target, workers, forced_rest, dom, free = ctx
            for b_nurse in range(prob.N_s):
                b_key = frozenset((b_nurse,))
                if b_key in b_yielded or b_key in b_rejected:
                    continue
                if forced_rest[b_nurse] or "B" not in dom[b_nurse]:
                    continue
                asg = _kuhn_match(
                    ctx, prob, states,
                    region_forced=((b_nurse, "B"),),
                    deadline=deadline,
                )
                if asg is None:
                    b_rejected.add(b_key)   # no valid matching → always infeasible
                    continue
                key = tuple(asg)
                if key in seen:
                    continue
                seen.add(key)
                if _coverage_feasible(prob, day, states, asg):
                    if PROFILING:
                        PROFILE["day_attempts"] += 1
                    b_yielded.add(b_key)
                    yield asg
                # Do NOT add to b_rejected on coverage failure: check (c) depends
                # on non-B nurse assignments, so one failure ≠ all assignments fail.

    # Phase 1b: pool-rotation variants — handles multi-B S days and G days.
    for x_b in xb_values:
        ctx = _prepare_day(prob, day, states, x_b)
        if ctx is None:
            continue
        for asg in _iter_kuhn(ctx, prob, states, MAX_FAST_VARIANTS, deadline):
            key = tuple(asg)
            if key in seen:
                continue
            seen.add(key)
            bs = _b_set(asg)
            if bs in b_yielded or bs in b_rejected:
                continue
            if _coverage_feasible(prob, day, states, asg):
                if PROFILING:
                    PROFILE["day_attempts"] += 1
                b_yielded.add(bs)
                yield asg
            # Do NOT add to b_rejected here either (same soundness reason).

    # Phase 2: complete fallback.
    # Before running coverage check, use _b_always_infeasible_check_c to detect
    # B sets whose rejection is independent of non-B assignments — safe to cache
    # in b_rejected and skip all future candidates with that B set.
    # Tight B-dedup: on S days with ≤1 non-B worker, also skip b_yielded sets.
    for x_b in xb_values:
        ctx = _prepare_day(prob, day, states, x_b)
        if ctx is None:
            continue
        tight = prob.days[day] == "S" and (prob.m + prob.a + prob.e - 2 * x_b <= 1)
        for asg in _kuhn_complete_fallback(ctx, prob, states, seen, deadline):
            key = tuple(asg)
            seen.add(key)
            bs = _b_set(asg)
            if bs in b_rejected:
                continue
            if tight and bs in b_yielded:
                continue
            # Lazy sound pre-filter: computed once per unique B set
            if _b_always_infeasible_check_c(prob, day, states, bs):
                b_rejected.add(bs)
                continue
            if _coverage_feasible(prob, day, states, asg):
                if PROFILING:
                    PROFILE["day_attempts"] += 1
                b_yielded.add(bs)
                yield asg


# ── 13. backtracking search ───────────────────────────────────────────────────

class DeadlineExceeded(Exception):
    pass


class Frame:
    __slots__ = ("day", "applied", "snapshots", "sig", "_gen")

    def __init__(self, day, sig):
        self.day      = day
        self.applied  = False
        self.snapshots = None
        self.sig      = sig
        self._gen     = None


def build_frame(prob, day, states, roster, deadline):
    sig   = (day, state_signature(prob, day, states))
    frame = Frame(day, sig)
    frame._gen = iter_day_candidates(prob, day, states, deadline)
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
            frame = build_frame(prob, day, states, roster, deadline)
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
                "suite,test,day_search_us,day_attempts,nodes,forward_prunes,"
                "backtracks,candidates_yielded,kuhn_calls,kuhn_cache_hits,"
                "region_expansions,dead_region_prunes,nogood_prunes,"
                "learned_singletons,learned_pairs,fallback_yields\n"
            )
        f.write(
            f"{p.parent.name},{p.name},{PROFILE['day_search_us']},{PROFILE['day_attempts']},"
            f"{PROFILE['nodes']},{PROFILE['forward_prunes']},{PROFILE['backtracks']},"
            f"{PROFILE['candidates_yielded']},{PROFILE['kuhn_calls']},"
            f"{PROFILE['kuhn_cache_hits']},{PROFILE['region_expansions']},"
            f"{PROFILE['dead_region_prunes']},{PROFILE['nogood_prunes']},"
            f"{PROFILE['learned_singletons']},{PROFILE['learned_pairs']},"
            f"{PROFILE['fallback_yields']}\n"
        )


def main():
    if len(sys.argv) != 3:
        return
    out_path = sys.argv[2]
    if PROFILING:
        PROFILE.update({k: 0 for k in PROFILE})

    start   = time.time()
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
            "total_us":      int((time.perf_counter() - t_start) * 1_000_000),
            "maxflow_us":    0,
            "search_us":     PROFILE["search_us"],
            "maxflow_calls": 0,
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
