"""part_b.py — Nurse Rostering CSP, Part B: minimise soft-constraint cost.

Strategy:
  1. Feasibility phase: run part_a's proven CSP search to get any valid roster.
  2. Local search: iterate over all same-day nurse pairs; accept every swap that
     (a) strictly reduces the soft cost and (b) preserves all hard constraints.
     Repeat until no improvement or deadline.
  3. Iterated local search (ILS): while time remains, perturb the best roster
     with a small number of random feasible swaps, then re-run local search.
     Keep the best solution found.

The objective is:
    C = 3*(M_i^2+A_i^2+E_i^2) - (M_i+A_i+E_i)^2  summed over nurses
      = (M_i-A_i)^2 + (A_i-E_i)^2 + (M_i-E_i)^2  summed over nurses
Minimised when each nurse's M/A/E counts are equal.
"""

import csv
import json
import os
import random
import sys
import time
from pathlib import Path

import part_a

# ── Re-use unchanged machinery from part_a ────────────────────────────────────

Problem          = part_a.Problem
SHIFT_COST       = part_a.SHIFT_COST
write_json       = part_a.write_json
parse_input      = part_a.parse_input
_valid_instance  = part_a._valid_instance
roster_to_json   = part_a.roster_to_json


# ── Soft-cost helpers ─────────────────────────────────────────────────────────

def _nurse_cost(M, A, E):
    tot = M + A + E
    return 3 * (M * M + A * A + E * E) - tot * tot


def _total_cost(sc, N):
    return sum(_nurse_cost(sc[i][0], sc[i][1], sc[i][2]) for i in range(N))


def _init_sc_k(prob, roster):
    """Compute per-nurse shift counts and K usage from a complete roster."""
    N, D = prob.N, prob.D
    sc = [[0, 0, 0] for _ in range(N)]   # [M_count, A_count, E_count]
    k_used = [0] * N
    for i in range(N):
        for d in range(D):
            s = roster[i][d]
            if s != "R":
                k_used[i] += SHIFT_COST[s]
                if s in ("M", "B"): sc[i][0] += 1
                if s in ("A", "B"): sc[i][1] += 1
                if s == "E":         sc[i][2] += 1
    return sc, k_used


# ── Hard-constraint checks for swaps ─────────────────────────────────────────

def _valid_transition(prev, curr, nxt):
    """True iff (prev→curr→nxt) satisfies H2, H3, H6."""
    if curr in ("M", "B"):
        if prev in ("M", "B"): return False   # H2
        if prev == "E":         return False   # H3
    if curr in ("M", "A"):
        if prev == "B":         return False   # H6 backward
    if curr == "B":
        if nxt not in ("R", "E"): return False  # H6 forward
    if curr in ("M", "B"):
        if nxt in ("M", "B"):   return False   # H2 forward
    if curr == "E":
        if nxt in ("M", "B"):   return False   # H3 forward
    return True


def _h5_ok_after_work(roster, i, d, D):
    """Check H5 for nurse i on day d when day d changes from R to a work shift."""
    for start in range(max(0, d - 5), min(d + 1, D - 5)):
        all_work = True
        for dd in range(start, start + 6):
            s = roster[i][dd] if dd != d else "W"   # W = any non-R marker
            if s == "R":
                all_work = False
                break
        if all_work:
            return False
    return True


def _swap_feasible(prob, roster, i, j, d, X, Y, k_used):
    """True iff swapping roster[i][d]=X ↔ roster[j][d]=Y keeps hard constraints."""
    D = prob.D
    K = prob.K

    # B only for surgical nurses (after swap: i gets Y, j gets X)
    if Y == "B" and i >= prob.N_s: return False
    if X == "B" and j >= prob.N_s: return False

    # Leave days must stay R — leave nodes already hold R and won't be X or Y
    # (both nurses are currently non-R, and we don't swap into a leave day)
    if prob.is_leave[i][d] or prob.is_leave[j][d]: return False

    # K budget — changes only when B and non-B are swapped
    dK_i = SHIFT_COST.get(Y, 0) - SHIFT_COST.get(X, 0)
    dK_j = -dK_i
    if dK_i > 0 and k_used[i] + dK_i > K: return False
    if dK_j > 0 and k_used[j] + dK_j > K: return False

    # H5 — relevant only when one party's shift becomes R (gains rest)
    # If X=="R": i currently has rest, gains work shift Y → check H5 for i
    if X == "R":
        if not _h5_ok_after_work(roster, i, d, D): return False
    if Y == "R":
        if not _h5_ok_after_work(roster, j, d, D): return False

    # Transition constraints for nurse i (now gets Y instead of X)
    prev_i = roster[i][d - 1] if d > 0 else "R"
    next_i = roster[i][d + 1] if d < D - 1 else "R"
    if not _valid_transition(prev_i, Y, next_i): return False

    # Transition constraints for nurse j (now gets X instead of Y)
    prev_j = roster[j][d - 1] if d > 0 else "R"
    next_j = roster[j][d + 1] if d < D - 1 else "R"
    if not _valid_transition(prev_j, X, next_j): return False

    return True


# ── Swap cost-delta computation ───────────────────────────────────────────────

def _swap_delta(i, j, X, Y, sc):
    """Cost change (can be negative) from swapping X (nurse i) ↔ Y (nurse j)."""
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


def _apply_swap(i, j, d, X, Y, roster, sc, k_used):
    """Apply the swap and update sc and k_used in place."""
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


# ── Local search ──────────────────────────────────────────────────────────────

def local_search(prob, roster, deadline):
    """First-improving local search via same-day pairwise nurse swaps.

    Returns (roster, sc) with the improved assignment.
    """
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
                    # Cost check first (cheap); skip if not improving
                    if _swap_delta(i, j, X, Y, sc) >= 0:
                        continue
                    # Feasibility check
                    if not _swap_feasible(prob, roster, i, j, d, X, Y, k_used):
                        continue
                    _apply_swap(i, j, d, X, Y, roster, sc, k_used)
                    improved = True

    return roster, sc


# ── ILS perturbation ──────────────────────────────────────────────────────────

def _perturb(prob, roster, sc, k_used, n_moves):
    """Perform n_moves random feasible swaps regardless of cost."""
    N, D = prob.N, prob.D
    done = 0
    for _ in range(n_moves * 40):          # generous attempt budget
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

    # Phase 1: CSP search for feasibility (part_a — proven reliable)
    roster = part_a.search(prob, deadline)
    if roster is None:
        write_json(out_path, {})
        return

    # Phase 2: local search to minimise cost
    roster, sc = local_search(prob, roster, deadline)
    best_cost = _total_cost(sc, N)
    best_roster = [row[:] for row in roster]

    # Phase 3: iterated local search while time remains.
    # Cost is a sum of squares, so 0 is a provable global optimum — stop
    # immediately if reached. Otherwise stop once STALL_LIMIT consecutive
    # perturb+re-optimize rounds fail to improve on the best found, rather
    # than always burning the full time budget on no-op iterations.
    STALL_LIMIT = 200
    if best_cost > 0 and time.time() < deadline - 0.15:
        current_roster = [row[:] for row in best_roster]
        current_sc, current_k = _init_sc_k(prob, current_roster)
        perturb_size = max(3, (N * D) // 50)
        stall = 0

        while best_cost > 0 and stall < STALL_LIMIT and time.time() < deadline - 0.05:
            _perturb(prob, current_roster, current_sc, current_k, perturb_size)
            current_roster, current_sc = local_search(prob, current_roster, deadline)
            # Recompute k_used after local_search (sc is already updated in-place)
            _, current_k = _init_sc_k(prob, current_roster)

            cost = _total_cost(current_sc, N)
            if cost < best_cost:
                best_cost = cost
                best_roster = [row[:] for row in current_roster]
                stall = 0
            else:
                stall += 1
                # Restart from best
                current_roster = [row[:] for row in best_roster]
                current_sc, current_k = _init_sc_k(prob, current_roster)

    write_json(out_path, roster_to_json(prob, best_roster))


if __name__ == "__main__":
    main()
