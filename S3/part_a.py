import csv
import json
import os
import sys
import time
from bisect import bisect_right
from pathlib import Path

PROFILE = {
    "maxflow_us": 0, "search_us": 0, "maxflow_calls": 0,
    "day_search_us": 0, "day_attempts": 0, "nodes": 0,
    "forward_prunes": 0, "backtracks": 0, "candidates_yielded": 0,
    "kuhn_calls": 0, "kuhn_cache_hits": 0, "region_expansions": 0,
    "dead_region_prunes": 0, "nogood_prunes": 0,
    "learned_singletons": 0, "learned_pairs": 0, "fallback_yields": 0,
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
MAX_DAY_CANDIDATES = 5  # direct in-code knob; benchmarked against 0 and 1
MAX_REGION_CACHE = 4096
MAX_DEAD_REGIONS = 256
MAX_NOGOOD_PROBES = 64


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


def nurse_domain(prev_shift, is_surgical, day_type, shifts_remaining, forced_r):
    """Runtime domain: table + leave/rest/K filters (H5/H8/H9)."""
    if forced_r:
        return ("R",)
    table = LEGAL_WITH_B if (is_surgical and day_type == "S") else LEGAL_NO_B
    acts = table[prev_shift]
    if shifts_remaining < 2:
        acts = tuple(x for x in acts if x != "B")
    if shifts_remaining < 1:
        return ("R",)
    return acts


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
        self.leave_suffix = []  # remaining leave calendar from day d (memo identity)
        for i in range(N):
            block = leaves[i * D:(i + 1) * D]
            self.leave_days.append([d for d, c in enumerate(block) if c == "L"])
            leave_row = [c == "L" for c in block]
            self.is_leave.append(leave_row)
            suf = [0] * D
            h = 0
            for d in range(D - 1, -1, -1):
                h = (h << 1) | int(leave_row[d])
                suf[d] = h
            self.leave_suffix.append(suf)

    def is_surgical(self, nurse_id):
        return nurse_id < self.N_s

    def next_leave_after(self, nurse_id, day):
        days_list = self.leave_days[nurse_id]
        idx = bisect_right(days_list, day)
        return days_list[idx] if idx < len(days_list) else None

    def rest_budget(self, nurse_id, day):
        nl = self.next_leave_after(nurse_id, day)
        if nl is None:
            return 5
        return min(5, nl - day - 1)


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


def init_states(prob):
    return [NurseState("R", prob.rest_budget(i, -1), prob.K) for i in range(prob.N)]


def feasibility_precheck(prob):
    for d, day_type in enumerate(prob.days):
        if day_type != "S":
            continue
        if not any(not prob.is_leave[i][d] for i in range(prob.N_s)):
            return False
    return True


def apply_day(prob, day, states, assignment):
    snapshots = [st.snapshot() for st in states]
    for i in range(prob.N):
        st = states[i]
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
    # leave_suffix: same current automaton state is not interchangeable if future leave differs.
    return tuple(sorted(
        (i < prob.N_s, st.snapshot(), prob.leave_suffix[i][day])
        for i, st in enumerate(states)
    ))


def _rank_nurses(nurses, states):
    """Shared base order: use high-K nurses, then nurses closest to rest."""
    return sorted(
        nurses,
        key=lambda i: (-states[i].shifts_remaining, states[i].days_to_rest, i),
    )


def _ordered_candidates(lab, nurses, prob, states, dom, forbidden):
    """Filter in pool order; for non-B, preserve that order within nurse type."""
    cand = [
        i for i in nurses
        if lab in dom[i] and (i, lab) not in forbidden
    ]
    if lab != "B":
        cand.sort(key=lambda i: 0 if i >= prob.N_s else 1)
    return cand


def _prepare_day(prob, day, states, prev_labels, x_b):
    """Shared setup for Kuhn fast path and swap-CSP fallback."""
    N = prob.N
    m, a, e = prob.m, prob.a, prob.e
    day_type = prob.days[day]
    target = {"B": x_b, "M": m - x_b, "A": a - x_b, "E": e}
    workers = m + a + e - x_b
    if target["M"] < 0 or target["A"] < 0 or workers > N:
        return None
    target["R"] = N - workers

    forced = [False] * N
    dom = [None] * N
    for i in range(N):
        st = states[i]
        fr = prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining == 0
        forced[i] = fr
        dom[i] = set(nurse_domain(
            st.prev_shift, i < prob.N_s, day_type, st.shifts_remaining, fr,
        ))
    if sum(forced) > target["R"]:
        return None
    free = [i for i in range(N) if not forced[i]]
    return N, day_type, target, workers, forced, dom, free


def _kuhn_match(ctx, prob, states, region_forced=(), forbidden=frozenset(),
                pool=None, deadline=None):
    """Return one assignment satisfying a constrained daily matching region."""
    N, day_type, target, workers, forced_rest, dom, free = ctx
    if PROFILING:
        PROFILE["kuhn_calls"] += 1
        PROFILE["nodes"] += 1
    if deadline is not None and time.time() > deadline:
        raise DeadlineExceeded

    forced_map = {}
    remaining = {lab: target[lab] for lab in WORK}
    assignment = ["R"] * N
    free_set = set(free)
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
        remaining[lab] -= 1
        if remaining[lab] < 0:
            return None
        assignment[nurse] = lab

    base_pool = list(pool) if pool is not None else _rank_nurses(free, states)
    available = [i for i in base_pool if i not in forced_map and not forced_rest[i]]
    if sum(remaining.values()) > len(available):
        return None

    candidates = {}
    for lab in WORK:
        candidates[lab] = _ordered_candidates(
            lab, available, prob, states, dom, forbidden,
        )
        if len(candidates[lab]) < remaining[lab]:
            return None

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
    """Fast path: yield up to `cap` distinct assignments via Kuhn variants."""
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
            assignment = _kuhn_match(
                ctx, prob, states, pool=order[:size], deadline=deadline,
            )
            if assignment is not None:
                return assignment
        return None

    seen = set()
    for variant in range(min(cap, max(1, len(ranked)))):
        assignment = match_variant(variant)
        if assignment is None:
            if variant == 0:
                return
            continue
        key = tuple(assignment)
        if key in seen:
            continue
        seen.add(key)
        if PROFILING:
            PROFILE["candidates_yielded"] += 1
        yield assignment


def _split_edge_key(edge, ctx, prob, states, forced, forbidden):
    """Put specialist/scarce/high-impact witness decisions first."""
    nurse, lab = edge
    N, day_type, target, workers, forced_rest, dom, free = ctx
    forced_nurses = {i for i, _ in forced}
    forced_count = sum(1 for _, x in forced if x == lab)
    demand = target[lab] - forced_count
    support = sum(
        1 for i in free
        if i not in forced_nurses and lab in dom[i] and (i, lab) not in forbidden
    )
    flexibility = sum(1 for x in WORK if x in dom[nurse])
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
    """Completion-first, disjoint enumeration of every remaining assignment."""
    region_cache = {}
    dead_regions = []
    nogoods = set()
    root_probe_cache = {}
    probe_count = [0]

    def normalize(forced, forbidden):
        return tuple(sorted(set(forced))), frozenset(forbidden)

    def cache_put(key, value):
        if len(region_cache) >= MAX_REGION_CACHE:
            region_cache.pop(next(iter(region_cache)))
        region_cache[key] = None if value is None else tuple(value)

    def known_dead(forced_set, forbidden):
        for dead_forced, dead_forbidden in dead_regions:
            if dead_forced <= forced_set and dead_forbidden <= forbidden:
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
            cached = region_cache[key]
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
                PROFILE["fallback_yields"] += 1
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
            child_forced = forced + tuple(prefix)
            child_forbidden = forbidden | {edge}
            yield from visit(child_forced, child_forbidden)
            prefix.append(edge)

    yield from visit()


def iter_day_candidates(prob, day, states, prev_labels, xb_values, deadline):
    """Phase 1: bounded Kuhn. Phase 2: complete Kuhn-region enumeration."""
    seen = set()
    for x_b in xb_values:
        if PROFILING:
            PROFILE["day_attempts"] += 1
        ctx = _prepare_day(prob, day, states, prev_labels, x_b)
        if ctx is None:
            continue
        for asg in _iter_kuhn(ctx, prob, states, MAX_DAY_CANDIDATES, deadline):
            key = tuple(asg)
            if key in seen:
                continue
            seen.add(key)
            yield asg
    for x_b in xb_values:
        ctx = _prepare_day(prob, day, states, prev_labels, x_b)
        if ctx is None:
            continue
        for asg in _kuhn_complete_fallback(ctx, prob, states, seen, deadline):
            seen.add(tuple(asg))
            yield asg


class Frame:
    __slots__ = ("day", "day_type", "applied", "snapshots", "sig", "_gen")

    def __init__(self, day, day_type, sig):
        self.day = day
        self.day_type = day_type
        self.applied = False
        self.snapshots = None
        self.sig = sig
        self._gen = None


def build_frame(prob, day, states, roster, deadline):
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
    prev_labels = ["R"] * prob.N if day == 0 else [roster[i][day - 1] for i in range(prob.N)]
    sig = (day, state_signature(prob, day, states))
    frame = Frame(day, day_type, sig)
    frame._gen = iter_day_candidates(
        prob, day, states, prev_labels, xb_values, deadline,
    )
    return frame


def search(prob, deadline):
    t_search = time.perf_counter() if PROFILING else None
    if not feasibility_precheck(prob):
        if PROFILING:
            PROFILE["search_us"] = int((time.perf_counter() - t_search) * 1_000_000)
        return None

    states = init_states(prob)
    roster = [[None] * prob.D for _ in range(prob.N)]
    frames = []
    infeasible_memo = set()
    day = 0

    while 0 <= day < prob.D:
        if time.time() > deadline:
            if PROFILING:
                PROFILE["search_us"] = int(
                    (time.perf_counter() - t_search) * 1_000_000
                )
            return None

        if day == len(frames):
            frame = build_frame(prob, day, states, roster, deadline)
            if frame.sig in infeasible_memo:
                frame._gen = iter(())
            frames.append(frame)

        frame = frames[day]
        if frame.applied:
            undo_day(states, frame.snapshots)
            frame.applied = False

        found = None
        t0 = time.perf_counter() if PROFILING else None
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
        if PROFILING:
            PROFILE["day_search_us"] += int((time.perf_counter() - t0) * 1_000_000)

        if found is not None:
            snapshots = apply_day(prob, day, states, found)
            frame.applied = True
            frame.snapshots = snapshots
            for i in range(prob.N):
                roster[i][day] = found[i]
            day += 1
        else:
            infeasible_memo.add(frame.sig)
            frames.pop()
            day -= 1
            if day < 0:
                if PROFILING:
                    PROFILE["search_us"] = int((time.perf_counter() - t_search) * 1_000_000)
                return None

    if PROFILING:
        PROFILE["search_us"] = int((time.perf_counter() - t_search) * 1_000_000)
    return roster


def roster_to_json(prob, roster):
    result = {}
    for i in range(prob.N):
        for d in range(prob.D):
            result[f"N{i}_{d}"] = roster[i][d]
    return result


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


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        json.dump(obj, f, separators=(",", ":"))


def _append_csp_stats(input_path):
    p = Path(input_path)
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
        PROFILE.update({
            "maxflow_us": 0, "search_us": 0, "maxflow_calls": 0,
            "day_search_us": 0, "day_attempts": 0, "nodes": 0,
            "forward_prunes": 0, "backtracks": 0, "candidates_yielded": 0,
            "kuhn_calls": 0, "kuhn_cache_hits": 0, "region_expansions": 0,
            "dead_region_prunes": 0, "nogood_prunes": 0,
            "learned_singletons": 0, "learned_pairs": 0,
            "fallback_yields": 0,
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

    budget = T if T > 0 else 20.0
    deadline = start + max(0.05, budget - 0.3)

    prob = Problem(N, D, Ns, Ng, m, a, e, T, days, K, leaves)
    roster = search(prob, deadline)
    timing_path = os.environ.get("TIMING_PATH")
    if timing_path:
        write_json(timing_path, {
            "total_us": int((time.perf_counter() - t_start) * 1_000_000),
            "maxflow_us": 0,
            "search_us": PROFILE["search_us"],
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
