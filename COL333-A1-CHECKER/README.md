### Legacy usage (solver at project root)

From the project root, run:

```bash
python3 COL333-A1-CHECKER/check_a.py evaluate S1
```
Assuming the folder that contains `part_a.py` is `S1/`. Results are written to `<folder>/evaluation/`:

This creates:

```
S1/evaluation/
  solutions/
    suite_001/
      test1.json
      ...
    suite_002/
      ...
  summary.json
  report.txt
  analysis.md
```

To generate a failure breakdown in `analysis.md`:

```bash
python3 COL333-A1-CHECKER/check_a.py evaluate S1 --analysis
```
