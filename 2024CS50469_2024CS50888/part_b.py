"""
Nurse Rostering — Part B.

Hard constraints via part_a.search, then minimise

    C = Σ_i [ 3(M_i² + A_i² + E_i²) − (M_i + A_i + E_i)² ]

B counts toward both M and A. CLI:

    python part_b.py <input_csv> <output_json>
"""

# ##############################################################################
# 1. LOGISTICS
# ##############################################################################
# Imports, reuse of part_a I/O / Problem, then the shift-increment table.
# Cost identity: 3(M²+A²+E²)-(M+A+E)² = (M-A)²+(A-E)²+(M-E)².

import random
import sys
import time

import part_a

Problem         = part_a.Problem
SHIFT_COST      = part_a.SHIFT_COST
write_json      = part_a.write_json
parse_input     = part_a.parse_input
_valid_instance = part_a._valid_instance
roster_to_json  = part_a.roster_to_json

_SHIFT_INC = {
    "M": (1, 0, 0),
    "A": (0, 1, 0),
    "E": (0, 0, 1),
    "B": (1, 1, 0),
    "R": (0, 0, 0),
}

_BALANCED_COST = 2   # (k+1,k,k) costs 2; treat as well-balanced
STALL_LIMIT    = 200


# ##############################################################################
# 2. SOFT COST
# ##############################################################################

def _nurse_cost(M, A, E):
    tot = M + A + E
    return 3 * (M * M + A * A + E * E) - tot * tot


def _total_cost(sc, N):
    return sum(_nurse_cost(sc[i][0], sc[i][1], sc[i][2]) for i in range(N))


def _init_sc_k(prob, roster):
    """Per-nurse (M,A,E) counts and K usage from a complete roster."""
    N, D = prob.N, prob.D
    sc = [[0, 0, 0] for _ in range(N)]
    k_used = [0] * N
    for i in range(N):
        for d in range(D):
            s = roster[i][d]
            if s != "R":
                k_used[i] += SHIFT_COST[s]
                inc = _SHIFT_INC[s]
                sc[i][0] += inc[0]
                sc[i][1] += inc[1]
                sc[i][2] += inc[2]
    return sc, k_used


# ##############################################################################
# 3. SWAP HARD-CONSTRAINTS
# ##############################################################################
# Same-day pairwise swap. Coverage (H4/H7) is invariant: labels just move.
# Check H1 (B surgical), H9 (leave stays R), H8 (K), H5 (R→work), H2/H3/H6
# on the two neighbouring days.

def _valid_transition(prev, curr, nxt):
    """True iff (prev→curr→nxt) satisfies H2, H3, H6."""
    if curr in ("M", "B"):
        if prev in ("M", "B") or prev == "E": return False  # H2, H3
        if nxt in ("M", "B"):                 return False  # H2 forward
    if curr in ("M", "A") and prev == "B":     return False  # H6 backward
    if curr == "B" and nxt not in ("R", "E"):  return False  # H6 forward
    if curr == "E" and nxt in ("M", "B"):      return False  # H3 forward
    return True


def _h5_ok_after_work(roster, i, d, D):
    """H5 for nurse i on day d when that day flips from R to work."""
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

    # Leave days must stay R
    if prob.is_leave[i][d] or prob.is_leave[j][d]: return False

    # K budget — changes only when B and non-B are swapped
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


def _swap_delta(i, j, X, Y, sc):
    """Cost change (can be negative) from swapping X (nurse i) ↔ Y (nurse j)."""
    Mi, Ai, Ei = sc[i]
    Mj, Aj, Ej = sc[j]
    before = _nurse_cost(Mi, Ai, Ei) + _nurse_cost(Mj, Aj, Ej)

    dX, dY = _SHIFT_INC[X], _SHIFT_INC[Y]
    Mi2, Ai2, Ei2 = (Mi - dX[0] + dY[0], Ai - dX[1] + dY[1], Ei - dX[2] + dY[2])
    Mj2, Aj2, Ej2 = (Mj - dY[0] + dX[0], Aj - dY[1] + dX[1], Ej - dY[2] + dX[2])

    return _nurse_cost(Mi2, Ai2, Ei2) + _nurse_cost(Mj2, Aj2, Ej2) - before


def _apply_swap(i, j, d, X, Y, roster, sc, k_used):
    """Apply the swap and update sc and k_used in place."""
    roster[i][d] = Y
    roster[j][d] = X

    dX, dY = _SHIFT_INC[X], _SHIFT_INC[Y]
    for k in range(3):
        sc[i][k] += dY[k] - dX[k]
        sc[j][k] += dX[k] - dY[k]
    dK = SHIFT_COST.get(Y, 0) - SHIFT_COST.get(X, 0)
    k_used[i] += dK
    k_used[j] -= dK


# ##############################################################################
# 4. DAY / PAIR HEURISTICS
# ##############################################################################
# Rank days by how much they reinforce current M/A/E surplus, plus leftover
# discretionary rest. Pair opposite-imbalance nurses first, then
# imbalanced × well-balanced.

def _imbalance(sc_i):
    M, A, E = sc_i
    mu = (M + A + E) / 3.0
    return (M - mu, A - mu, E - mu)


def _surplus_deficit(sc_i):
    """Shift-type indices (0=M, 1=A, 2=E) tied for max / min count."""
    counts = sc_i
    mx, mn = max(counts), min(counts)
    if mx == mn:
        return (), ()
    return (
        tuple(k for k in range(3) if counts[k] == mx),
        tuple(k for k in range(3) if counts[k] == mn),
    )


def _day_contrib(roster, sc, N, d):
    """How much day d reinforces existing M/A/E surplus (inner product)."""
    total = 0.0
    for i in range(N):
        inc = _SHIFT_INC[roster[i][d]]
        if inc == (0, 0, 0):
            continue
        imb = _imbalance(sc[i])
        total += imb[0] * inc[0] + imb[1] * inc[1] + imb[2] * inc[2]
    return total


def _extra_rest(prob, roster, d):
    """Rests on day d that are not forced by the leave chart."""
    n = 0
    for i in range(prob.N):
        if roster[i][d] == "R" and not prob.is_leave[i][d]:
            n += 1
    return n


def _rank_days(prob, roster, sc):
    """Return (ordered_days, scores).

    Day contribution is how much that day's shifts reinforce each nurse's
    current M/A/E surplus. The threshold is the mean contribution; score is
    (contrib − mean) + discretionary rests (R not required by the leave chart).
    Days with score > 0 are above-threshold.
    """
    N, D = prob.N, prob.D
    contrib = [_day_contrib(roster, sc, N, d) for d in range(D)]
    extra = [_extra_rest(prob, roster, d) for d in range(D)]
    mean = sum(contrib) / D if D else 0.0
    scores = [contrib[d] - mean + extra[d] for d in range(D)]
    ordered = sorted(range(D), key=lambda d: scores[d], reverse=True)
    return ordered, scores


def _greedy_pairs(sc, N):
    """Candidate (i, j) pairs, i < j.

    1. Opposite imbalance: surplus of one is the deficit of the other.
    2. One imbalanced nurse and one well-balanced nurse (cost <= 2).
    """
    costs = [_nurse_cost(sc[i][0], sc[i][1], sc[i][2]) for i in range(N)]
    balanced = []
    imbalanced = []
    sur_def = [None] * N
    for i in range(N):
        if costs[i] <= _BALANCED_COST:
            balanced.append(i)
        else:
            imbalanced.append(i)
            sur_def[i] = _surplus_deficit(sc[i])

    imbalanced.sort(key=lambda i: costs[i], reverse=True)
    pairs = []
    seen = set()

    def add(i, j):
        key = (i, j) if i < j else (j, i)
        if key not in seen:
            seen.add(key)
            pairs.append(key)

    for a_idx, i in enumerate(imbalanced):
        sur_i, def_i = sur_def[i]
        if not sur_i:
            continue
        for j in imbalanced[a_idx + 1:]:
            sur_j, def_j = sur_def[j]
            if not sur_j:
                continue
            if any(s in def_j for s in sur_i) and any(s in def_i for s in sur_j):
                add(i, j)

    for i in imbalanced:
        for j in balanced:
            add(i, j)

    return pairs


def _try_pairs(prob, roster, sc, k_used, d, pairs, deadline):
    """Apply every improving feasible swap in `pairs` on day d. Return True if any."""
    improved = False
    for i, j in pairs:
        if time.time() > deadline:
            break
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
    return improved


# ##############################################################################
# 5. LOCAL SEARCH + ILS
# ##############################################################################
# Greedy day/pair sweep first. On stall: leftover days, then leftover pairs.
# ILS: random feasible swaps, re-descend, keep best. Restart from incumbent
# if a round does not improve. Cost 0 is a global min — stop.

def local_search(prob, roster, deadline):
    """First-improving local search via ranked days and greedy nurse pairs.

    Greedy sweep first (better scores early). If that local-opts out and time
    remains, exhaust all same-day pairs so nothing is left on the table.
    Returns (roster, sc).
    """
    N, D = prob.N, prob.D
    sc, k_used = _init_sc_k(prob, roster)

    improved = True
    while improved and time.time() < deadline:
        improved = False
        days, scores = _rank_days(prob, roster, sc)
        hot = [d for d in days if scores[d] > 0]
        if not hot:
            hot = days
        hot_set = set(hot)
        pairs = _greedy_pairs(sc, N)
        for d in hot:
            if time.time() > deadline:
                break
            if _try_pairs(prob, roster, sc, k_used, d, pairs, deadline):
                improved = True
                pairs = _greedy_pairs(sc, N)

        if improved:
            continue

        if time.time() >= deadline:
            break
        cold = [d for d in days if d not in hot_set]
        for d in cold:
            if time.time() > deadline:
                break
            if _try_pairs(prob, roster, sc, k_used, d, pairs, deadline):
                improved = True
        if improved:
            continue

        greedy_set = set(pairs)
        full = [(i, j) for i in range(N - 1) for j in range(i + 1, N)
                if (i, j) not in greedy_set]
        if not full:
            break
        for d in days:
            if time.time() > deadline:
                break
            if _try_pairs(prob, roster, sc, k_used, d, full, deadline):
                improved = True

    return roster, sc


def _perturb(prob, roster, sc, k_used, n_moves):
    """Perform n_moves random feasible swaps regardless of cost."""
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


# ##############################################################################
# 6. THE SEARCH BEGINS
# ##############################################################################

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

    if best_cost > 0 and time.time() < deadline - 0.15:
        current_roster = [row[:] for row in best_roster]
        current_sc, current_k = _init_sc_k(prob, current_roster)
        perturb_size = max(3, (N * D) // 50)
        stall = 0

        while best_cost > 0 and stall < STALL_LIMIT and time.time() < deadline - 0.05:
            _perturb(prob, current_roster, current_sc, current_k, perturb_size)
            current_roster, current_sc = local_search(prob, current_roster, deadline)
            _, current_k = _init_sc_k(prob, current_roster)

            cost = _total_cost(current_sc, N)
            if cost < best_cost:
                best_cost = cost
                best_roster = [row[:] for row in current_roster]
                stall = 0
            else:
                stall += 1
                current_roster = [row[:] for row in best_roster]
                current_sc, current_k = _init_sc_k(prob, current_roster)

    write_json(out_path, roster_to_json(prob, best_roster))


if __name__ == "__main__":
    main()
