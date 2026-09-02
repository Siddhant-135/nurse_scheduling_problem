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
SHIFT_COST = {"M": 1, "A": 1, "E": 1, "B": 2}
MAX_DAY_CANDIDATES = 5  # systematic stand-in for P1's 5 matching variants
KUHN_LABEL_BIAS = "none"  # "incumbency" or "anti-incumbency" for experiments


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


def _lcv_key(lab, i, prev_labels, dom, states, n_s, target):
    # incumbency: carry-forward without a swap when yesterday's label is still legal.
    incumb = 0 if prev_labels[i] == lab else 1
    # fewer other demanded work labels: consume the least-flexible nurse first.
    flex = sum(1 for x in WORK if x != lab and x in dom[i] and target[x] > 0)
    # general before surgical on non-B: preserve B-capable nurses.
    gen = 0 if (lab != "B" and i >= n_s) else 1
    # larger remaining K: avoid exhausting scarce budgets.
    return (incumb, flex, gen, -states[i].shifts_remaining, i)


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


def _iter_kuhn(ctx, prob, day, states, prev_labels, cap):
    """Fast path: yield up to `cap` distinct assignments via augmenting-path matching."""
    N, day_type, target, workers, forced, dom, free = ctx
    if workers == 0:
        if PROFILING:
            PROFILE["candidates_yielded"] += 1
        yield ["R"] * N
        return

    slots = []
    for lab in WORK:
        slots.extend([lab] * target[lab])
    nslots = len(slots)
    ranked = sorted(free, key=lambda i: (-states[i].shifts_remaining, states[i].days_to_rest, i))

    def kuhn(pool):
        pool_set = set(pool)
        nurses_of = [[] for _ in range(nslots)]
        for s, lab in enumerate(slots):
            cand = [n for n in pool if lab in dom[n]]
            if lab != "B":
                if KUHN_LABEL_BIAS == "incumbency":
                    label_bias = lambda n: 0 if prev_labels[n] == lab else 1
                elif KUHN_LABEL_BIAS == "anti-incumbency":
                    label_bias = lambda n: 0 if prev_labels[n] != lab else 1
                else:
                    label_bias = lambda n: 0
                cand.sort(key=lambda n: (
                    0 if n >= prob.N_s else 1,
                    label_bias(n),
                ))
            nurses_of[s] = cand
        own = [-1] * N
        if PROFILING:
            PROFILE["nodes"] += 1

        def dfs_slot(s, seen_n):
            for n in nurses_of[s]:
                if n not in pool_set or seen_n[n]:
                    continue
                seen_n[n] = True
                if own[n] < 0 or dfs_slot(own[n], seen_n):
                    own[n] = s
                    return True
            return False

        for s in range(nslots):
            if not dfs_slot(s, [False] * N):
                if PROFILING:
                    PROFILE["backtracks"] += 1
                return None
        asg = ["R"] * N
        for n, sl in enumerate(own):
            if sl >= 0:
                asg[n] = slots[sl]
        return asg

    def match_variant(rot):
        order = ranked[rot:] + ranked[:rot]
        for k in (workers, len(order)):
            asg = kuhn(order[:k])
            if asg is not None:
                return asg
        return None

    seen = set()
    nfree = len(ranked)
    yielded = 0
    for v in range(min(cap, max(1, nfree))):
        asg = match_variant(v)
        if asg is None:
            if v == 0:
                return
            continue
        key = tuple(asg)
        if key in seen:
            continue
        seen.add(key)
        if PROFILING:
            PROFILE["candidates_yielded"] += 1
        yielded += 1
        yield asg


def _swap_csp_fallback(ctx, prob, day, states, prev_labels, skip):
    """Complete swap-CSP: exact tokens, B-first/MRV, forward check, no branch cap."""
    N, day_type, target, workers, forced, dom, free = ctx
    if workers == 0:
        key = tuple(["R"] * N)
        if key not in skip:
            if PROFILING:
                PROFILE["candidates_yielded"] += 1
            yield ["R"] * N
        return

    assign = ["R"] * N
    need = dict(target)
    kept = {}
    for i in range(N):
        if forced[i]:
            assign[i] = "R"
            need["R"] -= 1
            continue
        y = prev_labels[i]
        if y != "R" and need.get(y, 0) > 0 and y in dom[i]:
            kept[i] = y
            need[y] -= 1
    rest_tokens = []
    for lab in ("B", "M", "A", "E", "R"):
        rest_tokens.extend([lab] * need[lab])
    p = 0
    for i in range(N):
        if forced[i]:
            continue
        assign[i] = kept[i] if i in kept else rest_tokens[p]
        if i not in kept:
            p += 1

    demand = {lab: target[lab] for lab in WORK}
    fixed = forced[:]
    next_rank = {lab: 0 for lab in WORK}
    order = {}
    rank = {lab: [10 ** 9] * N for lab in WORK}
    for lab in WORK:
        if target[lab] <= 0:
            order[lab] = []
            continue
        cands = [i for i in free if lab in dom[i]]
        cands.sort(key=lambda i, lab=lab: _lcv_key(
            lab, i, prev_labels, dom, states, prob.N_s, target,
        ))
        order[lab] = cands
        for r, i in enumerate(cands):
            rank[lab][i] = r

    def feasible():
        tot = 0
        for lab in WORK:
            d = demand[lab]
            if d <= 0:
                continue
            tot += d
            sup = sum(1 for i in range(N) if not fixed[i] and lab in dom[i])
            if sup < d:
                return False
        if tot:
            we = sum(
                1 for i in range(N)
                if not fixed[i] and any(demand[lab] > 0 and lab in dom[i] for lab in WORK)
            )
            if we < tot:
                return False
        return True

    def choose_label():
        zslack = []
        for lab in WORK:
            d = demand[lab]
            if d <= 0:
                continue
            sup = sum(1 for i in range(N) if not fixed[i] and lab in dom[i])
            if sup == d:
                zslack.append(lab)
        if zslack:
            if "B" in zslack:
                return "B"
            return min(zslack, key=lambda lab: (
                sum(1 for i in range(N) if not fixed[i] and lab in dom[i]) - demand[lab],
                lab,
            ))
        if demand["B"] > 0:
            return "B"
        live = [lab for lab in ("M", "A", "E") if demand[lab] > 0]
        return min(live, key=lambda lab: (
            sum(1 for i in range(N) if not fixed[i] and lab in dom[i]) - demand[lab],
            lab,
        ))

    def commit(i, lab):
        old_i = assign[i]
        j = i
        if old_i != lab:
            for t in range(N):
                if not fixed[t] and assign[t] == lab:
                    j = t
                    break
            assign[i], assign[j] = assign[j], assign[i]
        fixed[i] = True
        return i, j, old_i

    def uncommit(rec):
        i, j, old_i = rec
        fixed[i] = False
        if j != i:
            assign[i], assign[j] = assign[j], assign[i]
        else:
            assign[i] = old_i

    def dfs():
        if PROFILING:
            PROFILE["nodes"] += 1
        if not any(demand[lab] > 0 for lab in WORK):
            key = tuple(assign)
            if key not in skip:
                if PROFILING:
                    PROFILE["candidates_yielded"] += 1
                yield assign[:]
            return
        if not feasible():
            if PROFILING:
                PROFILE["forward_prunes"] += 1
            return
        lab = choose_label()
        old_nr = next_rank[lab]
        for i in order[lab]:
            if fixed[i] or rank[lab][i] < next_rank[lab]:
                continue
            next_rank[lab] = rank[lab][i] + 1
            rec = commit(i, lab)
            demand[lab] -= 1
            yield from dfs()
            demand[lab] += 1
            uncommit(rec)
            next_rank[lab] = old_nr
        if PROFILING:
            PROFILE["backtracks"] += 1

    yield from dfs()


def iter_day_candidates(prob, day, states, prev_labels, xb_values):
    """Phase 1: Kuhn across all x_B. Phase 2: swap-CSP only if phase 1 exhausted."""
    seen = set()
    for x_b in xb_values:
        if PROFILING:
            PROFILE["day_attempts"] += 1
        ctx = _prepare_day(prob, day, states, prev_labels, x_b)
        if ctx is None:
            continue
        for asg in _iter_kuhn(ctx, prob, day, states, prev_labels, MAX_DAY_CANDIDATES):
            key = tuple(asg)
            if key in seen:
                continue
            seen.add(key)
            yield asg
    for x_b in xb_values:
        ctx = _prepare_day(prob, day, states, prev_labels, x_b)
        if ctx is None:
            continue
        for asg in _swap_csp_fallback(ctx, prob, day, states, prev_labels, seen):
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


def build_frame(prob, day, states, roster):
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
    frame._gen = iter_day_candidates(prob, day, states, prev_labels, xb_values)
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
            return None

        if day == len(frames):
            frame = build_frame(prob, day, states, roster)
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
    out = Path(__file__).resolve().parent / "evaluation" / "csp_stats.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    write_header = not out.is_file()
    with out.open("a", newline="", encoding="utf-8") as f:
        if write_header:
            f.write("suite,test,day_search_us,day_attempts,nodes,forward_prunes,backtracks,candidates_yielded\n")
        f.write(
            f"{p.parent.name},{p.name},{PROFILE['day_search_us']},{PROFILE['day_attempts']},"
            f"{PROFILE['nodes']},{PROFILE['forward_prunes']},{PROFILE['backtracks']},"
            f"{PROFILE['candidates_yielded']}\n"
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
