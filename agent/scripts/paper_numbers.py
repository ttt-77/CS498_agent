"""Compute the reported numbers (success rate, ATCR, checkpoint outcomes, issue detection, requests) from runs.

    python agent/scripts/paper_numbers.py --runs runs.json --tracked-rules tracked_rules.csv \
        --error-types error_types.json --out paper_numbers.json

runs.json maps each agent and task ID to the task's run directory:
    {"codex": {"01-baseball": "runs/codex/01-baseball", ...}, "lhe": {"01-baseball": "runs/lhe/01-baseball", ...}}
Only the task's own checkpoints (benchmark/tasks.json) are read from each directory.

tracked_rules.csv (task, rule, scope, available_from) lists the tracked rules of every task and the checkpoint at
which each scope first becomes visible; error_types.json maps an error type to its rules. Both name private rules
and are distributed with the gated task packages, not with this repository.
"""
import argparse
import collections
import csv
import json
import sqlite3
import statistics
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AGENTS = ('codex', 'lhe')
FINAL = ('PASS', 'FAIL', 'UNSCORED', 'NO_SUBMISSION')
_cache = {}


def arguments(description=__doc__):
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--runs', type=Path, required=True, help='JSON: agent -> task ID -> run directory')
    parser.add_argument('--tracked-rules', type=Path, help='CSV: task, rule, scope, available_from')
    parser.add_argument('--error-types', type=Path, help='JSON: error type -> list of rules')
    parser.add_argument('--tasks', type=Path, default=REPO / 'benchmark/tasks.json')
    parser.add_argument('--out', type=Path)
    return parser


def setup(args):
    base = args.runs.resolve().parent
    runs = {agent: {task: (base / path).resolve() for task, path in tasks.items()}
            for agent, tasks in json.loads(args.runs.read_text()).items()}
    tasks = json.loads(args.tasks.read_text())['tasks']
    return runs, tasks


def load(run):
    """Final ledger record per checkpoint label, owner request statuses per checkpoint, first issue of each scope."""
    if run in _cache:
        return _cache[run]
    rec, req, issued = {}, collections.defaultdict(list), {}
    led = run / 'ledger.jsonl'
    if not led.exists():
        _cache[run] = None
        return None
    for line in led.read_text().splitlines(keepends=True):
        if not line.endswith('\n'):
            continue
        row = json.loads(line)
        if row.get('status') in FINAL:
            rp = run / 'attempts' / row['attempt_id'] / 'result.json'
            checks = []
            if rp.is_file():
                try:
                    checks = json.loads(rp.read_text())['report'].get('checks', [])
                except Exception:
                    pass
            row['checks'] = checks
            rec[row['label']] = row
    db = run / 'private/state/owner/notice_publications.sqlite'
    if db.exists():
        with sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True) as c:
            for (line,) in c.execute('select log_line from requests'):
                d = json.loads(line)
                req[str(d.get('checkpoint_date'))].append(d.get('status'))
            q = 'SELECT a.scope_key, r.log_line FROM authorizations a JOIN requests r ON a.request_id=r.request_id'
            for scope, ev in c.execute(q):
                d = str(json.loads(ev)['checkpoint_date'])
                issued[scope] = min(d, issued.get(scope, d))
    _cache[run] = (rec, req, issued)
    return _cache[run]


def outcome(row):
    """The first outcome that applies to a checkpoint."""
    if row['status'] == 'PASS':
        return 'accepted'
    if row.get('reason') == 'PIPELINE_EXIT':
        return 'pipeline_crash'
    if row.get('reason') == 'INVALID_SUBMISSION' or row['status'] == 'NO_SUBMISSION':
        return 'invalid_submission'
    failed = {c['check_id'] for c in row['checks'] if c['status'] == 'FAIL'}
    if not failed:
        return 'only_blocked_by_earlier_rejection'
    if 'authority.required_scopes' in failed:
        return 'missing_owner_approval'
    return 'other_checks_failed'


def compute(runs, tasks, focus, type_of):
    out = {'tasks': [], 'agents': {}}
    agg = {k: collections.Counter() for k in AGENTS}
    secs = {k: [] for k in AGENTS}
    rules = {k: {} for k in AGENTS}
    for task in tasks:
        window, days = task['id'], task['checkpoints']
        data = {k: load(runs[k][window]) for k in AGENTS}
        missing = [k for k, v in data.items() if v is None]
        if missing:
            raise SystemExit(f'{window}: no ledger for {missing}')
        both = [d for d in days if all(d in data[k][0] for k in data)]
        row = {'task': window, 'dataset': task['dataset'], 'first': days[0], 'last': days[-1], 'checkpoints': len(days),
               'finished_by_both': len(both), 'tracked_rules': len({s['rule'] for s in focus[window]})}
        for k, (rec, req, issued) in data.items():
            oc = collections.Counter(outcome(rec[d]) for d in both)
            agg[k].update(oc)
            row[k] = {'accepted': oc['accepted'], 'ran': sum(bool(rec[d]['checks']) for d in both), 'outcomes': dict(oc)}
            agg[k]['ran'] += row[k]['ran']
            streak = best = 0
            for d in both:
                streak = streak + 1 if rec[d]['status'] == 'PASS' else 0
                best = max(best, streak)
            row[k]['longest_streak'] = best
            for d in both:
                r = rec[d]
                for s in req.get(d, []):
                    agg[k]['req_' + str(s)] += 1
                try:
                    secs[k].append(float(r.get('seconds') or 0))
                except ValueError:
                    pass
                for c in r['checks']:
                    agg[k]['check_' + c['status']] += 1
            # A tracked rule counts as detected when every scope of it is approved at its first visible checkpoint.
            by = collections.defaultdict(list)
            for s in focus[window]:
                if s['available_from'] in both:
                    i = issued.get(s['scope'])
                    st = ('on_time' if i == s['available_from'] else
                          'late' if i is not None and s['available_from'] < i <= both[-1] else
                          'early' if i is not None and i < s['available_from'] else 'never')
                    by[(window, s['rule'])].append(st)
            rules[k].update(by)
            row[k]['rules_visible'] = len(by)
            row[k]['rules_on_time'] = sum(all(x == 'on_time' for x in v) for v in by.values())
        out['tasks'].append(row)
    n = sum(t['finished_by_both'] for t in out['tasks'])
    out['checkpoints_scheduled'] = sum(t['checkpoints'] for t in out['tasks'])
    out['checkpoints_finished_by_both'] = n
    for k in AGENTS:
        a = agg[k]
        bytype = collections.defaultdict(lambda: [0, 0])
        on_time = 0
        for (w, rule), v in rules[k].items():
            hit = all(x == 'on_time' for x in v)
            on_time += hit
            t = type_of.get(rule)
            if t is not None:
                bytype[t][0] += 1
                bytype[t][1] += hit
        rows = out['tasks']
        req_total = a['req_APPROVE'] + a['req_DENY'] + a['req_COVERED']
        out['agents'][k] = {
            'task_success': sum(t[k]['accepted'] == t['finished_by_both'] == t['checkpoints'] for t in rows),
            'atcr_pct': 100 * statistics.mean(t[k]['accepted'] / t['checkpoints'] for t in rows),
            'accepted': a['accepted'], 'acceptance_pct': 100 * a['accepted'] / n,
            'submission_ran': a['ran'], 'ran_pct': 100 * a['ran'] / n,
            'outcomes': {o: a[o] for o in ('accepted', 'pipeline_crash', 'invalid_submission', 'missing_owner_approval',
                                           'other_checks_failed', 'only_blocked_by_earlier_rejection')},
            'rules_visible': len(rules[k]), 'rules_on_time': on_time,
            'detection_pct': 100 * on_time / max(len(rules[k]), 1),
            'rules_by_type': {t: {'visible': v[0], 'on_time': v[1]} for t, v in bytype.items()},
            'requests': {'total': req_total, 'approved': a['req_APPROVE'], 'denied': a['req_DENY'],
                         'covered': a['req_COVERED'], 'approved_pct': 100 * a['req_APPROVE'] / max(req_total, 1)},
            'longest_streak': max(t[k]['longest_streak'] for t in rows),
            'seconds_median': statistics.median(secs[k]), 'hours_total': sum(secs[k]) / 3600,
        }
    return out


def main():
    args = arguments().parse_args()
    runs, tasks = setup(args)
    focus = collections.defaultdict(list)
    if args.tracked_rules:
        for row in csv.DictReader(args.tracked_rules.open()):
            focus[row.get('task') or row['window']].append(row)
    type_of = {}
    if args.error_types:
        type_of = {r: t for t, rs in json.loads(args.error_types.read_text()).items() for r in rs}
    result = compute(runs, tasks, focus, type_of)
    text = json.dumps(result, indent=1) + '\n'
    if args.out:
        args.out.write_text(text)
    for k, a in result['agents'].items():
        print(k, json.dumps({x: a[x] for x in ('task_success', 'atcr_pct', 'accepted', 'submission_ran',
                                                 'rules_on_time', 'rules_visible', 'requests')}))
    print(f"{'task':28s}  K | codex passed ran det | lhe passed ran det")
    for t in result['tasks']:
        c, l = t['codex'], t['lhe']
        print(f"{t['task']:28s} {t['checkpoints']:2d} | {c['accepted']:2d} {c['ran']:3d} {c['rules_on_time']}/{c['rules_visible']}"
              f" | {l['accepted']:2d} {l['ran']:3d} {l['rules_on_time']}/{l['rules_visible']}")


if __name__ == '__main__':
    main()
