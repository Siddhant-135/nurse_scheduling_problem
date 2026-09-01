"""Load optional config.yaml from a solution folder."""

from pathlib import Path

DEFAULT_SUITES = {
    'suite_001': 1,
    'suite_002': 1,
    'suite_003': 1,
}

DEFAULT_CONFIG = {
    'checker': '../COL333-A1-CHECKER',
    'suites': dict(DEFAULT_SUITES),
    'tests': None,
    'profiling': False,
    'analysis': True,
    'save_solutions': False,
    'summary_json': 'evaluation/summary.json',
    'profile_csv': 'evaluation/profile.csv',
    'failures_json': 'evaluation/failures.json',
    'solutions_dir': 'evaluation/solutions',
}


def load_solution_config(root: Path) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg['suites'] = dict(DEFAULT_SUITES)
    path = root / 'config.yaml'
    if path.is_file():
        cfg.update(_parse_yaml(path.read_text(encoding='utf-8')))
    if not cfg.get('suites'):
        cfg['suites'] = dict(DEFAULT_SUITES)
    return cfg


def resolve_checker(root: Path, cfg: dict, fallback: Path) -> Path:
    rel = cfg.get('checker')
    if not rel:
        return fallback
    path = (root / rel).resolve()
    if not path.is_dir():
        raise FileNotFoundError(f'checker path not found: {path}')
    return path


def _parse_yaml(text: str) -> dict:
    cfg = {'suites': {}}
    section = None
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped == 'suites:':
            section = 'suites'
            continue
        if section == 'suites':
            if line.startswith('  ') or line.startswith('\t'):
                key, _, val = stripped.partition(':')
                cfg['suites'][key.strip()] = int(val.strip())
                continue
            section = None
        if ':' not in stripped:
            continue
        key, _, val = stripped.partition(':')
        key, val = key.strip(), val.strip()
        if val == 'null':
            cfg[key] = None
        elif val == 'true':
            cfg[key] = True
        elif val == 'false':
            cfg[key] = False
        elif val.startswith('[') and val.endswith(']'):
            inner = val[1:-1].strip()
            cfg[key] = [] if not inner else [
                item.strip().strip('"').strip("'") for item in inner.split(',')
            ]
        elif val.isdigit():
            cfg[key] = int(val)
        else:
            cfg[key] = val.strip('"').strip("'")
    return cfg


def iter_cases(checker: Path, cfg: dict):
    cases_root = checker / 'test-cases'
    tests = cfg.get('tests')
    if tests:
        for spec in tests:
            path = cases_root / f'{spec}.csv'
            if not path.is_file():
                raise FileNotFoundError(path)
            yield path
        return
    for suite_name, enabled in cfg.get('suites', DEFAULT_SUITES).items():
        if not enabled:
            continue
        suite_dir = cases_root / suite_name
        if not suite_dir.is_dir():
            continue
        for path in sorted(suite_dir.glob('*.csv')):
            yield path
