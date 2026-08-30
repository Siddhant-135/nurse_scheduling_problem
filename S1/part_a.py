import csv
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from correction import is_feasible, repair
from initialisation import Problem, initialize_seeds, roster_to_json


def parse_input(input_csv):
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


def choose_params(N, D, T):
    cells = N * D
    if cells <= 80:
        return {
            "n_seeds": 8,
            "max_expansions": 4000,
            "max_neighbors": 40,
            "max_visited": 20000,
            "heap_cap": 4000,
            "g_weight": 1,
        }
    if cells <= 250:
        return {
            "n_seeds": 6,
            "max_expansions": 2500,
            "max_neighbors": 28,
            "max_visited": 12000,
            "heap_cap": 2500,
            "g_weight": 1,
        }
    return {
        "n_seeds": 4,
        "max_expansions": 1500,
        "max_neighbors": 20,
        "max_visited": 8000,
        "heap_cap": 1600,
        "g_weight": 2,
    }


def solve(prob, params, deadline):
    seeds = initialize_seeds(prob, n_seeds=params["n_seeds"])
    if not seeds:
        return None
    for seed in seeds:
        if is_feasible(prob, seed):
            return seed
    return repair(prob, seeds, params, deadline)


def write_json(path, obj):
    with open(path, "w") as f:
        json.dump(obj, f, separators=(",", ":"))


def main():
    if len(sys.argv) != 3:
        return
    out_path = sys.argv[2]
    try:
        N, D, Ns, Ng, m, a, e, T, days, K, leaves = parse_input(sys.argv[1])
    except (OSError, ValueError, KeyError, StopIteration):
        write_json(out_path, {})
        return

    if not _valid_instance(N, D, Ns, Ng, m, a, e, days, leaves):
        write_json(out_path, {})
        return

    start = time.time()
    # leave a small buffer to serialize
    budget = T if T > 0 else 20.0
    deadline = start + max(0.05, budget * 0.95)

    prob = Problem(N, D, Ns, Ng, m, a, e, T, days, K, leaves)
    params = choose_params(N, D, T)
    roster = solve(prob, params, deadline)
    if roster is None or not is_feasible(prob, roster):
        write_json(out_path, {})
        return
    write_json(out_path, roster_to_json(prob, roster))


if __name__ == "__main__":
    main()
