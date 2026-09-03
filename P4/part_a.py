import csv
import json
import random
import sys
import time
from bisect import bisect_right
from collections import deque
import os
from pathlib import Path

PROFILE = {"maxflow_us": 0, "search_us": 0, "maxflow_calls": 0}
PROFILING = os.environ.get("PROFILE") == "1"

MORNING_LIKE = {"M", "B"}

def parse_input(input_csv):
    """Reads the CSV and initializes problem variables."""
    with open(input_csv, "r") as f:
        reader = csv.DictReader(f)
        row = next(reader)

        N = int(row["N"])
        D = int(row["D"])
        N_s = int(row["N_s"])
        N_g = int(row["N_g"])
        m = int(row["m"])
        a = int(row["a"])
        e = int(row["e"])
        T = float(row["T"])
        days = row["days"]
        max_shifts = int(row["K"])
        leaves = row["leaves"]
    return N, D, N_s, N_g, m, a, e, T, days, max_shifts, leaves


def legal_action(prev_shift, action, is_surgical, day_type):
    """H2/H3/H6 adjacency filter, plus B's own eligibility (H1, and H7's S-day-only rule)."""
    if action == "B" and (not is_surgical or day_type != "S"):
        return False
    if action in MORNING_LIKE and prev_shift in MORNING_LIKE:
        return False  # H2: no two consecutive morning-like shifts (M/B)
    if action in MORNING_LIKE and prev_shift == "E":
        return False  # H3: no morning-like shift right after an evening shift
    if action == "A" and prev_shift == "B":
        return False  # H6: the day after B, only R or E are allowed
    return True


class MinCostFlow:
    """SPFA-based successive-shortest-augmenting-path min-cost flow.

    Sized for one day's tiny nurse<->shift bipartite graph. Costs are used to steer
    which nurse fills a slot when several would satisfy the day's hard constraints
    equally well (an LCV-style heuristic: prefer nurses with more remaining shift
    budget, which load-balances duty and avoids exhausting one nurse's K early).
    """

    def __init__(self, n):
        self.graph = [[] for _ in range(n)]

    def add_edge(self, u, v, cap, cost=0):
        edge = [v, cap, cost, len(self.graph[v])]
        self.graph[u].append(edge)
        self.graph[v].append([u, 0, -cost, len(self.graph[u]) - 1])
        return edge

    def run(self, s, t, needed):
        """Push up to `needed` units of flow s->t, minimizing cost. Returns flow achieved."""
        n = len(self.graph)
        flow = 0
        while flow < needed:
            dist = [float("inf")] * n
            dist[s] = 0
            in_queue = [False] * n
            prevv = [-1] * n
            preve = [-1] * n
            q = deque([s])
            in_queue[s] = True
            while q:
                u = q.popleft()
                in_queue[u] = False
                for i, (v, cap, cost, _rev) in enumerate(self.graph[u]):
                    if cap > 0 and dist[u] + cost < dist[v]:
                        dist[v] = dist[u] + cost
                        prevv[v] = u
                        preve[v] = i
                        if not in_queue[v]:
                            q.append(v)
                            in_queue[v] = True
            if dist[t] == float("inf"):
                break
            d = needed - flow
            v = t
            while v != s:
                d = min(d, self.graph[prevv[v]][preve[v]][1])
                v = prevv[v]
            v = t
            while v != s:
                edge = self.graph[prevv[v]][preve[v]]
                edge[1] -= d
                rev = edge[3]
                self.graph[v][rev][1] += d
                v = prevv[v]
            flow += d
        return flow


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
        self.leave_days = []  # leave_days[i]: sorted list of days nurse i is on leave
        self.is_leave = []    # is_leave[i][d] -> bool; ground-truth H9 check
        for i in range(N):
            block = leaves[i * D:(i + 1) * D]
            self.leave_days.append([d for d, c in enumerate(block) if c == "L"])
            self.is_leave.append([c == "L" for c in block])

    def is_surgical(self, nurse_id):
        return nurse_id < self.N_s

    def next_leave_after(self, nurse_id, day):
        days_list = self.leave_days[nurse_id]
        idx = bisect_right(days_list, day)
        return days_list[idx] if idx < len(days_list) else None

    def rest_budget(self, nurse_id, day):
        """Workdays allowed before the next mandatory rest, capped by H5 (5) and H9 (next leave)."""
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
    """Cheap necessary condition: every surgical day needs >=1 surgical nurse not on leave that day."""
    for d, day_type in enumerate(prob.days):
        if day_type != "S":
            continue
        if not any(not prob.is_leave[i][d] for i in range(prob.N_s)):
            return False
    return True


SHIFT_COST = {"M": 1, "A": 1, "E": 1, "B": 2}

# A fixed x_B can still admit multiple distinct saturating matchings (which specific
# nurse fills which slot), and that choice affects downstream (later-day) feasibility.
# variant 0 is the pure load-balancing (min-cost) choice; variants 1+ add random cost
# jitter so backtracking has real alternatives to retry instead of only ever recomputing
# the same greedy matching for a given x_B.
NUM_VARIANTS = 5
_RNG = random.Random(20240817)


def _try_matching(prob, day_type, pool, states, x_b, variant=0):
    cap = {"M": prob.m - x_b, "A": prob.a - x_b, "E": prob.e, "B": x_b}
    if cap["M"] < 0 or cap["A"] < 0:
        return None
    required = sum(cap.values())
    if required == 0:
        return {nurse_id: "R" for nurse_id in pool}

    n_pool = len(pool)
    SRC = 0
    NURSE0 = 1
    node_of = {"M": NURSE0 + n_pool, "A": NURSE0 + n_pool + 1,
               "E": NURSE0 + n_pool + 2, "B": NURSE0 + n_pool + 3}
    SINK = NURSE0 + n_pool + 4

    mf = MinCostFlow(SINK + 1)
    nurse_edges = {}  # nurse_id -> {shift: edge}
    for local_idx, nurse_id in enumerate(pool):
        st = states[nurse_id]
        # Prefer routing flow through nurses with more remaining budget (LCV-style
        # load balancing); variants add jitter to escape a greedy dead end on retry.
        cost = -st.shifts_remaining
        if variant != 0:
            cost += _RNG.randint(-3, 3)
        mf.add_edge(SRC, NURSE0 + local_idx, 1, cost)
        edges = {}
        for shift in ("M", "A", "E", "B"):
            if cap[shift] <= 0:
                continue
            if shift == "B" and st.shifts_remaining < 2:
                continue
            if not legal_action(st.prev_shift, shift, prob.is_surgical(nurse_id), day_type):
                continue
            edges[shift] = mf.add_edge(NURSE0 + local_idx, node_of[shift], 1)
        nurse_edges[nurse_id] = edges

    for shift, node in node_of.items():
        if cap[shift] > 0:
            mf.add_edge(node, SINK, cap[shift])

    if PROFILING:
        t0 = time.perf_counter()
    flow = mf.run(SRC, SINK, required)
    if PROFILING:
        PROFILE["maxflow_us"] += int((time.perf_counter() - t0) * 1_000_000)
        PROFILE["maxflow_calls"] += 1

    if flow != required:
        return None

    assignment = {}
    for nurse_id in pool:
        for shift, edge in nurse_edges[nurse_id].items():
            if edge[1] == 0:  # residual capacity 0 -> this unit of flow was used
                assignment[nurse_id] = shift
                break
        else:
            assignment[nurse_id] = "R"
    return assignment


def apply_day(prob, day, states, assignment):
    """Advance every nurse's state by one day. Returns the list of prior snapshots (for undo)."""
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


def state_signature(prob, states):
    # is_surgical must be part of the per-nurse key: two nurses can share identical
    # (prev_shift, days_to_rest, shifts_remaining) yet not be interchangeable, since
    # only a surgical nurse can ever fill B. Without it, two genuinely different
    # instances (e.g. "both surgical nurses blocked from B" vs. "one still free")
    # can collide onto the same aggregate signature and poison the failure memo.
    return tuple(sorted((prob.is_surgical(i), st.snapshot()) for i, st in enumerate(states)))


class Frame:
    __slots__ = ("day", "day_type", "xb_options", "next_idx", "applied",
                 "snapshots", "sig", "_pool", "_forced_r")

    def __init__(self, day, day_type, xb_options, sig):
        self.day = day
        self.day_type = day_type
        self.xb_options = xb_options
        self.next_idx = 0
        self.applied = False
        self.snapshots = None
        self.sig = sig
        self._pool = None
        self._forced_r = None


def build_frame(prob, day, states):
    day_type = prob.days[day]
    forced_r = []
    pool = []
    for i in range(prob.N):
        st = states[i]
        if prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining == 0:
            forced_r.append(i)
        else:
            pool.append(i)

    if day_type == "S":
        b_eligible_count = sum(
            1 for i in pool
            if prob.is_surgical(i)
            and states[i].shifts_remaining >= 2
            and legal_action(states[i].prev_shift, "B", True, "S")
        )
        xb_max = min(prob.m, prob.a, b_eligible_count)
        xb_values = range(1, xb_max + 1)
    else:
        xb_values = (0,)

    xb_options = [(x_b, v) for x_b in xb_values for v in range(NUM_VARIANTS)]

    sig = (day, state_signature(prob, states))
    return Frame(day, day_type, xb_options, sig), pool, forced_r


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
            frame, pool, forced_r = build_frame(prob, day, states)
            frame._pool = pool
            frame._forced_r = forced_r
            if frame.sig in infeasible_memo:
                frame.xb_options = []
            frames.append(frame)

        frame = frames[day]
        if frame.applied:
            undo_day(states, frame.snapshots)
            frame.applied = False

        found = None
        while frame.next_idx < len(frame.xb_options):
            x_b, variant = frame.xb_options[frame.next_idx]
            frame.next_idx += 1
            assignment = _try_matching(prob, frame.day_type, frame._pool, states, x_b, variant)
            if assignment is not None:
                for i in frame._forced_r:
                    assignment[i] = "R"
                found = assignment
                break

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


def main():
    if len(sys.argv) != 3:
        return
    out_path = sys.argv[2]
    if PROFILING:
        PROFILE.update({"maxflow_us": 0, "search_us": 0, "maxflow_calls": 0})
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
            "maxflow_us": PROFILE["maxflow_us"],
            "search_us": PROFILE["search_us"],
            "maxflow_calls": PROFILE["maxflow_calls"],
            "solver_success": roster is not None,
        })
    if roster is None:
        write_json(out_path, {})
        return
    write_json(out_path, roster_to_json(prob, roster))


if __name__ == "__main__":
    main()
