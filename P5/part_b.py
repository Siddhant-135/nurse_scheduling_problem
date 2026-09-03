"""part_b.py — Part B: target-guided construction + simulated-annealing polish.

Step 1: convex-cost min-cost-flow relaxation (ignoring day sequencing) gives each
        nurse a target M/A/E split and a true lower bound on the soft cost.
Step 2: day-by-day backtracking CSP construction (same Frame/undo-delta DFS
        architecture as part_a's own search), whose per-day min-cost-flow matching
        (the flow mechanism from P1's part_a — this part_a.py uses Kuhn's algorithm
        instead, so it's reimplemented here self-contained) is biased by
        gap_priority = target[i][X] - running[i][X] so construction is pulled
        toward balanced splits from day 0, not bolted on after the fact.
Step 3: simulated annealing over same-day pairwise swaps (any shift pair, gated
        by the same hard-constraint feasibility check used everywhere else),
        with a geometric cooling schedule over the wall-clock budget and an
        early stop once the Step-1 lower bound is reached.
"""

import math
import os
import random
import sys
import time
from collections import deque

import part_a

_PROFILE = os.environ.get("PROFILE") == "1"

Problem         = part_a.Problem
SHIFT_COST      = part_a.SHIFT_COST
write_json      = part_a.write_json
parse_input     = part_a.parse_input
_valid_instance = part_a._valid_instance
roster_to_json  = part_a.roster_to_json

_MAE = ("M", "A", "E")
_MAE_SET = frozenset(_MAE)
_SHIFT_IDX = {"M": 0, "A": 1, "E": 2}


# ── Cost helpers ───────────────────────────────────────────────────────────────

def _nurse_cost(M, A, E):
    tot = M + A + E
    return 3 * (M * M + A * A + E * E) - tot * tot


def _total_cost_sc(sc, N):
    return sum(_nurse_cost(sc[i][0], sc[i][1], sc[i][2]) for i in range(N))


def _init_sc_k(prob, roster):
    N, D = prob.N, prob.D
    sc = [[0, 0, 0] for _ in range(N)]
    k_used = [0] * N
    for i in range(N):
        for d in range(D):
            s = roster[i][d]
            if s != "R":
                k_used[i] += SHIFT_COST[s]
                if s in ("M", "B"): sc[i][0] += 1
                if s in ("A", "B"): sc[i][1] += 1
                if s == "E":        sc[i][2] += 1
    return sc, k_used


# ── Feasibility (binding gate for every swap, construction and SA alike) ───────

def _valid_transition(prev, curr, nxt):
    if curr in ("M", "B"):
        if prev in ("M", "B"): return False
        if prev == "E":         return False
    if curr in ("M", "A"):
        if prev == "B":         return False
    if curr == "B":
        if nxt not in ("R", "E"): return False
    if curr in ("M", "B"):
        if nxt in ("M", "B"):   return False
    if curr == "E":
        if nxt in ("M", "B"):   return False
    return True


def _h5_ok_after_work(roster, i, d, D):
    for start in range(max(0, d - 5), min(d + 1, D - 5)):
        all_work = True
        for dd in range(start, start + 6):
            s = roster[i][dd] if dd != d else "W"
            if s == "R":
                all_work = False
                break
        if all_work:
            return False
    return True


def _swap_feasible(prob, roster, i, j, d, X, Y, k_used):
    D, K = prob.D, prob.K
    if Y == "B" and i >= prob.N_s: return False
    if X == "B" and j >= prob.N_s: return False
    if prob.is_leave[i][d] or prob.is_leave[j][d]: return False
    dK_i = SHIFT_COST.get(Y, 0) - SHIFT_COST.get(X, 0)
    dK_j = -dK_i
    if dK_i > 0 and k_used[i] + dK_i > K: return False
    if dK_j > 0 and k_used[j] + dK_j > K: return False
    if X == "R":
        if not _h5_ok_after_work(roster, i, d, D): return False
    if Y == "R":
        if not _h5_ok_after_work(roster, j, d, D): return False
    prev_i = roster[i][d - 1] if d > 0 else "R"
    next_i = roster[i][d + 1] if d < D - 1 else "R"
    if not _valid_transition(prev_i, Y, next_i): return False
    prev_j = roster[j][d - 1] if d > 0 else "R"
    next_j = roster[j][d + 1] if d < D - 1 else "R"
    if not _valid_transition(prev_j, X, next_j): return False
    return True


def _apply_swap(i, j, d, X, Y, roster, sc, k_used):
    roster[i][d] = Y
    roster[j][d] = X
    if X in ("M", "B"): sc[i][0] -= 1
    if X in ("A", "B"): sc[i][1] -= 1
    if X == "E":         sc[i][2] -= 1
    if Y in ("M", "B"): sc[i][0] += 1
    if Y in ("A", "B"): sc[i][1] += 1
    if Y == "E":         sc[i][2] += 1
    k_used[i] += SHIFT_COST.get(Y, 0) - SHIFT_COST.get(X, 0)
    if Y in ("M", "B"): sc[j][0] -= 1
    if Y in ("A", "B"): sc[j][1] -= 1
    if Y == "E":         sc[j][2] -= 1
    if X in ("M", "B"): sc[j][0] += 1
    if X in ("A", "B"): sc[j][1] += 1
    if X == "E":         sc[j][2] += 1
    k_used[j] += SHIFT_COST.get(X, 0) - SHIFT_COST.get(Y, 0)


def _swap_cost_delta(sc, i, j, X, Y):
    """Total soft-cost change from swapping roster[i][d]=X <-> roster[j][d]=Y."""
    Mi, Ai, Ei = sc[i]
    Mj, Aj, Ej = sc[j]
    before = _nurse_cost(Mi, Ai, Ei) + _nurse_cost(Mj, Aj, Ej)

    Mi2, Ai2, Ei2 = Mi, Ai, Ei
    if X in ("M", "B"): Mi2 -= 1
    if X in ("A", "B"): Ai2 -= 1
    if X == "E":         Ei2 -= 1
    if Y in ("M", "B"): Mi2 += 1
    if Y in ("A", "B"): Ai2 += 1
    if Y == "E":         Ei2 += 1

    Mj2, Aj2, Ej2 = Mj, Aj, Ej
    if Y in ("M", "B"): Mj2 -= 1
    if Y in ("A", "B"): Aj2 -= 1
    if Y == "E":         Ej2 -= 1
    if X in ("M", "B"): Mj2 += 1
    if X in ("A", "B"): Aj2 += 1
    if X == "E":         Ej2 += 1

    return _nurse_cost(Mi2, Ai2, Ei2) + _nurse_cost(Mj2, Aj2, Ej2) - before


# ── Min-cost flow (the mechanism P1's part_a uses; this part_a.py uses Kuhn's
#    algorithm instead, which has no cost arcs, so it's reimplemented here to
#    carry the gap-priority bias below). ──────────────────────────────────────

class MinCostFlow:
    """SPFA-based successive-shortest-augmenting-path min-cost flow."""

    def __init__(self, n):
        self.graph = [[] for _ in range(n)]

    def add_edge(self, u, v, cap, cost=0):
        edge = [v, cap, cost, len(self.graph[v])]
        self.graph[u].append(edge)
        self.graph[v].append([u, 0, -cost, len(self.graph[u]) - 1])
        return edge

    def run(self, s, t, needed):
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


_MORNING_LIKE = {"M", "B"}


def _legal_action(prev_shift, action, is_surgical, day_type):
    if action == "B" and (not is_surgical or day_type != "S"):
        return False
    if action in _MORNING_LIKE and prev_shift in _MORNING_LIKE:
        return False
    if action in _MORNING_LIKE and prev_shift == "E":
        return False
    if action == "A" and prev_shift == "B":
        return False
    return True


_NUM_VARIANTS = 5


# ── Step 1: convex-cost relaxation → per-nurse target M/A/E split + lower bound ─

def _compute_targets(prob):
    """Ignoring sequencing, find each nurse's optimal M/A/E split via min-cost flow.

    Each nurse gets total_i = min(K, available_days) units of "work" to split
    across M/A/E. The cost of the k-th unit of any shift type is k (a convex,
    strictly increasing marginal), so successive-shortest-path flow naturally
    fills the cheapest (lowest-k) parallel edges first across all three types —
    which is exactly the most-balanced split, since the true soft cost
    (M-mu)^2+(A-mu)^2+(E-mu)^2 is minimized there.
    """
    N, D, K = prob.N, prob.D, prob.K
    # Each shift type's total is exact, not an estimate: H4 coverage is an
    # equality every day (count(M)+count(B)=m, count(A)+count(B)=a, count(E)=e,
    # with m/a/e fixed constants across all D days), so summed over the whole
    # roster: sum_i(C_M_i)=D*m, sum_i(C_A_i)=D*a, sum_i(C_E_i)=D*e exactly.
    # These three totals are NOT interchangeable — a unit of demand can't shift
    # from M's pool to A's pool, so each needs its own sink capacity.
    demand = {"M": D * prob.m, "A": D * prob.a, "E": D * prob.e}
    total_demand = demand["M"] + demand["A"] + demand["E"]
    total_i = []
    for i in range(N):
        avail = sum(1 for d in range(D) if not prob.is_leave[i][d])
        total_i.append(min(K, avail))

    SOURCE = 0
    NURSE0 = 1
    SHIFT_M = NURSE0 + N
    SHIFT_A = SHIFT_M + 1
    SHIFT_E = SHIFT_A + 1
    SINK = SHIFT_E + 1

    mf = MinCostFlow(SINK + 1)
    nurse_shift_edges = [{"M": [], "A": [], "E": []} for _ in range(N)]
    for i in range(N):
        t = total_i[i]
        if t <= 0:
            continue
        mf.add_edge(SOURCE, NURSE0 + i, t, 0)
        for X, node in (("M", SHIFT_M), ("A", SHIFT_A), ("E", SHIFT_E)):
            for k in range(1, t + 1):
                e = mf.add_edge(NURSE0 + i, node, 1, k)
                nurse_shift_edges[i][X].append(e)
    mf.add_edge(SHIFT_M, SINK, demand["M"], 0)
    mf.add_edge(SHIFT_A, SINK, demand["A"], 0)
    mf.add_edge(SHIFT_E, SINK, demand["E"], 0)

    if total_demand > 0:
        mf.run(SOURCE, SINK, total_demand)

    targets = []
    lower_bound = 0
    for i in range(N):
        cm = sum(1 for e in nurse_shift_edges[i]["M"] if e[1] == 0)
        ca = sum(1 for e in nurse_shift_edges[i]["A"] if e[1] == 0)
        ce = sum(1 for e in nurse_shift_edges[i]["E"] if e[1] == 0)
        targets.append({"M": cm, "A": ca, "E": ce})
        lower_bound += _nurse_cost(cm, ca, ce)
    return targets, lower_bound


# ── Step 2: target-guided day-by-day backtracking construction ─────────────────

def _target_guided_matching(prob, day_type, pool, states, x_b, targets, running,
                             variant, rng):
    """Same shape as P1's per-day flow matching, but nurse->shift arc cost is
    -gap_priority = running[i][X] - target[i][X] instead of a flat 0, so the
    flow prefers routing shift X to nurses who are furthest behind their target."""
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
    nurse_edges = {}
    for local_idx, nurse_id in enumerate(pool):
        st = states[nurse_id]
        cost = -st.shifts_remaining
        if variant != 0:
            cost += rng.randint(-3, 3)
        mf.add_edge(SRC, NURSE0 + local_idx, 1, cost)
        edges = {}
        for shift in ("M", "A", "E", "B"):
            if cap[shift] <= 0:
                continue
            if shift == "B" and st.shifts_remaining < 2:
                continue
            if not _legal_action(st.prev_shift, shift, prob.is_surgical(nurse_id), day_type):
                continue
            if shift == "B":
                gap = 0.5 * ((targets[nurse_id]["M"] - running[nurse_id][0]) +
                             (targets[nurse_id]["A"] - running[nurse_id][1]))
            else:
                gap = targets[nurse_id][shift] - running[nurse_id][_SHIFT_IDX[shift]]
            edges[shift] = mf.add_edge(NURSE0 + local_idx, node_of[shift], 1, -gap)
        nurse_edges[nurse_id] = edges

    for shift, node in node_of.items():
        if cap[shift] > 0:
            mf.add_edge(node, SINK, cap[shift])

    flow = mf.run(SRC, SINK, required)
    if flow != required:
        return None

    assignment = {}
    for nurse_id in pool:
        for shift, edge in nurse_edges[nurse_id].items():
            if edge[1] == 0:
                assignment[nurse_id] = shift
                break
        else:
            assignment[nurse_id] = "R"
    return assignment


def _target_guided_search(prob, deadline, targets, rng):
    """Day-by-day DFS with backtracking and undo-deltas (same architecture as
    part_a's own search), driving _target_guided_matching per day."""
    if not part_a.feasibility_precheck(prob):
        return None

    states = part_a.init_states(prob)
    N, D = prob.N, prob.D
    roster = [[None] * D for _ in range(N)]
    running = [[0, 0, 0] for _ in range(N)]
    frames = []
    infeasible_memo = set()
    day = 0

    while 0 <= day < D:
        if time.time() > deadline:
            return None

        if day == len(frames):
            day_type = prob.days[day]
            forced_r, pool = [], []
            for i in range(N):
                st = states[i]
                if prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining == 0:
                    forced_r.append(i)
                else:
                    pool.append(i)

            if day_type == "S":
                b_eligible = sum(
                    1 for i in pool
                    if prob.is_surgical(i)
                    and states[i].shifts_remaining >= 2
                    and _legal_action(states[i].prev_shift, "B", True, "S")
                )
                xb_max = min(prob.m, prob.a, b_eligible)
                xb_values = range(1, xb_max + 1)
            else:
                xb_values = (0,)

            xb_options = [(x_b, v) for x_b in xb_values for v in range(_NUM_VARIANTS)]
            sig = (day, part_a.state_signature(prob, day, states))
            if sig in infeasible_memo:
                xb_options = []
            frames.append({
                "day_type": day_type, "pool": pool, "forced_r": forced_r,
                "xb_options": xb_options, "next_idx": 0,
                "applied": False, "snapshots": None, "running_snaps": None,
                "sig": sig,
            })

        frame = frames[day]
        if frame["applied"]:
            part_a.undo_day(states, frame["snapshots"])
            for i in range(N):
                running[i] = list(frame["running_snaps"][i])
            frame["applied"] = False

        found = None
        while frame["next_idx"] < len(frame["xb_options"]):
            x_b, variant = frame["xb_options"][frame["next_idx"]]
            frame["next_idx"] += 1
            assignment = _target_guided_matching(
                prob, frame["day_type"], frame["pool"], states, x_b,
                targets, running, variant, rng)
            if assignment is not None:
                for i in frame["forced_r"]:
                    assignment[i] = "R"
                found = assignment
                break

        if found is not None:
            running_snaps = [list(r) for r in running]
            snapshots = part_a.apply_day(prob, day, states, found)
            for i in range(N):
                s = found[i]
                if s == "M": running[i][0] += 1
                elif s == "A": running[i][1] += 1
                elif s == "E": running[i][2] += 1
                elif s == "B": running[i][0] += 1; running[i][1] += 1
            frame["applied"] = True
            frame["snapshots"] = snapshots
            frame["running_snaps"] = running_snaps
            for i in range(N):
                roster[i][day] = found[i]
            day += 1
        else:
            infeasible_memo.add(frame["sig"])
            frames.pop()
            day -= 1
            if day < 0:
                return None

    return roster


# ── Step 3: simulated annealing polish ──────────────────────────────────────────

def _simulated_annealing(prob, roster, sc, k_used, deadline, lower_bound, rng):
    N, D = prob.N, prob.D
    best_roster = [row[:] for row in roster]
    best_cost = _total_cost_sc(sc, N)
    current_cost = best_cost

    start = time.time()
    total_budget = max(0.01, deadline - start)

    sample_deltas = []
    for _ in range(200):
        d = rng.randrange(D)
        i = rng.randrange(N - 1)
        j = rng.randrange(i + 1, N)
        X, Y = roster[i][d], roster[j][d]
        if X == Y:
            continue
        delta = _swap_cost_delta(sc, i, j, X, Y)
        if delta > 0:
            sample_deltas.append(delta)
    T0 = max(1.0, (sum(sample_deltas) / len(sample_deltas)) if sample_deltas else 4.0)
    T_end = 0.05

    iters = 0
    while True:
        if best_cost <= lower_bound:
            break
        now = time.time()
        if now >= deadline:
            break
        frac = min(1.0, (now - start) / total_budget)
        T = T0 * ((T_end / T0) ** frac)

        d = rng.randrange(D)
        i = rng.randrange(N - 1)
        j = rng.randrange(i + 1, N)
        X, Y = roster[i][d], roster[j][d]
        if X == Y:
            continue
        if not _swap_feasible(prob, roster, i, j, d, X, Y, k_used):
            continue
        delta = _swap_cost_delta(sc, i, j, X, Y)
        if delta > 0:
            if rng.random() >= math.exp(-delta / max(T, 1e-6)):
                continue
        _apply_swap(i, j, d, X, Y, roster, sc, k_used)
        current_cost += delta
        if current_cost < best_cost:
            best_cost = current_cost
            best_roster = [row[:] for row in roster]

        iters += 1
        if iters % 1000 == 0 and time.time() >= deadline:
            break

    return best_roster, best_cost


# ── Main ──────────────────────────────────────────────────────────────────────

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
    rng = random.Random(20240817)

    # Step 1: convex-cost relaxation -> per-nurse targets + true lower bound
    t0 = time.time()
    targets, lower_bound = _compute_targets(prob)
    t1_us = int((time.time() - t0) * 1_000_000)

    # Step 2: target-guided day-by-day backtracking construction
    t0 = time.time()
    construct_deadline = min(deadline, start + max(0.05, budget * 0.5))
    roster = _target_guided_search(prob, construct_deadline, targets, rng)
    used_fallback = False

    # Fallback: plain (untargeted) part_a search if construction failed/timed out
    if roster is None and time.time() < deadline:
        used_fallback = True
        roster = part_a.search(prob, deadline)
    t2_us = int((time.time() - t0) * 1_000_000)

    if roster is None:
        if _PROFILE:
            _write_profile(start, lower_bound, None, None, t1_us, t2_us, 0, False, used_fallback)
        write_json(out_path, {})
        return

    _construct_sc, _ = _init_sc_k(prob, roster)
    construction_cost = _total_cost_sc(_construct_sc, N)

    # Step 3: simulated annealing polish over the remaining budget
    t0 = time.time()
    sc, k_used = _init_sc_k(prob, roster)
    best_roster, best_cost = _simulated_annealing(
        prob, roster, sc, k_used, deadline, lower_bound, rng)
    t3_us = int((time.time() - t0) * 1_000_000)

    if _PROFILE:
        _write_profile(start, lower_bound, construction_cost, best_cost,
                        t1_us, t2_us, t3_us, True, used_fallback)

    write_json(out_path, roster_to_json(prob, best_roster))


def _write_profile(start, lower_bound, construction_cost, final_cost,
                    targets_us, construct_us, sa_us, solver_success, used_fallback):
    total_us = int((time.time() - start) * 1_000_000)
    gap = None if final_cost is None else final_cost - lower_bound
    sys.stderr.write(
        f"[P5] lb={lower_bound} construct={construction_cost} final={final_cost} "
        f"gap={gap} fallback={used_fallback} "
        f"targets={targets_us/1e6:.3f}s construct={construct_us/1e6:.3f}s "
        f"sa={sa_us/1e6:.3f}s total={total_us/1e6:.3f}s\n"
    )
    timing_path = os.environ.get("TIMING_PATH")
    if timing_path:
        write_json(timing_path, {
            "total_us": total_us,
            "targets_us": targets_us,
            "construct_us": construct_us,
            "sa_us": sa_us,
            "search_us": construct_us + sa_us,
            "lower_bound": lower_bound,
            "construction_cost": construction_cost,
            "final_cost": final_cost,
            "used_fallback": used_fallback,
            "solver_success": solver_success,
        })


if __name__ == "__main__":
    main()
