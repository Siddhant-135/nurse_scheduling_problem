# Nurse Scheduling Problem

Nurse rostering solved as a constraint satisfaction problem (CSP): find a valid roster for Part A, then minimise the shift-balance cost for Part B. Built for COL333 (Introduction to AI), IIT Delhi.

## Problem

Over D days, N nurses (surgical and general) are each assigned a morning, afternoon, evening or surgery shift, or a rest day. The roster must meet exact daily staffing numbers and a set of rules on rest, shift order, workload and leave. Part A asks for any valid roster; Part B asks for a valid roster in which each nurse's shifts are spread as evenly as possible across morning, afternoon and evening. Full statement: [assets/problem_statement.pdf](assets/problem_statement.pdf).

## Folders

The **S** folders are Part A (feasibility) attempts, the **P** folders are Part B (optimisation) attempts, and **SP6** combines both: S3's Part A plus an improved swap/ILS Part B. It is the version we submitted.

| Folder | What it is | Recorded result |
|--------|------------|-----------------|
| `S1/` | Heuristic seed rosters + A\*-style repair guided by violation count | Part A 900/1030 |
| `P1/` | Shift automaton + min-cost max-flow day matching + day-by-day DFS with backtracking | Part A 1030/1030 (`P1/notes.txt`) |
| `S2/` | P1's day DFS with a swap-based CSP day solver and forward checking | Part A 1034/1036 |
| `S3/` | P1's day DFS with complete enumeration of each day's matchings | Part A 1036/1036 |
| `P2/` | First Part B attempt: cost-aware search + swap post-processing (Part A from P1) | Parts A+B 1893/2072 |
| `P3/` | Part B: same-day swap local search + iterated local search (ILS) | Part B 999/1000 on suite_001 |
| `P5/` | Part B: target-guided construction + simulated annealing | Part B 999/1000 on suite_001 |
| `SP6/` | S3's Part A + ranked-day swap local search + ILS for Part B, our submitted version ([report](SP6/report.txt)) | Part A 1036/1036, Part B 1036/1036 |
| `a1_checker/` | Our checker, with 1036 test cases and reference solutions | |
| `assets/` | Assignment problem statement | |
| `docs/` | Development notes and the P1 Part A design doc | |

Recorded results come from the `evaluation/summary.json` files in each folder. Three superseded folders were removed from the current version but are still in the git history: `S3_5/` (S3 plus next-day lookahead, same 1036/1036), `S4/` (a submission-shaped S3 + P3 snapshot with no recorded results) and `P4/` (ranked swap + ILS, which SP6 carries on and improves).

## How to run

Python 3 standard library only. Run from the repo root.

```bash
python3 SP6/part_a.py a1_checker/test-cases/suite_002/test1.csv /tmp/roster_a.json
python3 SP6/part_b.py a1_checker/test-cases/suite_002/test1.csv /tmp/roster_b.json

python3 a1_checker/check.py SP6 -p a                   # Part A, all 1036 tests
python3 a1_checker/check.py SP6 -p b                   # Part B, all 1036 tests
python3 a1_checker/check.py SP6 -p b --tests suite_004 # one suite
python3 a1_checker/check.py S3 -p a --tests suite_004  # any solver folder
```

The checker writes its results to `<folder>/evaluation/`. See [a1_checker/README.md](a1_checker/README.md) for options.

## Leaderboard

Current best per part, from checker runs on this repo:

| Part | Solver | Passed | Verdicts |
|------|--------|--------|----------|
| A | [`S3/`](S3/) / [`SP6/`](SP6/) | 1036/1036 | MATCHED 110, SUBOPTIMAL 625, PASS 301, FAIL 0 |
| B | [`SP6/`](SP6/) | 1036/1036 | MATCHED 704, MORE_OPTIMAL 4, SUBOPTIMAL 27, PASS 301, FAIL 0 |

`PASS` means the instance has no valid roster and the solver correctly returned `{}`. `SUBOPTIMAL` means a valid roster that costs more than the reference solution. Part B uses randomised search, so its verdict split can vary slightly between runs.

## Can you beat it?

We'd love to see a better Part B score, or a faster Part A. Add your solver as a new folder (for example `P6_your_idea/` for Part B or `S5_your_idea/` for Part A), run the checker on it, and open a pull request with the checker output. Building on any of the solvers here is welcome.

## Authors

- Siddhant Agrawal
- Preesha Agrawal ([@Preesha07](https://github.com/Preesha07))
