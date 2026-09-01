"""Phase 2: bounded A*-style repair from greedy seeds.

h = weighted violation count (inadmissible). f = g + w*h, g = edit depth.
Goal: h == 0 (all hard constraints). Returns None if budget exhausted.
"""

import heapq
import time

from initialisation import A, B, E, M, R, WORK_COST


# Heuristic term weights: cover/surgical B dominate, then transitions/load/streaks.
W_COVER = 6
W_SURG = 10
W_TRANS = 4
W_STREAK = 3
W_LOAD = 5
W_G_B = 10


class _Caches:
    """Incremental violation stats; h recomputed on each _apply."""

    __slots__ = ("cm", "ca", "ce", "cb", "load", "trans", "streak", "h")

    def __init__(self, cm, ca, ce, cb, load, trans, streak, h):
        self.cm = cm
        self.ca = ca
        self.ce = ce
        self.cb = cb
        self.load = load
        self.trans = trans
        self.streak = streak
        self.h = h


def _trans_bad(prev, nxt):
    """True if (prev, nxt) violates H2, H3, or H6."""
    if prev == B and nxt != R and nxt != E:
        return True
    if (prev == M or prev == B) and (nxt == M or nxt == B):
        return True
    if prev == E and (nxt == M or nxt == B):
        return True
    return False


def _cover_pen(prob, d, cm, ca, ce, cb):
    """H4 + H7 penalty for day d: |M-cover| + |A-cover| + |E-cover| + B rules."""
    p = W_COVER * (
        abs(cm[d] + cb[d] - prob.m)
        + abs(ca[d] + cb[d] - prob.a)
        + abs(ce[d] - prob.e)
    )
    if prob.is_surg_day[d]:
        if cb[d] == 0:
            p += W_SURG
    elif cb[d]:
        p += W_G_B
    return p


def _build_caches(prob, roster):
    """Full scan: daily counts, per-nurse load, transition/streak violations, h."""
    N, D = prob.N, prob.D
    cm = [0] * D
    ca = [0] * D
    ce = [0] * D
    cb = [0] * D
    load = [0] * N
    trans = 0
    streak = 0

    for n in range(N):
        base = n * D
        ld = 0
        for d in range(D):
            s = roster[base + d]
            if s == M:
                cm[d] += 1
            elif s == A:
                ca[d] += 1
            elif s == E:
                ce[d] += 1
            elif s == B:
                cb[d] += 1
            ld += WORK_COST[s]
            if d > 0 and _trans_bad(roster[base + d - 1], s):
                trans += 1
        load[n] = ld
        if D >= 6:
            for start in range(D - 5):
                if all(roster[base + start + k] != R for k in range(6)):
                    streak += 1

    h = W_TRANS * trans + W_STREAK * streak
    for n in range(N):
        extra = load[n] - prob.K
        if extra > 0:
            h += W_LOAD * extra
    for d in range(D):
        h += _cover_pen(prob, d, cm, ca, ce, cb)
    return _Caches(cm, ca, ce, cb, load, trans, streak, h)


def _legal_value(prob, n, d, s):
    """Static legality: leave => R only; B => surgical nurse on S-day."""
    if prob.on_leave[n * prob.D + d]:
        return s == R
    if s == B:
        return n < prob.Ns and prob.is_surg_day[d]
    return True


def _windows_of(D, d):
    """All 6-day windows that include day d (for H5 incremental update)."""
    if D < 6:
        return range(0)
    return range(max(0, d - 5), min(d, D - 6) + 1)


def _apply(prob, roster, caches, n, d, new):
    """Mutate roster and caches in-place for one cell change; returns old shift.

    Delta-updates cover, load (H8), transitions (H2/H3/H6), streaks (H5), and h.
    """
    D = prob.D
    i = n * D + d
    old = roster[i]
    if old == new:
        return old

    cm, ca, ce, cb = caches.cm, caches.ca, caches.ce, caches.cb
    h = caches.h
    h -= _cover_pen(prob, d, cm, ca, ce, cb)

    if old == M:
        cm[d] -= 1
    elif old == A:
        ca[d] -= 1
    elif old == E:
        ce[d] -= 1
    elif old == B:
        cb[d] -= 1
    if new == M:
        cm[d] += 1
    elif new == A:
        ca[d] += 1
    elif new == E:
        ce[d] += 1
    elif new == B:
        cb[d] += 1
    h += _cover_pen(prob, d, cm, ca, ce, cb)

    extra_old = caches.load[n] - prob.K
    caches.load[n] += WORK_COST[new] - WORK_COST[old]
    extra_new = caches.load[n] - prob.K
    if extra_old > 0:
        h -= W_LOAD * extra_old
    if extra_new > 0:
        h += W_LOAD * extra_new

    if d > 0:
        prev = roster[i - 1]
        if _trans_bad(prev, old):
            caches.trans -= 1
            h -= W_TRANS
        if _trans_bad(prev, new):
            caches.trans += 1
            h += W_TRANS
    if d + 1 < D:
        nxt = roster[i + 1]
        if _trans_bad(old, nxt):
            caches.trans -= 1
            h -= W_TRANS
        if _trans_bad(new, nxt):
            caches.trans += 1
            h += W_TRANS

    if D >= 6:
        base = n * D
        for start in _windows_of(D, d):
            was_bad = True
            for k in range(6):
                if roster[base + start + k] == R:
                    was_bad = False
                    break
            roster[i] = new
            now_bad = True
            for k in range(6):
                if roster[base + start + k] == R:
                    now_bad = False
                    break
            roster[i] = old
            if was_bad and not now_bad:
                caches.streak -= 1
                h -= W_STREAK
            elif now_bad and not was_bad:
                caches.streak += 1
                h += W_STREAK

    roster[i] = new
    caches.h = h
    return old


def _clone_caches(c):
    """Shallow copy of mutable cache arrays for branching."""
    return _Caches(
        c.cm[:], c.ca[:], c.ce[:], c.cb[:],
        c.load[:], c.trans, c.streak, c.h,
    )


def _focus_days(prob, roster, caches):
    """Days to repair first: worst cover, then bad transitions, then H5 windows."""
    days = []
    seen = set()

    scored = []
    for d in range(prob.D):
        scored.append((_cover_pen(prob, d, caches.cm, caches.ca, caches.ce, caches.cb), d))
    scored.sort(reverse=True)
    for p, d in scored:
        if p > 0 and d not in seen:
            days.append(d)
            seen.add(d)
        if len(days) >= 3:
            break

    D = prob.D
    for n in range(prob.N):
        base = n * D
        for d in range(D - 1):
            if _trans_bad(roster[base + d], roster[base + d + 1]):
                if d not in seen:
                    days.append(d)
                    seen.add(d)
                if d + 1 not in seen:
                    days.append(d + 1)
                    seen.add(d + 1)
                if len(days) >= 6:
                    return days
        if D >= 6:
            for start in range(D - 5):
                bad = True
                for k in range(6):
                    if roster[base + start + k] == R:
                        bad = False
                        break
                if bad:
                    for d in range(start, start + 6):
                        if d not in seen:
                            days.append(d)
                            seen.add(d)
                    if len(days) >= 6:
                        return days
    return days or [0]


def _wanted_shifts(prob, caches, d):
    """Shift types likely to reduce cover penalty on day d (deficits first, R if surplus)."""
    need_m = prob.m - (caches.cm[d] + caches.cb[d])
    need_a = prob.a - (caches.ca[d] + caches.cb[d])
    need_e = prob.e - caches.ce[d]
    wanted = []
    if need_m > 0:
        wanted.append(M)
    if need_a > 0:
        wanted.append(A)
    if need_e > 0:
        wanted.append(E)
    if prob.is_surg_day[d] and caches.cb[d] == 0:
        wanted.append(B)
    if need_m < 0 or need_a < 0 or need_e < 0:
        wanted.append(R)
    if not wanted:
        wanted.extend((R, M, A, E))
        if prob.is_surg_day[d]:
            wanted.append(B)
    return wanted, need_m, need_a, need_e


def _priority_nurses(prob, roster, d, need_m, need_a, need_e):
    """Nurse order for move generation: surplus workers, then rest, then others."""
    D = prob.D
    rest = []
    surplus = []
    other = []
    for n in range(prob.N):
        s = roster[n * D + d]
        if s == R:
            rest.append(n)
        elif (need_m < 0 and (s == M or s == B)) or \
             (need_a < 0 and (s == A or s == B)) or \
             (need_e < 0 and s == E) or \
             ((not prob.is_surg_day[d]) and s == B):
            surplus.append(n)
        else:
            other.append(n)
    return surplus + rest[:12] + other[:8]


def _collect_moves(prob, roster, caches, max_neighbors):
    """Probe edits on focus days; keep top max_neighbors by lowest resulting h.

    Move types: set (n,d,s) or same-day swap. Evaluated via trial _apply + undo.
    """
    best = []
    seen = set()
    days = _focus_days(prob, roster, caches)

    def consider_set(n, d, s):
        if not _legal_value(prob, n, d, s):
            return
        i = n * prob.D + d
        if roster[i] == s:
            return
        key = (0, n, d, s)
        if key in seen:
            return
        seen.add(key)
        old = _apply(prob, roster, caches, n, d, s)
        h = caches.h
        _apply(prob, roster, caches, n, d, old)
        if len(best) < max_neighbors:
            heapq.heappush(best, (-h, key, (h, n, d, s)))
        elif h < -best[0][0]:
            heapq.heapreplace(best, (-h, key, (h, n, d, s)))

    def consider_swap(n1, n2, d):
        if n1 == n2:
            return
        D = prob.D
        s1 = roster[n1 * D + d]
        s2 = roster[n2 * D + d]
        if s1 == s2:
            return
        if not _legal_value(prob, n1, d, s2) or not _legal_value(prob, n2, d, s1):
            return
        a, b = (n1, n2) if n1 < n2 else (n2, n1)
        key = (1, a, b, d)
        if key in seen:
            return
        seen.add(key)
        _apply(prob, roster, caches, n1, d, s2)
        _apply(prob, roster, caches, n2, d, s1)
        h = caches.h
        _apply(prob, roster, caches, n1, d, s1)
        _apply(prob, roster, caches, n2, d, s2)
        item = (h, "swap", n1, n2, d)
        if len(best) < max_neighbors:
            heapq.heappush(best, (-h, key, item))
        elif h < -best[0][0]:
            heapq.heapreplace(best, (-h, key, item))

    for d in days:
        wanted, need_m, need_a, need_e = _wanted_shifts(prob, caches, d)
        nurses = _priority_nurses(prob, roster, d, need_m, need_a, need_e)
        for n in nurses:
            cur = roster[n * prob.D + d]
            for s in wanted:
                if s != cur:
                    consider_set(n, d, s)
            if cur != R:
                consider_set(n, d, R)
        rest = [n for n in nurses if roster[n * prob.D + d] == R][:6]
        surplus = [n for n in nurses if roster[n * prob.D + d] != R][:6]
        for n1 in surplus:
            for n2 in rest:
                consider_swap(n1, n2, d)

    for n in range(prob.N):
        if caches.load[n] <= prob.K:
            continue
        base = n * prob.D
        for d in range(prob.D):
            if roster[base + d] != R:
                consider_set(n, d, R)

    best.sort(key=lambda t: -t[0])
    return [t[2] for t in best]


def _materialize(prob, roster, caches, move):
    """Clone roster+caches and apply one move permanently (search branch)."""
    nroster = bytearray(roster)
    ncaches = _clone_caches(caches)
    if move[1] == "swap":
        _, _, n1, n2, d = move
        s1 = nroster[n1 * prob.D + d]
        s2 = nroster[n2 * prob.D + d]
        _apply(prob, nroster, ncaches, n1, d, s2)
        _apply(prob, nroster, ncaches, n2, d, s1)
    else:
        h, n, d, s = move
        _apply(prob, nroster, ncaches, n, d, s)
    return nroster, ncaches


def _greedy_descent(prob, roster, deadline, steps):
    """Hill-climb: repeatedly take lowest-h improving move until stuck or h==0."""
    caches = _build_caches(prob, roster)
    if caches.h == 0:
        return roster, caches
    for _ in range(steps):
        if time.time() >= deadline or caches.h == 0:
            break
        moves = _collect_moves(prob, roster, caches, 12)
        if not moves:
            break
        improved = False
        for move in moves:
            nroster, ncaches = _materialize(prob, roster, caches, move)
            if ncaches.h < caches.h:
                roster, caches = nroster, ncaches
                improved = True
                break
        if not improved:
            break
    return roster, caches


def is_feasible(prob, roster):
    """True iff h == 0 (all weighted violations cleared)."""
    return _build_caches(prob, roster).h == 0


def repair(prob, seeds, params, deadline):
    """Main entry: greedy descent on each seed, then best-first search.

    f = g_weight*g + h. Visited keyed by roster bytes; heap trimmed at heap_cap.
    Returns first h==0 roster, else best feasible found, else None.
    """
    max_expansions = params["max_expansions"]
    max_neighbors = params["max_neighbors"]
    max_visited = params["max_visited"]
    heap_cap = params["heap_cap"]
    g_weight = params["g_weight"]

    heap = []
    visited = {}
    seq = 0
    best_h = 10 ** 9
    best_roster = seeds[0] if seeds else None

    for seed in seeds:
        roster, caches = _greedy_descent(prob, seed, deadline, steps=80)
        if caches.h == 0:
            return roster
        if caches.h < best_h:
            best_h = caches.h
            best_roster = roster
        key = bytes(roster)
        if key in visited:
            continue
        visited[key] = 0
        heapq.heappush(heap, (caches.h, seq, 0, roster, caches))
        seq += 1

    expansions = 0
    while heap and expansions < max_expansions:
        if time.time() >= deadline:
            break
        _, _, g, roster, caches = heapq.heappop(heap)
        if caches.h == 0:
            return roster
        if caches.h < best_h:
            best_h = caches.h
            best_roster = roster

        expansions += 1
        moves = _collect_moves(prob, roster, caches, max_neighbors)
        for move in moves:
            if time.time() >= deadline:
                break
            nroster, ncaches = _materialize(prob, roster, caches, move)
            if ncaches.h == 0:
                return nroster
            nkey = bytes(nroster)
            ng = g + 1
            prev = visited.get(nkey)
            if prev is not None and prev <= ng:
                continue
            if len(visited) >= max_visited:
                continue
            visited[nkey] = ng
            seq += 1
            heapq.heappush(heap, (g_weight * ng + ncaches.h, seq, ng, nroster, ncaches))
            if len(heap) > heap_cap:
                heap = heapq.nsmallest(heap_cap // 2, heap)
                heapq.heapify(heap)

    if best_roster is not None and is_feasible(prob, best_roster):
        return best_roster
    return None
