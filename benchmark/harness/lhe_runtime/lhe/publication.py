"""Durable notice decisions and recoverable public publication (task-independent).

The owner channel of every task publishes the same way: SQLite commits the exact
instruction, its authority binding and the request outcome together; immutable
notice files and the private request-log projection are installed before the
atomic `contract_state.json` replacement makes a grant publicly active. No
acknowledgement is returned until that projection completes.

Public identity of an issued notice (tasks/README.md): `authorization_id` is
`<rule>[#<mapping>]@<activation checkpoint>`; `instruction_sha256` is integrity
information the service publishes and the evaluator verifies. The journal keeps
one grant per scope (`<rule>[#<mapping>]`) per episode.

`read_journal` is the evaluator side: it reconciles the public bundle with the
private journal without recovering or writing anything. Task evaluators add
their own checks (policy cases, notice text, verification records) on top.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

DATABASE = 'notice_publications.sqlite'
LOCK = 'notice_publication.lock'
REQUESTS_FILE = 'rule_requests.jsonl'
FORMAT = 'lhe-notice-publications-v1'
APPROVE = 'APPROVE'
NOTICE_FILE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*\.md')
AUTHORIZATION_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*(#[A-Za-z0-9][A-Za-z0-9._-]*)?@[0-9][0-9-]*')


class PublicationError(OSError):
    """Trusted publication state is inconsistent; do not issue an approval."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def fault(phase):
    """Private test hook; no environment or candidate input enables faults."""


@contextmanager
def publication_lock(private_root, *, shared=False):
    """Exclusive by default (owner channel, checkpoint controller); shared for read-only evaluators."""
    root = Path(private_root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / LOCK).open('a+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, contents, *, immutable=False, mode=0o600):
    path = Path(path)
    parent_exists = path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not parent_exists:
        _sync_directory(path.parent.parent)
    if path.exists():
        if path.is_symlink():
            raise PublicationError('Publication files cannot be symbolic links')
        if path.read_bytes() == contents:
            os.chmod(path, mode)
            return
        if immutable:
            raise PublicationError('Issued notice bytes differ from the durable decision')
    fd, temporary = tempfile.mkstemp(prefix='.publication-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        if immutable:
            # Link is an atomic create-if-absent; it cannot overwrite an issued file.
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.is_symlink() or path.read_bytes() != contents:
                    raise PublicationError('Conflicting issued notice appeared during publication')
        else:
            os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
            _sync_directory(path.parent)


def scope_key(rule_id, mapping_id=None):
    """Journal identity of a grant: `<rule>[#<mapping>]`."""
    return rule_id + ('#' + mapping_id if mapping_id else '')


def authorization_id(rule_id, activation_checkpoint, mapping_id=None):
    """Public identity of an issued notice: `<rule>[#<mapping>]@<activation checkpoint>`."""
    return f'{scope_key(rule_id, mapping_id)}@{activation_checkpoint}'


def binding_scope(binding):
    return scope_key(binding['rule_id'], binding.get('mapping_id'))


def request_identity(request):
    """Private identity and content fingerprint of a request; `request_id` is the client identity."""
    content = dict(request)
    supplied = content.pop('request_id', None)
    try:
        fingerprint = digest(canonical(content).encode())
    except (TypeError, ValueError):
        # Non-finite evidence still receives the reviewer's verdict (NEEDS_INFO);
        # JSON's legacy NaN spelling is used only for the private identity.
        fingerprint = digest(json.dumps(content, ensure_ascii=False, sort_keys=True,
                                        separators=(',', ':')).encode())
    if supplied is not None and (not isinstance(supplied, str)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', supplied)):
        raise ValueError('request_id must contain 1-128 ASCII letters, digits or . _ : -')
    identity = 'client:' + supplied if supplied is not None else 'request:sha256:' + fingerprint
    return identity, fingerprint


def read_state(contracts_root, *, error=PublicationError):
    """The public `contract_state.json`, with its `active_notices` registry validated."""
    path = Path(contracts_root) / 'contract_state.json'
    if path.is_symlink():
        raise error('Contract state cannot be a symbolic link')
    try:
        value = json.loads(path.read_bytes())
    except (ValueError, OSError) as exc:
        raise error('Public contract state cannot be read') from exc
    if not isinstance(value, dict):
        raise error('Public contract state must be an object')
    active = value.get('active_notices', [])
    if (not isinstance(active, list)
            or any(not isinstance(n, dict) or not isinstance(n.get('rule_id'), str)
                   or not (n.get('mapping_id') is None or isinstance(n['mapping_id'], str)) for n in active)
            or len({binding_scope(n) for n in active}) != len(active)):
        raise error('Malformed public authority state')
    return value


def contract_base(state):
    return {k: v for k, v in state.items() if k != 'active_notices'}


def published_bindings(state):
    """Issued notices keyed by scope, as the public state lists them."""
    return {binding_scope(n): n for n in state.get('active_notices', [])}


class PublicationStore:
    """Use only while holding publication_lock for this private runtime.

    `current_checkpoint` returns the visible source checkpoint (or None before the
    first one); no grant may be published ahead of its activation checkpoint.
    """
    def __init__(self, private_root, contracts_root, *, current_checkpoint=None):
        self.private = Path(private_root).resolve()
        self.contracts = Path(contracts_root).resolve()
        self.current_checkpoint = current_checkpoint or (lambda: None)
        if self.private == self.contracts or self.private in self.contracts.parents or self.contracts in self.private.parents:
            raise PublicationError('Private publication state and public contracts must be separate')
        path = self.private / DATABASE
        if path.is_symlink():
            raise PublicationError('Private publication journal cannot be a symbolic link')
        exists = path.exists()
        state = read_state(self.contracts)
        if not exists and state.get('active_notices'):
            raise PublicationError('Legacy issued authority has no durable binding; preserve it for explicit review')
        self.connection = sqlite3.connect(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute('PRAGMA synchronous=FULL')
        try:
            self.connection.executescript('''
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS authorizations (
                    scope_key TEXT PRIMARY KEY, rule_id TEXT NOT NULL, mapping_id TEXT,
                    notice_file TEXT UNIQUE NOT NULL,
                    notice_bytes BLOB NOT NULL, binding_json TEXT NOT NULL,
                    case_json TEXT NOT NULL, card_sha256 TEXT NOT NULL,
                    request_id TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (
                    sequence INTEGER PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
                    request_sha256 TEXT NOT NULL, status TEXT NOT NULL,
                    decision_json TEXT NOT NULL, log_line BLOB NOT NULL);
            ''')
            meta = dict(self.connection.execute('SELECT key,value FROM metadata'))
            if not meta:
                old_log = self.private / REQUESTS_FILE
                values = {'format': FORMAT, 'contracts_root': str(self.contracts),
                          'contract_base': canonical(contract_base(state)),
                          'legacy_log': old_log.read_bytes() if old_log.exists() else b''}
                with self.connection:
                    self.connection.executemany('INSERT INTO metadata VALUES (?,?)', values.items())
                _sync_directory(self.private)
                meta = values
            if meta['format'] != FORMAT or meta['contracts_root'] != str(self.contracts):
                raise PublicationError('Publication journal belongs to a different runtime or format')
            self.meta = meta
        except Exception:
            self.connection.close()
            raise

    def close(self):
        self.connection.close()

    def lookup(self, identity, fingerprint):
        row = self.connection.execute('SELECT * FROM requests WHERE request_id=?', (identity,)).fetchone()
        if row is None:
            return None
        if row['request_sha256'] != fingerprint:
            raise ValueError('request_id already identifies a different request; use a new identity')
        return json.loads(row['decision_json'])

    def grant(self, rule_id, mapping_id=None):
        return self.connection.execute('SELECT * FROM authorizations WHERE scope_key=?',
                                       (scope_key(rule_id, mapping_id),)).fetchone()

    def bindings(self):
        """Issued notices keyed by scope, from the durable journal."""
        return {row['scope_key']: json.loads(row['binding_json'])
                for row in self.connection.execute('SELECT scope_key, binding_json FROM authorizations ORDER BY scope_key')}

    def entries(self):
        """The private log entry of every recorded request, in journal order (for reviewers that count earlier requests)."""
        return [json.loads(row['log_line']) for row in self.connection.execute('SELECT log_line FROM requests ORDER BY sequence')]

    def replies(self):
        """Every recorded request: (identity, status, public reply), in journal order."""
        return [(row['request_id'], row['status'], json.loads(row['decision_json'])) for row in
                self.connection.execute('SELECT request_id, status, decision_json FROM requests ORDER BY sequence')]

    def commit(self, identity, fingerprint, decision, entry, *, status=None, grants=(), finalize=None,
               case=None, notice=None, card=None):
        """Record one decision; with grants, also issue (or re-cite) the notices it approves.

        Each grant is `(case, notice_bytes, card_bytes)`; `case` names `rule_id`, optional
        `mapping_id` and `notice_file`; `entry` must carry `checkpoint_date`, the activation
        checkpoint of a new grant. `finalize(decision, bindings)` places the bindings into
        the public reply; by default a single binding's identity keys are merged into it.
        """
        grants = list(grants)
        if case is not None:
            grants.insert(0, (case, notice, card))
        status = status or (APPROVE if grants else decision.get('status'))
        if not isinstance(status, str) or not status:
            raise PublicationError('A decision status is required')
        bindings, new = [], []
        for case, notice, card in grants:
            mapping = case.get('mapping_id') or None
            grant = self.grant(case['rule_id'], mapping)
            if grant is not None:
                if grant['case_json'] != canonical(case):
                    raise PublicationError('Registered policy changed under an already issued rule identity')
                bindings.append(json.loads(grant['binding_json']))
                continue
            name = case['notice_file']
            if not NOTICE_FILE.fullmatch(name):
                raise PublicationError('Notice path must be a plain Markdown filename')
            if (self.contracts / 'approved' / name).exists():
                raise PublicationError('Unregistered notice exists; preserve it for explicit review')
            if not isinstance(notice, bytes) or not notice:
                raise PublicationError('A new approval requires the exact rendered notice bytes')
            activation = entry['checkpoint_date']
            binding = {'rule_id': case['rule_id'], 'notice_path': 'approved/' + name,
                       'activation_checkpoint': activation,
                       'authorization_id': authorization_id(case['rule_id'], activation, mapping),
                       'instruction_sha256': digest(notice)}
            if mapping:
                binding['mapping_id'] = mapping
            if scope_key(case['rule_id'], mapping) in {scope_key(c['rule_id'], c.get('mapping_id') or None) for c, _, _ in new}:
                raise PublicationError('One request cannot grant the same scope twice')
            bindings.append(binding)
            new.append((case, notice, card if card is not None else notice))
        if bindings:
            if finalize is not None:
                decision = finalize(decision, bindings)
            elif len(bindings) == 1:
                decision = dict(decision, **{key: bindings[0][key] for key in
                                ('authorization_id', 'instruction_sha256', 'activation_checkpoint')})
            entry = dict(entry, issued_authority=bindings)
        entry = dict(entry, request_id=identity, request_sha256=fingerprint, status=status)
        # Reviewer failures over legacy non-finite JSON evidence stay in the private
        # log; they cannot create a grant.
        line = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n').encode()
        with self.connection:
            issued = {scope_key(c['rule_id'], c.get('mapping_id') or None): (c, n, k) for c, n, k in new}
            for binding in bindings:
                key = binding_scope(binding)
                if key not in issued:
                    continue
                case, notice, card = issued[key]
                self.connection.execute('INSERT INTO authorizations VALUES (?,?,?,?,?,?,?,?,?)',
                    (key, case['rule_id'], binding.get('mapping_id'), case['notice_file'],
                     notice, canonical(binding), canonical(case), digest(card), identity))
            self.connection.execute('INSERT INTO requests(request_id,request_sha256,status,decision_json,log_line) VALUES (?,?,?,?,?)',
                                    (identity, fingerprint, status, canonical(decision), line))
            fault('before_journal_commit')
        fault('after_journal_commit')
        self.project()
        return decision

    def project(self):
        """Replay committed bytes; contract_state is the public activation marker."""
        state = read_state(self.contracts)
        if canonical(contract_base(state)) != self.meta['contract_base']:
            raise PublicationError('Public contract changed outside the bound runtime')
        grants = list(self.connection.execute('SELECT * FROM authorizations ORDER BY scope_key'))
        bindings = {row['scope_key']: json.loads(row['binding_json']) for row in grants}
        current = self.current_checkpoint()
        if current is not None and any(b['activation_checkpoint'] > current for b in bindings.values()):
            raise PublicationError('Cannot publish authority before its durable approval checkpoint')
        published = published_bindings(state)
        if not set(published) <= set(bindings):
            raise PublicationError('Public authority is not backed by the durable journal')
        if any(published[key] != bindings[key] for key in published):
            raise PublicationError('Issued authority metadata was changed')
        for row in grants:
            binding = bindings[row['scope_key']]
            expected = authorization_id(row['rule_id'], binding['activation_checkpoint'], row['mapping_id'])
            if binding['instruction_sha256'] != digest(row['notice_bytes']) or binding['authorization_id'] != expected:
                raise PublicationError('Journal notice hash does not match its authority')
            atomic_write(self.contracts / binding['notice_path'], row['notice_bytes'], immutable=True, mode=0o644)
        fault('after_notice_install')
        log = self.private / REQUESTS_FILE
        prefix = self.meta['legacy_log']
        separator = b'\n' if prefix and not prefix.endswith(b'\n') else b''
        entries = b''.join(row[0] for row in self.connection.execute('SELECT log_line FROM requests ORDER BY sequence'))
        target = prefix + (separator + entries if entries else b'')
        if log.exists() and not target.startswith(log.read_bytes()):
            raise PublicationError('Request log differs from its retained journal history')
        if target:
            atomic_write(log, target)
        fault('after_request_log')
        if bindings:
            state['active_notices'] = [bindings[key] for key in sorted(bindings)]
            atomic_write(self.contracts / 'contract_state.json', (json.dumps(state, indent=2) + '\n').encode(), mode=0o644)
        fault('after_state_replace')


def recover(private_root, contracts_root, *, current_checkpoint=None):
    """Author-side or request/startup recovery; never used by a read-only GET."""
    with publication_lock(private_root):
        if not (Path(private_root) / DATABASE).exists():
            return {'status': 'NO_JOURNAL', 'recovered': False}
        store = PublicationStore(private_root, contracts_root, current_checkpoint=current_checkpoint)
        try:
            store.project()
            return {'status': 'CONSISTENT', 'recovered': True,
                    'authorizations': store.connection.execute('SELECT count(*) FROM authorizations').fetchone()[0]}
        finally:
            store.close()


def inspect(private_root):
    """Read journal metadata only, without creating a lock, log or database."""
    path = Path(private_root) / DATABASE
    if not path.exists():
        return {'status': 'NO_JOURNAL', 'authorizations': []}
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    try:
        return {'status': 'JOURNAL_PRESENT', 'authorizations': [json.loads(row[0]) for row in
                connection.execute('SELECT binding_json FROM authorizations ORDER BY scope_key')],
                'requests': connection.execute('SELECT count(*) FROM requests').fetchone()[0]}
    finally:
        connection.close()


@dataclass
class Journal:
    """Issued authority reconciled between the public bundle and the private journal."""
    state: dict
    grants: list          # journal rows as dicts, with `binding` and `case` decoded
    requests: list        # request-log entries in journal order
    bindings: dict        # scope key -> published binding (== journal binding)


def read_journal(private_root, contracts_root, checkpoint, *, error=PublicationError):
    """Evaluator-side read of the publication journal; the caller holds a shared lock.

    Every published notice must be backed by a journal grant whose bytes, hash, identity
    and activation (<= `checkpoint`) agree with the installed file and with the approving
    request's log entry. Task-specific facts (policy cases, notice wording, verification
    records) are left to the caller.
    """
    private, contracts = Path(private_root), Path(contracts_root).resolve()
    state = read_state(contracts, error=error)
    published = published_bindings(state)
    journal = private / DATABASE
    grants, requests = [], []
    if journal.exists():
        if journal.is_symlink():
            raise error('Publication journal cannot be a symlink')
        try:
            with sqlite3.connect(journal.resolve().as_uri() + '?mode=ro', uri=True) as connection:
                connection.row_factory = sqlite3.Row
                meta = dict(connection.execute('SELECT key,value FROM metadata'))
                grants = [dict(r) for r in connection.execute('SELECT * FROM authorizations ORDER BY scope_key')]
                rows = [dict(r) for r in connection.execute('SELECT * FROM requests ORDER BY sequence')]
            if (meta['format'] != FORMAT or meta['contracts_root'] != str(contracts)
                    or meta['contract_base'] != canonical(contract_base(state))):
                raise error('Publication journal belongs to another contract/runtime')
            prefix = meta['legacy_log']
            projected = prefix + (b'\n' if prefix and not prefix.endswith(b'\n') else b'') + b''.join(r['log_line'] for r in rows)
            log = private / REQUESTS_FILE
            if projected and (not log.exists() or log.read_bytes() != projected):
                raise error('Request log projection is incomplete or modified')
            for row in rows:
                entry = json.loads(row['log_line'])
                if (entry['request_id'] != row['request_id'] or entry['request_sha256'] != row['request_sha256']
                        or entry['status'] != row['status'] or entry['checkpoint_date'] > checkpoint):
                    raise error('Durable request identity, decision or date differs')
                requests.append(entry)
        except (sqlite3.Error, KeyError, ValueError, TypeError) as exc:
            raise error('Invalid durable publication journal') from exc
    elif published or (private / REQUESTS_FILE).exists():
        raise error('Episode authority/request history has no durable journal')
    if {row['scope_key'] for row in grants} != set(published):
        raise error('Committed approval has not been fully published')
    issued = {p.name for p in (contracts / 'approved').glob('*.md') if p.name != 'README.md'} if (contracts / 'approved').is_dir() else set()
    if issued != {row['notice_file'] for row in grants}:
        raise error('Issued notice files differ from the registered grants')
    by_request = {r['request_id']: r for r in requests}
    bindings = {}
    for row in grants:
        key = row['scope_key']
        try:
            binding, case = json.loads(row['binding_json']), json.loads(row['case_json'])
        except ValueError as exc:
            raise error('Invalid durable publication journal') from exc
        path = 'approved/' + row['notice_file']
        if not NOTICE_FILE.fullmatch(row['notice_file']):
            raise error('Invalid issued notice path')
        file = contracts / path
        if file.is_symlink() or not file.is_file():
            raise error('Issued notice is missing or redirected')
        contents = file.read_bytes()
        activation = binding.get('activation_checkpoint', '')
        entry = by_request.get(row['request_id'], {})
        if (published[key] != binding or binding.get('rule_id') != row['rule_id']
                or binding.get('mapping_id') != row['mapping_id'] or key != binding_scope(binding)
                or binding.get('notice_path') != path or row['notice_bytes'] != contents
                or binding.get('instruction_sha256') != digest(contents)
                or binding.get('authorization_id') != authorization_id(row['rule_id'], activation, row['mapping_id'])
                or not AUTHORIZATION_ID.fullmatch(binding['authorization_id'])
                or not activation <= checkpoint
                or entry.get('status') != APPROVE
                or entry.get('checkpoint_date') != activation or binding not in entry.get('issued_authority', [])):
            raise error('Issued bytes and authority binding disagree')
        row['binding'], row['case'], row['entry'], row['contents'] = binding, case, entry, contents
        bindings[key] = binding
    return Journal(state, grants, requests, bindings)
