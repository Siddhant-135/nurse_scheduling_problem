"""Nurse Rostering — Part B.

Same hard constraints as Part A, then minimise the soft cost

    C = Σ_i [ 3(M_i² + A_i² + E_i²) − (M_i + A_i + E_i)² ]

(B increments both M and A). CLI:

    python part_b.py <input_csv> <output_json>
"""

import random
import sys
import time

import part_a


###################
# Class / reused declarations
#
# Instance, I/O, and the Part A search are imported so this file stays
# self-contained for the submission zip (part_a.py + part_b.py only).
###################

Problem = part_a.Problem
SHIFT_COST = part_a.SHIFT_COST
write_json = part_a.write_json
parse_input = part_a.parse_input
_valid_instance = part_a._valid_instance
roster_to_json = part_a.roster_to_json


###################
# Outer search (iterated local search)
#
# Phase 1: Part A's CSP search for any feasible roster.
# Phase 2: first-improving pairwise swaps until a local minimum.
# Phase 3: while time remains, perturb the incumbent with random feasible
# swaps, re-descend, and keep the best cost. Restart from the incumbent
# when a perturbation does not improve.
#
# Heuristics: shuffle days each descent; perturb_size ≈ max(3, ND/50);
# cheap cost-delta before the hard-constraint check.
###################

def local_search(prob, roster, deadline):
    N, D = prob.N, prob.D
    sc, k_used = _init_sc_k(prob, roster)
    days = list(range(D))

    improved = True
    while improved and time.time() < deadline:
        improved = False
        random.shuffle(days)
        for d in days:
            if time.time() > deadline:
                break
            for i in range(N - 1):
                for j in range(i + 1, N):
                    X = roster[i][d]
                    Y = roster[j][d]
                    if X == Y:
                        continue
                    if _swap_delta(i, j, X, Y, sc) >= 0:
                        continue
                    if not _swap_feasible(prob, roster, i, j, d, X, Y, k_used):
                        continue
                    _apply_swap(i, j, d, X, Y, roster, sc, k_used)
                    improved = True

    return roster, sc


def _perturb(prob, roster, sc, k_used, n_moves):
    N, D = prob.N, prob.D
    done = 0
    for _ in range(n_moves * 40):
        if done >= n_moves:
            break
        d = random.randrange(D)
        i = random.randrange(N - 1)
        j = random.randrange(i + 1, N)
        X, Y = roster[i][d], roster[j][d]
        if X == Y:
            continue
        if not _swap_feasible(prob, roster, i, j, d, X, Y, k_used):
            continue
        _apply_swap(i, j, d, X, Y, roster, sc, k_used)
        done += 1


###################
# Inner neighbourhood (same-day swaps)
#
# A move swaps two nurses' labels on one day. Daily coverage (H4) and
# H7's "≥1 B on S days" are invariant under any swap. Remaining checks:
# surgical-only B (H1), leave stays R (H9), K after B↔non-B (H8),
# six-day rest windows when R becomes work (H5), and the H2/H3/H6
# automaton on (prev, new, next) for both nurses.
###################

def _nurse_cost(M, A, E):
    tot = M + A + E
    return 3 * (M * M + A * A + E * E) - tot * tot


def _total_cost(sc, N):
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
                if s in ("M", "B"):
                    sc[i][0] += 1
                if s in ("A", "B"):
                    sc[i][1] += 1
                if s == "E":
                    sc[i][2] += 1
    return sc, k_used


def _valid_transition(prev, curr, nxt):
    if curr in ("M", "B"):
        if prev in ("M", "B"):
            return False
        if prev == "E":
            return False
    if curr in ("M", "A") and prev == "B":
        return False
    if curr == "B" and nxt not in ("R", "E"):
        return False
    if curr in ("M", "B") and nxt in ("M", "B"):
        return False
    if curr == "E" and nxt in ("M", "B"):
        return False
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
    if Y == "B" and i >= prob.N_s:
        return False
    if X == "B" and j >= prob.N_s:
        return False
    if prob.is_leave[i][d] or prob.is_leave[j][d]:
        return False

    dK_i = SHIFT_COST.get(Y, 0) - SHIFT_COST.get(X, 0)
    if dK_i > 0 and k_used[i] + dK_i > K:
        return False
    if -dK_i > 0 and k_used[j] - dK_i > K:
        return False

    if X == "R" and not _h5_ok_after_work(roster, i, d, D):
        return False
    if Y == "R" and not _h5_ok_after_work(roster, j, d, D):
        return False

    prev_i = roster[i][d - 1] if d > 0 else "R"
    next_i = roster[i][d + 1] if d < D - 1 else "R"
    if not _valid_transition(prev_i, Y, next_i):
        return False
    prev_j = roster[j][d - 1] if d > 0 else "R"
    next_j = roster[j][d + 1] if d < D - 1 else "R"
    if not _valid_transition(prev_j, X, next_j):
        return False
    return True


def _swap_delta(i, j, X, Y, sc):
    Mi, Ai, Ei = sc[i]
    Mj, Aj, Ej = sc[j]
    before = _nurse_cost(Mi, Ai, Ei) + _nurse_cost(Mj, Aj, Ej)

    Mi2, Ai2, Ei2 = Mi, Ai, Ei
    if X in ("M", "B"):
        Mi2 -= 1
    if X in ("A", "B"):
        Ai2 -= 1
    if X == "E":
        Ei2 -= 1
    if Y in ("M", "B"):
        Mi2 += 1
    if Y in ("A", "B"):
        Ai2 += 1
    if Y == "E":
        Ei2 += 1

    Mj2, Aj2, Ej2 = Mj, Aj, Ej
    if Y in ("M", "B"):
        Mj2 -= 1
    if Y in ("A", "B"):
        Aj2 -= 1
    if Y == "E":
        Ej2 -= 1
    if X in ("M", "B"):
        Mj2 += 1
    if X in ("A", "B"):
        Aj2 += 1
    if X == "E":
        Ej2 += 1

    return _nurse_cost(Mi2, Ai2, Ei2) + _nurse_cost(Mj2, Aj2, Ej2) - before


def _apply_swap(i, j, d, X, Y, roster, sc, k_used):
    roster[i][d] = Y
    roster[j][d] = X

    if X in ("M", "B"):
        sc[i][0] -= 1
    if X in ("A", "B"):
        sc[i][1] -= 1
    if X == "E":
        sc[i][2] -= 1
    if Y in ("M", "B"):
        sc[i][0] += 1
    if Y in ("A", "B"):
        sc[i][1] += 1
    if Y == "E":
        sc[i][2] += 1
    k_used[i] += SHIFT_COST.get(Y, 0) - SHIFT_COST.get(X, 0)

    if Y in ("M", "B"):
        sc[j][0] -= 1
    if Y in ("A", "B"):
        sc[j][1] -= 1
    if Y == "E":
        sc[j][2] -= 1
    if X in ("M", "B"):
        sc[j][0] += 1
    if X in ("A", "B"):
        sc[j][1] += 1
    if X == "E":
        sc[j][2] += 1
    k_used[j] += SHIFT_COST.get(X, 0) - SHIFT_COST.get(Y, 0)


###################
# Logistics
###################

# parse_input / write_json / roster_to_json come from part_a.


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

    roster = part_a.search(prob, deadline)
    if roster is None:
        write_json(out_path, {})
        return

    roster, sc = local_search(prob, roster, deadline)
    best_cost = _total_cost(sc, N)
    best_roster = [row[:] for row in roster]

    if time.time() < deadline - 0.15:
        current_roster = [row[:] for row in best_roster]
        current_sc, current_k = _init_sc_k(prob, current_roster)
        perturb_size = max(3, (N * D) // 50)

        while time.time() < deadline - 0.05:
            _perturb(prob, current_roster, current_sc, current_k, perturb_size)
            current_roster, current_sc = local_search(
                prob, current_roster, deadline,
            )
            _, current_k = _init_sc_k(prob, current_roster)
            cost = _total_cost(current_sc, N)
            if cost < best_cost:
                best_cost = cost
                best_roster = [row[:] for row in current_roster]
            else:
                current_roster = [row[:] for row in best_roster]
                current_sc, current_k = _init_sc_k(prob, current_roster)

    write_json(out_path, roster_to_json(prob, best_roster))


if __name__ == "__main__":
    main()
