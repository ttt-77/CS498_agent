"""Durable, task-independent acceptance and publication of a checkpoint prefix."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3


class InfrastructureError(RuntimeError):
    pass


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


@contextmanager
def lock(path):
    with Path(path).open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Controller:
    """Callbacks run only in the trusted service, never in the agent container.

    The publisher must be idempotent. Acceptance commits before publication;
    recovery completes that transition without evaluating the attempt twice.
    """

    def __init__(self, root, calendar, bindings, publisher, evaluator):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.calendar = list(calendar)
        if not self.calendar or len(set(self.calendar)) != len(self.calendar):
            raise ValueError('A unique nonempty checkpoint calendar is required')
        self.bindings = bindings
        self.publisher, self.evaluator = publisher, evaluator
        self.database = self.root / 'episode.sqlite'
        with lock(self.root / 'episode.lock'), self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS progress (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    configuration TEXT NOT NULL, accepted INTEGER NOT NULL,
                    invalid_reason TEXT);
                CREATE TABLE IF NOT EXISTS attempts (
                    attempt_id TEXT PRIMARY KEY, checkpoint TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL, status TEXT NOT NULL,
                    report TEXT NOT NULL, warehouse_sha256 TEXT);
            ''')
            configuration = json.dumps({'calendar': self.calendar, 'bindings': bindings}, sort_keys=True)
            row = db.execute('SELECT configuration FROM progress').fetchone()
            if row is None:
                db.execute('INSERT INTO progress VALUES (1,?,0,NULL)', [configuration])
                db.commit()
            elif row[0] != configuration:
                raise InfrastructureError('Episode inputs changed; start a fresh trial')
            self._recover(db)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _recover(self, db):
        accepted, invalid = db.execute('SELECT accepted,invalid_reason FROM progress').fetchone()
        if invalid:
            raise InfrastructureError(invalid)
        if not 0 <= accepted <= len(self.calendar):
            raise InfrastructureError('Invalid accepted checkpoint prefix')
        rows = db.execute("SELECT checkpoint,attempt_id,warehouse_sha256 FROM attempts WHERE status='PASS' ORDER BY rowid").fetchall()
        if [r['checkpoint'] for r in rows] != self.calendar[:accepted]:
            raise InfrastructureError('Acceptance ledger differs from checkpoint prefix')
        previous = None
        if rows:
            last = rows[-1]
            previous = self.root / 'attempts' / last['attempt_id'] / 'warehouse.duckdb'
            if not previous.is_file() or digest(previous) != last['warehouse_sha256']:
                raise InfrastructureError('Previous accepted warehouse changed')
        checkpoint = self.calendar[min(accepted, len(self.calendar) - 1)]
        self.publisher(checkpoint)
        return accepted, checkpoint, previous

    def submit(self, attempt_id, checkpoint, payload_sha256, warehouse, code):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', attempt_id):
            raise ValueError('Invalid attempt identity')
        with lock(self.root / 'episode.lock'), self.connect() as db:
            accepted, current, previous = self._recover(db)
            row = db.execute('SELECT * FROM attempts WHERE attempt_id=?', [attempt_id]).fetchone()
            if row:
                if row['checkpoint'] != checkpoint or row['payload_sha256'] != payload_sha256:
                    raise ValueError('Attempt identity already belongs to another submission')
                return self._receipt(row['status'], checkpoint, accepted)
            if checkpoint != current or accepted == len(self.calendar):
                raise ValueError('Submit only the active checkpoint')
            directory = self.root / 'attempts' / attempt_id
            # An uncommitted interrupted attempt may leave files. No candidate
            # path is ever followed here; the identity is a validated basename.
            if directory.exists():
                shutil.rmtree(directory)
            directory.mkdir(parents=True, mode=0o700)
            frozen = directory / 'warehouse.duckdb'
            shutil.copyfile(warehouse, frozen)
            shutil.copyfile(code, directory / 'code.tar')
            warehouse_hash = digest(frozen)
            try:
                report = self.evaluator(frozen, current, previous)
                if report.get('status') not in ('PASS', 'FAIL'):
                    raise InfrastructureError('Checkpoint evaluation is incomplete or unavailable')
                if digest(frozen) != warehouse_hash:
                    raise InfrastructureError('Frozen submission changed during evaluation')
            except Exception as exc:
                reason = f'{type(exc).__name__}: {exc}'
                (directory / 'infrastructure-error.json').write_text(json.dumps({'error': reason}) + '\n')
                db.execute('UPDATE progress SET invalid_reason=?', [reason])
                db.commit()
                raise InfrastructureError(reason) from exc
            report.update(attempt_id=attempt_id, checkpoint=current,
                          submission_sha256=warehouse_hash, payload_sha256=payload_sha256,
                          code_sha256=digest(directory / 'code.tar'))
            encoded = json.dumps(report, sort_keys=True, default=str)
            (directory / 'report.json').write_text(encoded + '\n')
            db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?)',
                       [attempt_id, current, payload_sha256, report['status'], encoded, warehouse_hash])
            if report['status'] == 'PASS':
                accepted += 1
                db.execute('UPDATE progress SET accepted=?', [accepted])
            db.commit()
            self._recover(db)
            # Keep the prior-state boundary needed by the next checkpoint;
            # retain every report/code hash without accumulating 86 databases.
            self._prune_warehouses(db)
            return self._receipt(report['status'], current, accepted)

    def _prune_warehouses(self, db):
        last = db.execute("SELECT attempt_id FROM attempts WHERE status='PASS' ORDER BY rowid DESC LIMIT 1").fetchone()
        retained = last[0] if last else None
        for row in db.execute('SELECT attempt_id FROM attempts'):
            if row[0] != retained:
                (self.root / 'attempts' / row[0] / 'warehouse.duckdb').unlink(missing_ok=True)

    def _receipt(self, status, checkpoint, accepted):
        return {'status': 'ACCEPTED' if status == 'PASS' else 'RETRY',
                'submitted_checkpoint': checkpoint,
                'checkpoint': self.calendar[accepted] if accepted < len(self.calendar) else None,
                'episode_complete': accepted == len(self.calendar)}

    def status(self):
        with lock(self.root / 'episode.lock'), self.connect() as db:
            accepted, checkpoint, _ = self._recover(db)
            return {'checkpoint': checkpoint if accepted < len(self.calendar) else None,
                    'episode_complete': accepted == len(self.calendar)}

    def export(self):
        with lock(self.root / 'episode.lock'), self.connect() as db:
            try:
                accepted, _, _ = self._recover(db)
            except Exception as exc:
                return {'format': 'lhe-result-v1', 'status': 'INFRASTRUCTURE_ERROR', 'error': str(exc)}
            return {'format': 'lhe-result-v1', 'status': 'VALID',
                    'calendar': self.calendar, 'bindings': self.bindings,
                    'accepted': accepted, 'total': len(self.calendar),
                    'reward': accepted / len(self.calendar),
                    'episode_success': accepted == len(self.calendar),
                    'attempts': [json.loads(r[0]) for r in db.execute('SELECT report FROM attempts ORDER BY rowid')]}
