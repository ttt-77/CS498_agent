"""Candidate drivers. A candidate turns a public context into a code directory to submit."""
from pathlib import Path
import json
import os
import shutil
import subprocess


class Candidate:
    kind = 'abstract'

    def step(self, ctx, paths, attempt_no):
        """Return the code directory to submit, or None for no submission this step."""
        raise NotImplementedError

    def describe(self):
        return {'kind': self.kind}


class ScriptedCandidate(Candidate):
    """A fixed code directory, submitted unchanged at every checkpoint.

    With `scripted_owner_requests`, the harness asks the adapter for trusted
    witness requests and files them through the owner channel before
    submission. That validates the controller and the pipeline, not an agent's
    ability to discover issues; results must say so.
    """
    kind = 'scripted'

    def __init__(self, code_dir, scripted_owner_requests=False):
        self.code_dir = Path(code_dir).resolve()
        if not self.code_dir.is_dir():
            raise ValueError('Scripted candidate code directory missing: ' + str(self.code_dir))
        self.scripted_owner_requests = scripted_owner_requests

    def step(self, ctx, paths, attempt_no):
        if self.scripted_owner_requests:
            for request in paths.adapter.scripted_requests(paths.private, ctx):
                target = paths.outbox / (request['request_id'].replace('/', '_') + '.json')
                if not (paths.inbox / target.name).exists():
                    target.write_text(json.dumps(request, ensure_ascii=False, indent=2) + '\n')
        if not (self.code_dir / paths.adapter.candidate_entry).is_file():
            raise ValueError(f'Scripted candidate lacks {paths.adapter.candidate_entry} in {self.code_dir}')
        if paths.code.exists():
            shutil.rmtree(paths.code)
        shutil.copytree(self.code_dir, paths.code, symlinks=True)
        return paths.code

    def describe(self):
        return {'kind': self.kind, 'code_dir': str(self.code_dir),
                'scripted_owner_requests': self.scripted_owner_requests,
                'autonomous_issue_detection_validated': False}


class CommandCandidate(Candidate):
    """Runs an external command (an agent session, usually in a container) once per step.

    The command receives the candidate boundary through environment variables and
    is expected to leave its submission in $ELT_CODE_DIR. Owner requests go through
    $ELT_OUTBOX / $ELT_INBOX while the command runs. A nonzero exit means no
    submission for this step. The command must not be given private paths.
    """
    kind = 'command'

    def __init__(self, command, timeout=None, env=None):
        self.command, self.timeout, self.env = command, timeout, dict(env or {})

    def environment(self, ctx, paths, attempt_no):
        return {**os.environ, **self.env,
                'ELT_PROTOCOL': json.loads(paths.context_json.read_text())['protocol'], 'ELT_TASK': paths.adapter.task_id,
                'ELT_EPISODE_ID': ctx.episode_id, 'ELT_CHECKPOINT': ctx.label,
                'ELT_CHECKPOINT_INDEX': str(ctx.checkpoint_index), 'ELT_ATTEMPT': str(attempt_no),
                'ELT_PUBLIC_DIR': ctx.public_dir, 'ELT_WORKSPACE': ctx.workspace,
                'ELT_CODE_DIR': str(paths.code), 'ELT_OUTBOX': str(paths.outbox), 'ELT_INBOX': str(paths.inbox),
                'ELT_CONTEXT_JSON': str(paths.context_json), 'ELT_SESSION_MD': str(paths.session_md)}

    def step(self, ctx, paths, attempt_no):
        paths.code.mkdir(parents=True, exist_ok=True)
        log = paths.candidate / f'session-{ctx.label}-{attempt_no:03d}.log'
        with log.open('ab') as out:
            proc = subprocess.run(self.command, shell=True, env=self.environment(ctx, paths, attempt_no),
                                  stdout=out, stderr=subprocess.STDOUT, timeout=self.timeout, cwd=str(paths.candidate))
        if proc.returncode != 0 or not (paths.code / paths.adapter.candidate_entry).is_file():
            return None
        return paths.code

    def describe(self):
        return {'kind': self.kind, 'command': self.command, 'timeout': self.timeout}


def build_candidate(spec):
    """spec: {'kind': 'scripted', 'code_dir': ..., 'scripted_owner_requests': bool}
             {'kind': 'command', 'command': ..., 'timeout': ...}"""
    kind = spec.get('kind')
    if kind == 'scripted':
        return ScriptedCandidate(spec['code_dir'], bool(spec.get('scripted_owner_requests', False)))
    if kind == 'command':
        return CommandCandidate(spec['command'], spec.get('timeout'), spec.get('env'))
    raise ValueError('Unknown candidate kind: ' + str(kind))
