"""elt-harness: drive any registered task through its checkpoint calendar.

    python3 -m elt_harness.cli init   --task congress-legislators --run /path/to/runs/clg-1
    python3 -m elt_harness.cli run    --run /path/to/runs/clg-1 --candidate scripted \
                                      --code <dir> --scripted-owner-requests --through 1790
    python3 -m elt_harness.cli run    --run ... --candidate command --command './session.sh'
    python3 -m elt_harness.cli status --run ...
    python3 -m elt_harness.cli report-issue --run ... --request request.json
    python3 -m elt_harness.cli stop   --run ...

Status output is private operator data. Forward only `public_log.jsonl` events
and owner replies to a candidate.
"""
import argparse
import json
import sys

from .adapter import available_tasks, load_adapter, load_config
from .candidates import build_candidate
from .episode import Episode, EpisodeError


def candidate_from_args(a, config):
    if a.candidate == 'scripted':
        code = a.code or config.get('scripted_reference_code')
        if not code:
            raise EpisodeError('--code is required for a scripted candidate')
        if not code.startswith('/'):
            code = str((__import__('pathlib').Path(config['task_root']) / code).resolve())
        return build_candidate({'kind': 'scripted', 'code_dir': code,
                                'scripted_owner_requests': a.scripted_owner_requests})
    if a.candidate == 'command':
        if not a.command_line:
            raise EpisodeError('--command is required for a command candidate')
        return build_candidate({'kind': 'command', 'command': a.command_line, 'timeout': a.timeout})
    raise EpisodeError('Unknown candidate kind')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    # Python 3.10 argparse can drop the subparser name when an option shares a
    # prefix with it (`run --run`); pin the command explicitly on each subparser.
    def add(name):
        s = sub.add_parser(name); s.set_defaults(command=name); return s
    s = add('tasks')
    s = add('init'); s.add_argument('--task', required=True); s.add_argument('--run', required=True)
    s.add_argument('--episode-id')
    for name in ('step', 'run'):
        s = add(name); s.add_argument('--run', required=True)
        s.add_argument('--candidate', choices=['scripted', 'command'], required=True)
        s.add_argument('--code'); s.add_argument('--scripted-owner-requests', action='store_true')
        s.add_argument('--command', dest='command_line', help='candidate program (kind command)'); s.add_argument('--timeout', type=float)
        s.add_argument('--through', help='last checkpoint label to attempt')
        if name == 'run':
            s.add_argument('--max-attempts', type=int, help='per checkpoint; default unlimited')
            s.add_argument('--stop-on-hold', action='store_true')
    s = add('status'); s.add_argument('--run', required=True)
    s = add('report-issue'); s.add_argument('--run', required=True); s.add_argument('--request', required=True)
    s = add('stop'); s.add_argument('--run', required=True)
    a = p.parse_args(argv)
    try:
        if a.command == 'tasks':
            out = {t: load_config(t) for t in available_tasks()}
        elif a.command == 'init':
            ep = Episode.initialize(a.run, a.task, a.episode_id)
            out = {'run': str(ep.root), 'context': ep.context().public()}
        elif a.command in ('step', 'run'):
            ep = Episode(a.run)
            cand = candidate_from_args(a, ep.adapter.config)
            if a.command == 'step':
                rec = ep.step(cand, a.through)
                out = {'attempt': rec, 'status': ep.status()}
            else:
                recs = ep.run(cand, a.through, a.max_attempts, a.stop_on_hold)
                out = {'attempts': [{k: r[k] for k in ('attempt_id', 'label', 'status', 'reason', 'seconds')} for r in recs],
                       'status': ep.status()}
        elif a.command == 'status':
            out = Episode(a.run).status()
        elif a.command == 'report-issue':
            ep = Episode(a.run)
            out = ep.adapter.report_issue(ep.private, json.loads(open(a.request).read()))
        elif a.command == 'stop':
            ep = Episode(a.run); ep.stop(); out = ep.status()
    except EpisodeError as exc:
        print('error: ' + str(exc), file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
