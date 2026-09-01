"""Phase 1: greedy multi-seed roster construction.

Enforces local transition laws (H1–H3, H6, H9, B-only-surgical) during fill.
Defers exact cover (H4), 6-day rest (H5), and K cap (H8) to correction.py.
"""

# Shift codes for compact bytearray roster (index = nurse*D + day).
R, M, A, E, B = 0, 1, 2, 3, 4
SHIFT_CHARS = "RMAEB"
CHAR_TO_CODE = {c: i for i, c in enumerate(SHIFT_CHARS)}
WORK_COST = (0, 1, 1, 1, 2)  # B counts as 2 toward K (H8).
MORNING = (False, True, False, False, True)  # M and B contribute to morning cover.


class Problem:
    """Parsed instance: dimensions, quotas, day types, leave mask."""

    __slots__ = (
        "N", "D", "Ns", "Ng", "m", "a", "e", "T", "days", "K",
        "is_surg_day", "on_leave", "size",
    )

    def __init__(self, N, D, Ns, Ng, m, a, e, T, days, K, leaves):
        self.N = N
        self.D = D
        self.Ns = Ns
        self.Ng = Ng
        self.m = m
        self.a = a
        self.e = e
        self.T = T
        self.days = days
        self.K = K
        self.size = N * D
        self.is_surg_day = [ch == "S" for ch in days]
        # Flat leave bitmap: 1 => must stay R (H9).
        self.on_leave = bytearray(self.size)
        if leaves:
            lim = min(len(leaves), self.size)
            for i in range(lim):
                if leaves[i] == "L":
                    self.on_leave[i] = 1

    def idx(self, n, d):
        """Linear index into flat roster."""
        return n * self.D + d


def roster_to_json(prob, roster):
    """Export bytearray roster to assignment JSON keys N{n}_{d}."""
    out = {}
    D = prob.D
    for n in range(prob.N):
        base = n * D
        for d in range(D):
            out["N%d_%d" % (n, d)] = SHIFT_CHARS[roster[base + d]]
    return out


def _ok_follow(prev, nxt):
    """Check H2/H3/H6 successor legality for a single (prev, nxt) pair."""
    if prev == B:
        return nxt == R or nxt == E
    if prev == M:
        return nxt != M and nxt != B
    if prev == E:
        return nxt != M and nxt != B
    return True


def _can_place(prob, roster, n, d, s):
    """True if s at (n,d) respects leave, B eligibility, and adjacent transitions."""
    i = n * prob.D + d
    if prob.on_leave[i] and s != R:
        return False
    if s == B:
        if n >= prob.Ns or not prob.is_surg_day[d]:
            return False
    if d > 0 and not _ok_follow(roster[i - 1], s):
        return False
    if d + 1 < prob.D and not _ok_follow(s, roster[i + 1]):
        return False
    return True


def _place(roster, n, d, D, s):
    """Write shift s into flat roster."""
    roster[n * D + d] = s


def _get(roster, n, d, D):
    """Read shift at (n,d)."""
    return roster[n * D + d]


def _ordered_nurses(N, offset):
    """Cyclic nurse order; offset varies per day/seed for diversity."""
    return [(offset + k) % N for k in range(N)]


def _init_one(prob, offset, fill_order):
    """Build one greedy roster.

    Per day: (1) place B on S-days, (2) E next day for those nurses,
    (3) fill M then A/E in fill_order until quotas exhausted or no legal slot.
    May leave H4/H5/H8 violations.
    """
    N, D = prob.N, prob.D
    roster = bytearray(prob.size)  # all R; leaves already satisfied (H9).

    for d in range(D):
        nurses = _ordered_nurses(N, offset + d)

        # H7: at least one B on surgical days when cover allows.
        b_target = 0
        if prob.is_surg_day[d] and min(prob.m, prob.a) >= 1:
            b_target = 1

        placed_b = []
        if b_target:
            for n in nurses:
                if n >= prob.Ns:
                    continue
                if _get(roster, n, d, D) != R:
                    continue
                if not _can_place(prob, roster, n, d, B):
                    continue
                _place(roster, n, d, D, B)
                placed_b.append(n)
                if len(placed_b) >= b_target:
                    break

        # H6-friendly: E on day after B when legal (B -> R|E only).
        if d + 1 < D:
            for n in placed_b:
                if _get(roster, n, d + 1, D) != R:
                    continue
                if _can_place(prob, roster, n, d + 1, E):
                    _place(roster, n, d + 1, D, E)

        # Count partial daily cover (B counts toward M and A).
        cov_m = 0
        cov_a = 0
        cov_e = 0
        for n in range(N):
            s = _get(roster, n, d, D)
            if s == M or s == B:
                cov_m += 1
            if s == A or s == B:
                cov_a += 1
            if s == E:
                cov_e += 1

        need = {M: max(0, prob.m - cov_m), A: max(0, prob.a - cov_a), E: max(0, prob.e - cov_e)}

        def fill(shift):
            """Assign shift to next legal resting nurse until deficit cleared."""
            left = need[shift]
            if left <= 0:
                return
            for n in nurses:
                if left <= 0:
                    return
                if _get(roster, n, d, D) != R:
                    continue
                if not _can_place(prob, roster, n, d, shift):
                    continue
                _place(roster, n, d, D, shift)
                left -= 1
            need[shift] = left

        if M in fill_order:
            fill(M)
        for shift in fill_order:
            if shift != M:
                fill(shift)

    return roster


def _cheap_h(prob, roster):
    """Seed-ranking heuristic (not used in search).

    Sum of |cover error| per day + H7/H7' penalties + streak/load overruns.
    Lower = closer to feasible; picks best seeds for correction.
    """
    N, D = prob.N, prob.D
    score = 0
    for d in range(D):
        cm = ca = ce = cb = 0
        for n in range(N):
            s = roster[n * D + d]
            if s == M:
                cm += 1
            elif s == A:
                ca += 1
            elif s == E:
                ce += 1
            elif s == B:
                cb += 1
        score += abs(cm + cb - prob.m)
        score += abs(ca + cb - prob.a)
        score += abs(ce - prob.e)
        if prob.is_surg_day[d] and cb == 0:
            score += 8
        if (not prob.is_surg_day[d]) and cb:
            score += 8

    if D >= 6:
        for n in range(N):
            base = n * D
            run = 0
            for d in range(D):
                if roster[base + d] != R:
                    run += 1
                    if run >= 6:
                        score += 3
                else:
                    run = 0

    for n in range(N):
        load = 0
        base = n * D
        for d in range(D):
            load += WORK_COST[roster[base + d]]
        if load > prob.K:
            score += load - prob.K
    return score


def initialize_seeds(prob, n_seeds=6):
    """Generate n_seeds diverse greedy rosters ranked by _cheap_h.

    Varies cyclic offset and M/A/E fill order; deduplicates by roster bytes.
    """
    orders = (
        (M, A, E),
        (M, E, A),
        (A, M, E),
        (E, M, A),
        (A, E, M),
        (E, A, M),
    )
    seen = set()
    ranked = []
    seed_i = 0
    max_try = max(n_seeds * 3, 6)
    while seed_i < max_try and len(ranked) < n_seeds * 2:
        offset = seed_i
        order = orders[seed_i % len(orders)]
        roster = _init_one(prob, offset, order)
        key = bytes(roster)
        seed_i += 1
        if key in seen:
            continue
        seen.add(key)
        ranked.append((_cheap_h(prob, roster), roster))
    ranked.sort(key=lambda x: x[0])
    return [r for _, r in ranked[:n_seeds]]
