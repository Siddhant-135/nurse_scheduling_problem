# Nurse Scheduling Problem

Solving the nurse rostering problem as a constraint satisfaction problem (CSP), built for COL333 (Introduction to AI) at IIT Delhi. The repo keeps every attempt we made, from a heuristic repair search to the final day-by-day CSP solver with local search on top, together with the checker harness we used to test them.

**Final solution: [`SP6/`](SP6/)**. Its `part_a.py` and `part_b.py` are byte-identical to the files we submitted.

## The problem

A hospital needs a roster for **N nurses over D days**. Each day is either a surgical day (`S`) or a general day (`G`). There are **N_s surgical nurses**, who can work in surgery or in general care, and **N_g general nurses**, who only do general care.

Every nurse gets exactly one label per day:

| Label | Meaning |
|-------|---------|
| `M`, `A`, `E` | Morning, afternoon, evening shift |
| `B` | Surgery shift. It covers the morning and afternoon slots, is only for surgical nurses, and can only be used on surgical days |
| `R` | Rest |

Every day the hospital needs exactly **m** morning, **a** afternoon and **e** evening nurses. A nurse on `B` counts toward both the morning and the afternoon requirement.

**Part A (feasibility).** Find any roster that meets all the hard constraints, or report that none exists (write `{}`):

- Each nurse gets one valid label per day, and only surgical nurses can take `B`.
- No nurse works two morning shifts (`M` or `B`) in a row, and no nurse works a morning shift the day after an evening shift.
- Daily coverage is exact. On general days nobody is on `B`.
- No nurse works more than five days in a row, so every window of six days has a rest day (this only applies when D > 5).
- After a `B` day, a nurse can only be on `R` or `E` the next day.
- Every surgical day has at least one surgical nurse on `B`.
- Each nurse works at most **K** shifts over the roster, and a `B` day counts as two.
- Nurses rest on their pre-approved leave days.

**Part B (optimisation).** The roster must still meet every hard constraint, and it should also minimise a soft cost that penalises each nurse whose morning, afternoon and evening counts are unbalanced:

```
C = Σ_i [ 3(M_i² + A_i² + E_i²) − (M_i + A_i + E_i)² ]
```

Here a `B` day adds one to both M_i and A_i. C is 0 only when every nurse's three counts are equal.

**Input / output.** Each solver is run as `python part_a.py <input.csv> <output.json>` (or `part_b.py`). The input is one CSV row with `N,D,N_s,N_g,m,a,e,T,days,K,leaves`, where `T` is the time budget in seconds. The output is a JSON object mapping `"N{i}_{j}"` (nurse i, day j) to a label, or `{}` if no roster is found. The assignment allowed only the Python standard library and no multiprocessing.

## How the approaches evolved

The folders are snapshots of successive attempts. The **S** folders mostly hold Part A work and the **P** folders mostly hold Part B work. Two naming quirks are worth knowing: the folder READMEs in `P2`–`P5` reuse the "S2"/"S3" titles, and a `P6` folder was later renamed `SP6`.

| Folder | Approach | What we learned / recorded result |
|--------|----------|-----------------------------------|
| `S1/` | Builds greedy heuristic seeds (`initialisation.py`), then runs an A\*-style repair search (`correction.py`) that scores states by a weighted count of constraint violations. | Recorded checker run: **900/1030** Part A tests (suites 001–003) in ~461 s. The next attempt, `P1`, builds rosters constructively instead of repairing them. |
| `P1/` | Day-by-day CSP. A shift automaton encodes which labels a nurse may take next. Each day is solved as a bipartite matching (min-cost max-flow) between nurses and shift slots, and an outer DFS backtracks across days with undo deltas and a failure memo. Design: [`docs/part-a-design.md`](docs/part-a-design.md). | `P1/notes.txt` records **1030/1030** in ~30 s. Key fixes: load-balance nurses by remaining K budget, try several matchings per number of `B` nurses, and include the surgical/general flag in the memo key. |
| `S2/` | Keeps P1's outer day DFS, but replaces the inner max-flow with a swap-based CSP search over each day's exact multiset of labels. It uses MRV/LCV ordering and forward checking. | **1034/1036** Part A tests. The two failures were `suite_001/test615` and `suite_004/test1`. |
| `P2/` | First Part B attempt. P1's `part_a.py` plus a cost-aware search followed by swap post-processing. | Its joint run over both parts passed 1893/2072. |
| `S3/` | Keeps P1's outer DFS. For each day it first tries two heuristic matchings, and if those fail it enumerates every distinct nurse-to-label assignment with an augmenting-path matching and a forced/forbidden region tree. It also prunes candidates that would leave too little surgical capacity for the remaining surgical days. | Commit message: *"Part (a) works flawlessly with forward checked conditions"*, then *"S3/part_a is final submission"*. Recorded: **1036/1036** Part A in ~30 s. |
| `S3_5/` | S3 plus a lookahead check that each candidate leaves a complete matching for the next day, and a constructive retry on surgical days. | **1036/1036** Part A in ~31 s. |
| `P3/`, `P4/`, `P5/` | Part B variants on top of a Kuhn-matching day solver. `P3`: feasible roster from Part A, then first-improvement same-day swaps, then iterated local search (ILS). `P4`: the same, but days are ranked by imbalance and promising nurse pairs are tried first. `P5`: target-guided construction from a min-cost-flow relaxation, then simulated annealing. | Best recorded Part B runs on suite_001 (1000 tests): P3 999 passed (677 matched), P4 999 (673 matched), P5 999 (576 matched). The swap + ILS line was faster and closer to the model costs. |
| `S4/` | A snapshot shaped like a submission: a bare S3 Part A plus a P3-style Part B. | No recorded checker runs. |
| **`SP6/`** | **Final submission.** Part A is S3's solver with the profiling code removed. Part B starts from the Part A roster and does first-improving same-day swaps, ranking days by how much they add to the current imbalance and pairing opposite-imbalance nurses first. If cost is still above 0, ILS perturbs with a few random feasible swaps, descends again and keeps the best roster, stopping at C = 0 or after 200 stalled iterations. See [`SP6/report.txt`](SP6/report.txt). | Recorded: **Part A 1036/1036** in ~30 s, **Part B 1036/1036** in ~357 s (709 matched the model cost, 3 better, 23 worse, 301 infeasible instances correctly returned `{}`). |

The numbers above come from the `evaluation/summary.json` files committed in each folder.

## Running the final solver

```bash
python3 SP6/part_a.py a1_checker/test-cases/suite_002/test1.csv /tmp/roster_a.json
python3 SP6/part_b.py a1_checker/test-cases/suite_002/test1.csv /tmp/roster_b.json
```

## Checker

[`a1_checker/`](a1_checker/) is the harness we built to grade our own solvers. It runs a folder's `part_a.py` / `part_b.py` on the test suites in `a1_checker/test-cases/` (suites 001–004, 1036 instances), checks each roster against the hard constraints, and for Part B compares the cost with the reference solutions in `a1_checker/model-solutions/`. It reports `PASS` (correctly infeasible), `MATCHED`, `MORE_OPTIMAL`, `SUBOPTIMAL` or `FAIL`. Only the Python standard library is needed.

Run from the repo root:

```bash
python3 a1_checker/check.py SP6 -p a          # Part A, all suites
python3 a1_checker/check.py SP6 -p b          # Part B, all suites
python3 a1_checker/check.py SP6 -p both -j 4  # both parts, 4 parallel checker workers
python3 a1_checker/check.py SP6 -p b --tests suite_004
python3 a1_checker/check_a.py P1              # config-driven Part A runner (reads P1/config.yaml)
python3 a1_checker/check.py --list            # list suite aliases
```

If a solution folder has a `config.yaml`, it chooses which suites run and where results go. Results are written to `<solution>/evaluation/` (`summary.json`, `results.csv`, `profile.csv`, `failures.json`, `suboptimal.json`). See [`a1_checker/README.md`](a1_checker/README.md).

### Results on this repo

Running the checker on the final solution `SP6/` after the cleanup gave:

| Command | Passed | Verdicts | Time |
|---------|--------|----------|------|
| `python3 a1_checker/check.py SP6 -p a` | 1036/1036 | MATCHED 110, SUBOPTIMAL 625, PASS 301, FAIL 0 | ~30 s |
| `python3 a1_checker/check.py SP6 -p b` | 1036/1036 | MATCHED 706, MORE_OPTIMAL 4, SUBOPTIMAL 25, PASS 301, FAIL 0 | ~526 s |

`PASS` means the instance has no valid roster and the solver correctly returned `{}`. In Part A the `SUBOPTIMAL` verdict only means the feasible roster it found costs more than the reference roster, which is expected because Part A does not optimise. Part B uses randomised iterated local search, so its verdict split can vary slightly between runs.

## Repository layout

| Path | Contents |
|------|----------|
| `SP6/` | **Final solution** (`part_a.py`, `part_b.py`), submission `report.txt` and `group.txt`, checker results |
| `S1/` | Heuristic seeds + A\*-style violation repair |
| `P1/` | Automaton + min-cost max-flow day solver + day DFS (Part A), design notes |
| `S2/` | Swap-based CSP day solver with forward checking |
| `S3/`, `S3_5/` | Complete matching-enumeration day solver (S3 became the final Part A) |
| `S4/` | Submission-shaped snapshot (S3 Part A + P3 Part B) |
| `P2/`–`P5/` | Part B attempts: cost-aware search, swap local search + ILS, simulated annealing |
| `a1_checker/` | Checker harness, test suites and reference solutions |
| `docs/development-notes.md` | Working notes on the problem, constraints, design decisions and submission rules |
| `docs/part-a-design.md` | Original design document for the P1 Part A solver |

## Authors

- **Siddhant Agrawal**
- **Preesha Agrawal** ([@Preesha07](https://github.com/Preesha07))
