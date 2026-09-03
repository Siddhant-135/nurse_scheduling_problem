import json
import os
import sys
import time
from pathlib import Path

import part_a

# Shift index: M=0, A=1, E=2
_IDX = {"M": 0, "A": 1, "E": 2}


def _compute_counts(prob, roster):
    """Per-nurse [C_M, C_A, C_E] counts. B counts as +1 to both M and A."""
    counts = [[0, 0, 0] for _ in range(prob.N)]
    for i in range(prob.N):
        for d in range(prob.D):
            s = roster[i][d]
            if s == "M":
                counts[i][0] += 1
            elif s == "A":
                counts[i][1] += 1
            elif s == "E":
                counts[i][2] += 1
            elif s == "B":
                counts[i][0] += 1
                counts[i][1] += 1
    return counts


def _cost(counts):
    """Full Part B cost: 3 * Σ_i variance(C_M, C_A, C_E)."""
    total = 0
    for c in counts:
        mu = (c[0] + c[1] + c[2]) / 3
        total += (c[0] - mu) ** 2 + (c[1] - mu) ** 2 + (c[2] - mu) ** 2
    return round(3 * total)


def _swap_delta(counts, i, xi, j, yj):
    """
    Cost delta for swapping nurse i (shift xi -> yj) and nurse j (shift yj -> xi).
    xi, yj are indices 0=M, 1=A, 2=E. Uses analytic formula; mu unchanged per nurse.
    Returns delta (negative = improvement).
    """
    c_ix = counts[i][xi]
    c_iy = counts[i][yj]
    c_jx = counts[j][xi]
    c_jy = counts[j][yj]
    # Δf_i = 2(c_iy - c_ix) + 2,  Δf_j = 2(c_jx - c_jy) + 2
    # Δcost = 3 * (Δf_i + Δf_j)
    delta_f = 2 * (c_iy - c_ix + c_jx - c_jy) + 4
    return 3 * delta_f


def swap_postprocess(prob, roster, deadline):
    """
    Idea 1: repeatedly swap equivalent-state nurses on the same day to lower cost.
    Equivalent = same (is_surgical, prev_shift, days_to_rest, shifts_remaining).
    Swap is always constraint-safe for M/A/E; skip B to keep it simple.
    """
    counts = _compute_counts(prob, roster)

    improved = True
    while improved and time.time() < deadline:
        improved = False
        states = part_a.init_states(prob)

        for d in range(prob.D):
            # Group free nurses (non-R, non-B) by equivalence key
            groups = {}
            for i in range(prob.N):
                s = roster[i][d]
                if s not in _IDX:
                    continue
                st = states[i]
                key = (i < prob.N_s, st.prev_shift, st.days_to_rest, st.shifts_remaining)
                groups.setdefault(key, []).append(i)

            for group in groups.values():
                if len(group) < 2:
                    continue
                # Greedy pairwise swap
                nurses = list(group)
                for pi in range(len(nurses)):
                    for pj in range(pi + 1, len(nurses)):
                        i, j = nurses[pi], nurses[pj]
                        si = roster[i][d]
                        sj = roster[j][d]
                        if si == sj:
                            continue
                        xi, yj = _IDX[si], _IDX[sj]
                        if _swap_delta(counts, i, xi, j, yj) < 0:
                            roster[i][d], roster[j][d] = sj, si
                            counts[i][xi] -= 1; counts[i][yj] += 1
                            counts[j][yj] -= 1; counts[j][xi] += 1
                            # Update for subsequent pairs in this group
                            si, sj = sj, si
                            xi, yj = yj, xi
                            improved = True

            # Advance states with current (possibly updated) assignments
            asg = {i: roster[i][d] for i in range(prob.N)}
            part_a.apply_day(prob, d, states, asg)

    return roster


def _cost_aware_matching(prob, day, states, x_b, counts, variant=0):
    """
    Idea 2: like P1's _try_matching but adds C_{i,X} as secondary cost on each
    nurse->shift arc, biasing flow toward nurses who have done fewer X shifts.
    """
    import random
    rng = random.Random(variant * 31337)

    day_type = prob.days[day]
    cap = {"M": prob.m - x_b, "A": prob.a - x_b, "E": prob.e, "B": x_b}
    if cap["M"] < 0 or cap["A"] < 0:
        return None

    forced_r, pool = [], []
    for i in range(prob.N):
        st = states[i]
        if prob.is_leave[i][day] or st.days_to_rest == 0 or st.shifts_remaining == 0:
            forced_r.append(i)
        else:
            pool.append(i)

    required = sum(cap.values())
    if required == 0:
        asg = {i: "R" for i in range(prob.N)}
        return asg

    from collections import deque
    n_pool = len(pool)
    SRC = 0; NURSE0 = 1
    node_of = {"M": NURSE0 + n_pool, "A": NURSE0 + n_pool + 1,
               "E": NURSE0 + n_pool + 2, "B": NURSE0 + n_pool + 3}
    SINK = NURSE0 + n_pool + 4

    mf = part_a.MinCostFlow(SINK + 1)
    nurse_edges = {}
    for local_idx, nurse_id in enumerate(pool):
        st = states[nurse_id]
        base_cost = -st.shifts_remaining
        if variant != 0:
            base_cost += rng.randint(-2, 2)
        mf.add_edge(SRC, NURSE0 + local_idx, 1, base_cost)
        edges = {}
        for shift in ("M", "A", "E", "B"):
            if cap[shift] <= 0:
                continue
            if shift == "B" and st.shifts_remaining < 2:
                continue
            if not part_a.legal_action(st.prev_shift, shift, prob.is_surgical(nurse_id), day_type):
                continue
            # Idea 2: secondary cost = how many times this nurse has done this shift
            if shift == "B":
                shift_load = counts[nurse_id][0] + counts[nurse_id][1]
            elif shift in _IDX:
                shift_load = counts[nurse_id][_IDX[shift]]
            else:
                shift_load = 0
            edges[shift] = mf.add_edge(NURSE0 + local_idx, node_of[shift], 1, shift_load)
        nurse_edges[nurse_id] = edges

    for shift, node in node_of.items():
        if cap[shift] > 0:
            mf.add_edge(node, SINK, cap[shift])

    flow = mf.run(SRC, SINK, required)
    if flow != required:
        return None

    asg = {i: "R" for i in range(prob.N)}
    for nurse_id in pool:
        for shift, edge in nurse_edges[nurse_id].items():
            if edge[1] == 0:
                asg[nurse_id] = shift
                break
    for i in forced_r:
        asg[i] = "R"
    return asg


def _cost_aware_search(prob, deadline, counts):
    """
    Idea 2: DFS like P1 but uses cost-aware flow (shift-load secondary cost).
    counts is updated in-place as days are assigned.
    """
    if not part_a.feasibility_precheck(prob):
        return None

    states = part_a.init_states(prob)
    roster = [[None] * prob.D for _ in range(prob.N)]
    infeasible_memo = set()

    # Each frame: (day, xb_options_iter, applied, snapshots, count_snapshots, sig)
    frames = []
    day = 0

    while 0 <= day < prob.D:
        if time.time() > deadline:
            return None

        if day == len(frames):
            day_type = prob.days[day]
            forced_r, pool = [], []
            for i in range(prob.N):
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
                    and part_a.legal_action(states[i].prev_shift, "B", True, "S")
                )
                xb_max = min(prob.m, prob.a, b_eligible)
                xb_values = list(range(1, xb_max + 1))
            else:
                xb_values = [0]

            options = [(x_b, v) for x_b in xb_values for v in range(part_a.NUM_VARIANTS)]
            sig = (day, part_a.state_signature(prob, states))
            if sig in infeasible_memo:
                options = []
            frames.append({
                "options": options, "idx": 0,
                "applied": False, "snapshots": None, "count_snaps": None,
                "sig": sig, "forced_r": forced_r,
            })

        frame = frames[day]
        if frame["applied"]:
            part_a.undo_day(states, frame["snapshots"])
            # Undo count updates
            for i, s in enumerate(frame["count_snaps"]):
                counts[i] = list(s)
            frame["applied"] = False

        found = None
        while frame["idx"] < len(frame["options"]):
            x_b, variant = frame["options"][frame["idx"]]
            frame["idx"] += 1
            asg = _cost_aware_matching(prob, day, states, x_b, counts, variant)
            if asg is not None:
                found = asg
                break

        if found is not None:
            count_snaps = [list(c) for c in counts]
            snapshots = part_a.apply_day(prob, day, states, found)
            # Update counts
            for i in range(prob.N):
                s = found[i]
                if s == "M":
                    counts[i][0] += 1
                elif s == "A":
                    counts[i][1] += 1
                elif s == "E":
                    counts[i][2] += 1
                elif s == "B":
                    counts[i][0] += 1
                    counts[i][1] += 1
            frame["applied"] = True
            frame["snapshots"] = snapshots
            frame["count_snaps"] = count_snaps
            for i in range(prob.N):
                roster[i][day] = found[i]
            day += 1
        else:
            infeasible_memo.add(frame["sig"])
            frames.pop()
            day -= 1

    return roster


def main():
    if len(sys.argv) != 3:
        return
    out_path = sys.argv[2]
    start = time.time()

    try:
        N, D, Ns, Ng, m, a, e, T, days, K, leaves = part_a.parse_input(sys.argv[1])
    except (OSError, ValueError, KeyError, StopIteration):
        part_a.write_json(out_path, {})
        return

    if not part_a._valid_instance(N, D, Ns, Ng, m, a, e, days, leaves):
        part_a.write_json(out_path, {})
        return

    if N == 0 or D == 0:
        part_a.write_json(out_path, {})
        return

    budget = T if T > 0 else 20.0
    hard_deadline = start + max(0.05, budget - 0.1)
    # Reserve last ~15% of budget for swap post-processing
    search_deadline = start + max(0.05, budget * 0.85 - 0.1)

    prob = part_a.Problem(N, D, Ns, Ng, m, a, e, T, days, K, leaves)

    best_roster = None
    best_cost = float("inf")

    # Phase 1: cost-aware search (idea 2)
    counts = [[0, 0, 0] for _ in range(N)]
    roster = _cost_aware_search(prob, search_deadline, counts)
    if roster is not None:
        c = _cost(_compute_counts(prob, roster))
        if c < best_cost:
            best_cost = c
            best_roster = [row[:] for row in roster]

    # If cost-aware search timed out or failed, fall back to P1's solver
    if best_roster is None and time.time() < hard_deadline:
        roster = part_a.search(prob, search_deadline)
        if roster is not None:
            c = _cost(_compute_counts(prob, roster))
            if c < best_cost:
                best_cost = c
                best_roster = [row[:] for row in roster]

    if best_roster is None:
        part_a.write_json(out_path, {})
        return

    # Phase 2: swap post-processing (idea 1) with remaining time
    swap_deadline = hard_deadline - 0.05
    best_roster = swap_postprocess(prob, best_roster, swap_deadline)

    timing_path = os.environ.get("TIMING_PATH")
    if timing_path:
        part_a.write_json(timing_path, {
            "total_us": int((time.time() - start) * 1_000_000),
            "search_us": 0,
            "solver_success": True,
        })

    part_a.write_json(out_path, part_a.roster_to_json(prob, best_roster))


if __name__ == "__main__":
    main()
