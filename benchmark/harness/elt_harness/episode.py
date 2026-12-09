"""The episode loop: publish -> candidate step -> submit -> commit -> next checkpoint."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import shutil
import time
import uuid

from . import PROTOCOL
from .adapter import load_adapter, HARNESS
from .relay import OwnerRelay
from .scoring import score

TEMPLATE = HARNESS / 'templates' / 'SESSION.md'


class EpisodeError(Exception):
    pass


@dataclass
class CandidatePaths:
    adapter: object
    private: Path
    candidate: Path
    code: Path
    outbox: Path
    inbox: Path
    context_json: Path
    session_md: Path


def _save(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + '.partial')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n')
    tmp.replace(path)


def _append(path, value):
    with Path(path).open('a') as f:
        f.write(json.dumps(value, ensure_ascii=False, default=str) + '\n')
        f.flush()
        os.fsync(f.fileno())


def _read_jsonl(path):
    path = Path(path)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class Episode:
    """One run directory. Create with `Episode.initialize`, resume with `Episode(run_root)`."""

    protocol = PROTOCOL
    feedback = ('You receive only ACCEPTED or HELD through the next published context. HELD keeps '
                'the same checkpoint for another attempt; it carries no diagnostics.')

    def __init__(self, run_root, adapter=None):
        self.root = Path(run_root).resolve()
        self.meta = json.loads((self.root / 'run.json').read_text())
        if self.meta.get('protocol') != self.protocol:
            raise EpisodeError(f'Expected a {self.protocol} run directory')
        self.adapter = adapter or load_adapter(self.meta['task_id'])
        p = self.meta['paths']
        self.private, self.public, self.workspace = Path(p['private']), Path(p['public']), Path(p['workspace'])
        self.candidate_dir = self.root / 'candidate'
        self.attempts_dir = self.root / 'attempts'
        self.ledger = self.root / 'ledger.jsonl'
        self.public_log = self.root / 'public_log.jsonl'

    # -- lifecycle --------------------------------------------------------------------
    @classmethod
    def initialize(cls, run_root, task_id, episode_id=None, adapter=None):
        root = Path(run_root).resolve()
        if root.exists():
            raise EpisodeError('Use a fresh run directory: ' + str(root))
        adapter = adapter or load_adapter(task_id)
        episode_id = episode_id or f'{task_id}-{uuid.uuid4().hex[:12]}'
        root.mkdir(mode=0o700, parents=True)
        paths = {k: str(root / k) for k in ('private', 'public', 'workspace')}
        run = {'protocol': cls.protocol, 'run_id': root.name, 'task_id': task_id, 'episode_id': episode_id,
               'engine': adapter.engine, 'calendar': [str(c) for c in adapter.calendar()],
               'created_at': time.time(), 'paths': paths, 'official_reward': None}
        _save(root / 'run.json', run)
        for d in ('candidate', 'candidate/code', 'candidate/outbox', 'candidate/inbox', 'attempts'):
            (root / d).mkdir(mode=0o700)
        adapter.initialize(paths['private'], paths['public'], paths['workspace'], episode_id)
        return cls(root, adapter)

    def context(self):
        return self.adapter.context(self.private)

    def stop(self):
        self.adapter.stop(self.private)
        _append(self.public_log, {'at': time.time(), 'event': 'STOPPED'})

    # -- attempts ---------------------------------------------------------------------
    def attempts(self):
        return _read_jsonl(self.ledger)

    def _attempt_id(self, ctx, attempt_no):
        return f"{self.meta['run_id']}-{ctx.label}-{attempt_no:03d}"

    def paths(self):
        return CandidatePaths(self.adapter, self.private, self.candidate_dir, self.candidate_dir / 'code',
                              self.candidate_dir / 'outbox', self.candidate_dir / 'inbox',
                              self.candidate_dir / 'CONTEXT.json', self.candidate_dir / 'SESSION.md')

    def _publish_context(self, ctx, attempt_no):
        p = self.paths()
        standard = None
        if hasattr(self.adapter, 'standard_export'):
            standard = str(self.adapter.standard_export(ctx, self.root / 'export'))
        _save(p.context_json, {**ctx.public(), 'attempt': attempt_no, 'protocol': self.protocol,
                               'standard_export': standard,
                               'code_dir': str(p.code), 'outbox': str(p.outbox), 'inbox': str(p.inbox)})
        template = TEMPLATE.read_text() if TEMPLATE.is_file() else ''
        text = template.format(task=self.adapter.task_id, label=ctx.label, attempt=attempt_no,
                               public_dir=ctx.public_dir, workspace=ctx.workspace, code=p.code,
                               outbox=p.outbox, inbox=p.inbox, context_json=p.context_json,
                               entry=self.adapter.candidate_entry,
                               pipeline_format=self.adapter.config.get('pipeline_format', '<see contracts>'),
                               acceptance=self.adapter.acceptance_notes(), feedback=self.feedback,
                               notes=self.adapter.candidate_notes())
        p.session_md.write_text(text)

    def resolve_pending(self):
        """Resubmit a snapshot whose verdict was never recorded (crash between submit and ledger)."""
        for pending in sorted(self.attempts_dir.glob('*/pending.json')):
            folder = pending.parent
            info = json.loads(pending.read_text())
            if any(r['attempt_id'] == info['attempt_id'] for r in self.attempts()):
                pending.unlink()
                continue
            if (folder / 'result.json').exists():
                from .adapter import Verdict
                verdict = Verdict(**json.loads((folder / 'result.json').read_text()))
            else:
                verdict = self._submit(folder / 'code', info['attempt_id'], self._native(info['label']))
            self._record(info, verdict, recovered=True)

    def _native(self, label):
        for c in self.adapter.calendar():
            if str(c) == label:
                return c
        raise EpisodeError('Unknown checkpoint label ' + label)

    def public_event(self, verdict):
        return verdict.public_status

    def _record(self, info, verdict, recovered=False):
        folder = self.attempts_dir / info['attempt_id']
        _save(folder / 'result.json', {'status': verdict.status, 'accepted': verdict.accepted,
                                       'reason': verdict.reason, 'report': verdict.report})
        record = {**info, 'status': verdict.status, 'accepted': verdict.accepted, 'reason': verdict.reason,
                  'finished_at': time.time(), 'recovered': recovered}
        record['seconds'] = round(record['finished_at'] - info['started_at'], 1)
        _append(self.ledger, record)
        _append(self.public_log, {'at': record['finished_at'], 'checkpoint': info['label'],
                                  'attempt': info['attempt_no'], 'event': self.public_event(verdict)})
        (folder / 'pending.json').unlink(missing_ok=True)
        return record

    def step(self, candidate, through=None):
        """Run one candidate step and submission. Returns the ledger record, or None if nothing ran."""
        self.resolve_pending()
        ctx = self.context()
        if ctx.complete or ctx.stopped:
            return None
        if through is not None and ctx.checkpoint_index > self.adapter.index_of(self._native(str(through))):
            return None
        attempt_no = 1 + sum(1 for a in self.attempts() if a['label'] == ctx.label)
        attempt_id = self._attempt_id(ctx, attempt_no)
        self._publish_context(ctx, attempt_no)
        p = self.paths()
        started = time.time()
        with OwnerRelay(self.adapter, self.private, p.outbox, p.inbox, self.root / 'owner_relay.jsonl') as relay:
            code_dir = candidate.step(ctx, p, attempt_no)
        info = {'attempt_id': attempt_id, 'label': ctx.label, 'checkpoint_index': ctx.checkpoint_index,
                'attempt_no': attempt_no, 'candidate': candidate.describe(), 'started_at': started,
                'owner_requests': relay.forwarded}
        if code_dir is None:
            record = {**info, 'status': 'NO_SUBMISSION', 'accepted': False, 'reason': 'candidate produced no submission',
                      'finished_at': time.time(), 'seconds': round(time.time() - started, 1)}
            _append(self.ledger, record)
            return record
        folder = self.attempts_dir / attempt_id
        folder.mkdir(mode=0o700)
        shutil.copytree(code_dir, folder / 'code')
        _save(folder / 'pending.json', info)
        verdict = self._submit(folder / 'code', attempt_id, ctx.checkpoint)
        return self._record(info, verdict)

    def _submit(self, code, attempt_id, checkpoint):
        """An adapter exception is infrastructure: record ERROR (suspend), never a candidate FAIL."""
        try:
            return self.adapter.submit(self.private, code, attempt_id, checkpoint)
        except Exception as exc:                 # noqa: BLE001 - the loop must not die mid-ledger
            from .adapter import Verdict
            return Verdict('ERROR', False, 'ADAPTER_EXCEPTION', {'error': f'{type(exc).__name__}: {exc}'[:2000]})

    def run(self, candidate, through=None, max_attempts=None, stop_on_hold=False):
        """Loop until complete, stopped, --through reached, ERROR, or the retry policy ends it."""
        records = []
        if max_attempts is None and getattr(candidate, 'kind', None) == 'scripted':
            max_attempts = 1                  # fixed code cannot change its result; never spin on a HELD checkpoint
        while True:
            record = self.step(candidate, through)
            if record is None:
                break
            records.append(record)
            if record['status'] == 'ERROR':
                break                         # infrastructure: suspend, keep the accepted prefix
            if record['status'] in ('FAIL', 'NO_SUBMISSION'):
                if stop_on_hold:
                    break
                if max_attempts is not None and record['attempt_no'] >= max_attempts:
                    break
        return records

    # -- reporting --------------------------------------------------------------------
    def status(self):
        attempts = [a for a in self.attempts() if a['status'] != 'NO_SUBMISSION']
        try:
            ctx = self.context().public()
        except Exception as exc:                # controller preflight failed: suspend, no score
            ctx = {'error': type(exc).__name__}
        result = score(self.meta['calendar'], attempts)
        if 'error' in ctx:
            result.update(status='ERROR', completion_fraction=None, strict_success=None)
        return {**result, 'run_id': self.meta['run_id'], 'task_id': self.meta['task_id'],
                'episode_id': self.meta['episode_id'], 'context': ctx,
                'no_submission_steps': sum(1 for a in self.attempts() if a['status'] == 'NO_SUBMISSION')}
