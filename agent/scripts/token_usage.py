"""Token usage per agent over the 230 checkpoints: the last tokenUsage event of each session log, summed per checkpoint.

    python agent/scripts/token_usage.py --runs runs.json --out token_usage.json
"""
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paper_numbers as pn  # noqa: E402

KEYS = ('inputTokens', 'cachedInputTokens', 'outputTokens', 'reasoningOutputTokens', 'totalTokens')


def usage(run, label):
    total = None
    for path in sorted((run / 'candidate').glob(f'session-{label}-*.log')):
        last = None
        with open(path, errors='replace') as fh:
            for line in fh:
                if '"thread/tokenUsage/updated"' in line:
                    last = line
        if last:
            try:
                t = json.loads(last)['params']['tokenUsage']['total']
            except Exception:
                continue
            total = {k: (total or {}).get(k, 0) + t.get(k, 0) for k in t}
    return total


def main():
    args = pn.arguments(__doc__).parse_args()
    runs, tasks = pn.setup(args)
    out = {}
    for agent in pn.AGENTS:
        rows, missing = [], 0
        for task in tasks:
            for day in task['checkpoints']:
                u = usage(runs[agent][task['id']], day)
                if u is None:
                    missing += 1
                else:
                    rows.append(u)
        out[agent] = {'sessions_with_usage': len(rows), 'missing': missing,
                      **{k + '_sum': sum(r.get(k, 0) for r in rows) for k in KEYS},
                      'totalTokens_median': statistics.median(r['totalTokens'] for r in rows) if rows else None}
        print(agent, out[agent])
    if args.out:
        args.out.write_text(json.dumps(out, indent=1) + '\n')


if __name__ == '__main__':
    main()
