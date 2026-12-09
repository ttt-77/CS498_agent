"""Generic harness adapter over an LHE episode service (profile continuous-source-verified).

A task on the LHE profile has one trusted HTTP process that serves the visible source,
the owner channel and the episode gate (`GET /v1/episode`, `POST /v1/episode/submit`)
backed by `lhe.controller.Controller` and the task's check catalog. This base class adds
what the harness protocol needs and the service does not provide:

  bootstrap    a private, pinned copy of the task (hard links) plus the asset lock over the
               release corpus (what `lhe.package` writes into a Harbor build)
  lifecycle    the service process on loopback (and the Docker bridge for the isolated executor)
  execute      the candidate's entry command in the persistent workspace
  submit       the same `warehouse.duckdb + code.tar` transport the `lhe` client uses, then
               the private report for the harness ledger
  publish      the elt-public-export-v1 view of the current checkpoint

Task-specific parts are small hooks a subclass overrides: the service module, the
candidate environment, the export units and services document, the owner channel text and
the notice list read from the contract state.
"""
from pathlib import Path
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

from ..adapter import TaskAdapter, Context, Verdict
from ..executors import build_executor
from .. import export

HERE = Path(__file__).resolve().parent
HARNESS = HERE.parents[1]
CODE_EXCLUDED_DIRS = {'.git', '.venv', 'venv', '__pycache__', 'node_modules', 'logs', 'output', '.harness'}
CODE_EXCLUDED_SUFFIXES = {'.duckdb', '.wal', '.pyc'}


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _bridge_ip():
    try:
        out = subprocess.run(['ip', '-4', 'addr', 'show', 'docker0'], capture_output=True, text=True).stdout
        return out.split('inet ')[1].split('/')[0] if 'inet ' in out else None
    except (IndexError, OSError):
        return None


def _sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


class ServiceError(RuntimeError):
    """The trusted service answered with an infrastructure status (not a candidate verdict)."""


class LHEServiceAdapter(TaskAdapter):
    task_id = 'lhe'
    engine = 'duckdb'
    service_module = 'lhe.episode_service'
    owner_request_path = '/v1/owner/requests'
    source_env_vars = ('ELT_SOURCE_URL',)
    contracts_env_vars = ('ELT_CONTRACTS_DIR',)
    owner_channel_template = '# Owner channel\n\nPOST {url}{owner_path} with the request schema in the contracts.\n'
    source_semantics = 'dated-releases-cumulative-through-checkpoint'

    def __init__(self, config):
        super().__init__(config)
        self.task_root = Path(config['task_root']).resolve()
        self.runtime = (HARNESS / config.get('runtime', 'lhe_runtime')).resolve()
        self.source_root = Path(config['source_root']).resolve()
        self.registry = json.loads((self.task_root / 'task_layout.json').read_text()) if (self.task_root / 'task_layout.json').is_file() else {}
        paths = self.registry.get('paths', {})
        self.assets_lock = config.get('assets_lock', paths.get('lhe_assets_lock', 'sources/assets.lock.json'))
        self.tools_from = self.registry.get('candidate', {}).get('tools')
        self.service_module = config.get('service_module', self.service_module)
        self.extra_pythonpath = []
        for extra in config.get('host_pythonpath', []):
            extra = Path(extra) if str(extra).startswith('/') else HARNESS / extra
            self.extra_pythonpath.append(str(extra))
            if str(extra) not in sys.path:
                sys.path.insert(0, str(extra))
        selected = os.environ.get('ELT_EXECUTOR')
        self.executor = build_executor(config.get('executor_' + selected) if selected else config.get('executor'))
        try:
            import tomllib
        except ModuleNotFoundError:          # Python 3.10: vendored tomli via host_pythonpath
            import tomli as tomllib
        task = tomllib.loads((self.task_root / 'task.toml').read_text())
        self._calendar = [s['name'] for s in task['steps']]
        if len(self._calendar) != len(set(self._calendar)):
            raise ValueError('task.toml declares duplicate steps')

    def calendar(self):
        return list(self._calendar)

    # -- private bookkeeping ------------------------------------------------------
    def _meta(self, private):
        return json.loads((Path(private) / 'harness.json').read_text())

    def _save_meta(self, private, meta):
        p = Path(private) / 'harness.json'
        p.write_text(json.dumps(meta, indent=2) + '\n')
        p.chmod(0o600)

    # -- HTTP helpers ----------------------------------------------------------------
    def _get(self, url, path, timeout=60):
        with urllib.request.urlopen(url + path, timeout=timeout) as r:
            return json.load(r)

    def _post_json(self, url, path, payload, timeout=120):
        req = urllib.request.Request(url + path, data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'}, method='POST')
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as exc:
            body = exc.read()
            try:
                return exc.code, json.loads(body)
            except ValueError:
                return exc.code, {'error': body.decode(errors='replace')}

    def _healthy(self, url):
        try:
            with urllib.request.urlopen(url + '/health', timeout=3) as r:
                return r.status == 200
        except OSError:
            return False

    # -- service lifecycle -------------------------------------------------------------
    def _service_env(self):
        parts = [str(self.runtime)] + self.extra_pythonpath
        if os.environ.get('PYTHONPATH'):
            parts.append(os.environ['PYTHONPATH'])
        env = {**os.environ, 'PYTHONPATH': ':'.join(parts), 'PYTHONDONTWRITEBYTECODE': '1'}
        env.pop('RULE_ADJUDICATOR', None)     # the task's own adjudicator profile; never a host override
        return env

    def _urls(self, meta):
        return {'loopback': f"http://127.0.0.1:{meta['port']}",
                'bridge': f"http://{meta['bridge_ip']}:{meta['port']}" if meta.get('bridge_ip') else None}

    def ensure_service(self, private, bootstrap_timeout=900):
        private = Path(private)
        meta = self._meta(private)
        if self.executor.isolation == 'DOCKER' and not meta.get('bridge_ip'):
            meta['bridge_ip'] = _bridge_ip()
            self._save_meta(private, meta)
        hosts = ['127.0.0.1'] + ([meta['bridge_ip']] if meta.get('bridge_ip') else [])
        logs = private / 'logs'
        logs.mkdir(mode=0o700, exist_ok=True)
        for host in hosts:
            url = f"http://{host}:{meta['port']}"
            if self._healthy(url):
                continue
            argv = [sys.executable, '-B', '-m', self.service_module, 'serve',
                    '--task', meta['task_copy'], '--release-root', str(self.source_root),
                    '--state', meta['state'], '--published', meta['public'],
                    '--host', host, '--port', str(meta['port'])]
            with (logs / f'service-{host}.log').open('ab') as log:
                proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        start_new_session=True, env=self._service_env(), cwd=str(self.runtime))
            meta = self._meta(private)
            meta.setdefault('service_pids', []).append(proc.pid)
            self._save_meta(private, meta)
            deadline = time.monotonic() + bootstrap_timeout       # first start bootstraps the private source state
            while not self._healthy(url):
                if proc.poll() is not None:
                    raise RuntimeError(f'{self.task_id} service exited during start-up; see {logs}/service-{host}.log')
                if time.monotonic() > deadline:
                    raise RuntimeError(f'{self.task_id} service did not become healthy on ' + url)
                time.sleep(0.25)
        return self._urls(meta)

    def stop_service(self, private):
        import signal
        meta = self._meta(private)
        marker = f"--task\0{meta['task_copy']}\0"
        for pid in meta.get('service_pids', []):
            try:
                cmdline = Path(f'/proc/{pid}/cmdline').read_bytes().decode(errors='replace')
            except OSError:
                continue
            if self.service_module in cmdline and marker in cmdline:      # still our service, not a reused pid
                try:
                    os.killpg(pid, signal.SIGTERM)
                except OSError:
                    pass

    # -- bootstrap -----------------------------------------------------------------------
    def _freeze_task(self, destination):
        """Private pinned copy of the task plus the asset lock `lhe.package` would write.

        Plain files are hard-linked (fast, read-only inputs). Database files are copied: a
        link shares the inode with the canonical package, so anything that opens the file
        for writing would mutate the package itself. Files this adapter writes are unlinked first.
        """
        def link_or_copy(src, dst):
            if Path(src).suffix.lower() in ('.sqlite', '.sqlite3', '.db', '.duckdb', '.wal'):
                shutil.copy2(src, dst)
            else:
                try:
                    os.link(src, dst)
                except OSError:          # e.g. EXDEV: run directory on another filesystem
                    shutil.copy2(src, dst)
        shutil.copytree(self.task_root, destination, copy_function=link_or_copy,
                        ignore=shutil.ignore_patterns('__pycache__', '.runtime'))
        files = {}
        for path in sorted(self.source_root.rglob('*')):
            if path.is_symlink():
                raise RuntimeError('Source assets cannot contain symlinks: ' + str(path))
            if path.is_file():
                files[str(path.relative_to(self.source_root))] = _sha256(path)
        policy = None
        if (self.source_root / 'manifest.json').is_file():
            policy = json.loads((self.source_root / 'manifest.json').read_text()).get('release_policy')
        lock = {'format': 'lhe-assets-v1', 'release_policy': policy, 'files': files}
        target = destination / self.assets_lock
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() or target.is_symlink():
            target.unlink()                      # never write through a hard link into the canonical package
        target.write_text(json.dumps(lock, indent=2) + '\n')

    def initialize(self, private, public, workspace, episode_id):
        private, public, workspace = Path(private), Path(public), Path(workspace)
        private.mkdir(mode=0o700)
        public.mkdir(mode=0o755)
        workspace.mkdir(mode=0o700)
        task_copy, state = private / 'task', private / 'state'
        self._freeze_task(task_copy)
        shutil.copyfile(self.task_root / 'instruction.md', public / 'instruction.md')
        if self.tools_from and (self.task_root / self.tools_from).is_dir():
            shutil.copytree(self.task_root / self.tools_from, public / 'tools')
            for tool in (public / 'tools').iterdir():
                if tool.is_file():
                    tool.chmod(0o755)
        # The service publishes contracts to <published>/contracts and the agent image links
        # /workspace/contracts to it; mirror that in the workspace, and beside it for older candidates.
        (workspace / 'contracts').symlink_to(public / 'contracts')
        sibling = workspace.parent / 'contracts'
        if not sibling.exists():
            sibling.symlink_to(public / 'contracts')
        meta = {'episode_id': episode_id, 'public': str(public), 'workspace': str(workspace),
                'task_copy': str(task_copy), 'state': str(state),
                'contracts': str(public / 'contracts'), 'visible': str(public / 'source'),
                'port': _free_port(), 'bridge_ip': _bridge_ip() if self.executor.isolation == 'DOCKER' else None,
                'stopped': False}
        self._save_meta(private, meta)
        self.ensure_service(private)                  # bootstraps private state and publishes the first checkpoint
        return self.context(private)

    # -- protocol operations -------------------------------------------------------------
    def _episode(self, url):
        return self._get(url, '/v1/episode')          # {'checkpoint': id|None, 'episode_complete': bool}

    def _episode_offline(self, meta):
        """Read the controller's committed prefix without the service (after stop)."""
        import sqlite3
        db = Path(meta['state']) / 'episode' / 'episode.sqlite'
        accepted = 0
        if db.is_file():
            with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as c:
                row = c.execute('SELECT accepted FROM progress').fetchone()
                accepted = row[0] if row else 0
        complete = accepted >= len(self._calendar)
        return {'checkpoint': None if complete else self._calendar[accepted], 'episode_complete': complete}

    def context(self, private):
        private = Path(private)
        meta = self._meta(private)
        if meta.get('stopped'):                       # never restart the service for a stopped episode
            urls, episode = self._urls(meta), self._episode_offline(meta)
        else:
            urls = self.ensure_service(private)
            episode = self._episode(urls['loopback'])
        complete = bool(episode['episode_complete'])
        current = episode['checkpoint'] or self._calendar[-1]
        index = self._calendar.index(current)
        public_dir = Path(meta['public']) / current
        if not meta.get('stopped') or not public_dir.is_dir():
            if meta.get('stopped'):
                raise RuntimeError('Stopped episode has no published export for ' + current)
            public_dir = self.publish(meta, urls, current, index, complete)
        extra = {'source_url': urls['loopback'], 'source_url_bridge': urls['bridge'],
                 'contracts': meta['contracts'], 'visible': meta['visible']}
        if (Path(meta['public']) / 'tools/lhe').is_file():
            extra['lhe_client'] = str(Path(meta['public']) / 'tools/lhe')
        return Context(episode_id=meta['episode_id'], checkpoint=current, checkpoint_index=index, label=current,
                       public_dir=str(public_dir), workspace=meta['workspace'], complete=complete,
                       stopped=bool(meta.get('stopped')), extra=extra)

    def report_issue(self, private, request):
        urls = self.ensure_service(private)
        status, body = self._post_json(urls['loopback'], self.owner_request_path, request)
        if status == 200:
            return body
        if status == 400:
            return {'status': 'REJECTED', 'reason': body.get('error', 'rejected')}
        raise ServiceError(f"owner channel unavailable ({status}): {body.get('error')}")

    def _attempt_dir(self, meta, attempt_id):
        return Path(meta['state']) / 'episode' / 'attempts' / attempt_id

    def _prior_report(self, meta, attempt_id):
        report = self._attempt_dir(meta, attempt_id) / 'report.json'
        return json.loads(report.read_text()) if report.is_file() else None

    # -- hooks ---------------------------------------------------------------------------
    def candidate_env(self, meta, urls, checkpoint, code_dir):
        source = urls['bridge'] if self.executor.isolation == 'DOCKER' else urls['loopback']
        env = {name: source for name in self.source_env_vars}
        env.update({name: meta['contracts'] for name in self.contracts_env_vars})
        return env

    def extra_read_only(self, meta, checkpoint, code_dir):
        return []

    def source_units(self, state, checkpoint):
        """Export units for the checkpoint; the default is one service unit over the whole boundary."""
        return [export.unit('service/' + checkpoint, 'source_service', checkpoint, checkpoint, 'service', cursor=state)]

    def candidate_env_doc(self, urls, public):
        """The task's own variable names, as a candidate session must export them to its pipeline.
        `{candidate_dir}` and `{public_dir}` are resolved by the session driver."""
        source = urls['bridge'] or urls['loopback']
        env = {name: source for name in self.source_env_vars}
        env.update({name: str(Path(public) / 'contracts') for name in self.contracts_env_vars})
        return env

    def services_doc(self, state, urls, public):
        return {'kind': 'http', 'url': urls['loopback'], 'url_from_docker': urls['bridge'],
                'env_var': self.source_env_vars[0], 'checkpoint_endpoint': '/v1/checkpoint',
                'episode_endpoint': '/v1/episode', 'submit_endpoint': 'POST /v1/episode/submit',
                'owner_endpoint': 'POST ' + self.owner_request_path,
                'candidate_env': self.candidate_env_doc(urls, public), 'state': state}

    def notices(self, contract_state):
        return []

    def owner_channel_text(self, urls, public):
        return self.owner_channel_template.format(url=urls['loopback'], owner_path=self.owner_request_path)

    def export_extra(self, contract_state):
        return {'contract_version': contract_state.get('contract_version'),
                'profile': 'continuous-source-verified', 'task_format': 'lhe-episode-v1'}

    # -- submit ----------------------------------------------------------------------------
    def submit(self, private, code_dir, attempt_id, checkpoint):
        private, code_dir = Path(private), Path(code_dir)
        meta = self._meta(private)
        prior = self._prior_report(meta, attempt_id)
        if prior is not None:                       # committed verdict; never rerun the pipeline
            return self._verdict(prior, None)
        urls = self.ensure_service(private)
        workspace = Path(meta['workspace'])
        self._sync_code(code_dir, workspace)
        env = self.candidate_env(meta, urls, checkpoint, code_dir)
        attempt_log = workspace / '.harness' / f'{attempt_id}.log'
        attempt_log.parent.mkdir(exist_ok=True)
        sibling = workspace.parent / 'contracts'
        read_only = [meta['contracts'], meta['visible']] + ([sibling] if sibling.exists() else [])
        read_only += [p for p in self.extra_read_only(meta, checkpoint, code_dir) if Path(p).exists()]
        execution = self.executor.run(workspace, self.config.get('candidate_command', './run.sh run'), env,
                                      read_only=read_only, timeout=self.config.get('execution_timeout', 1800),
                                      log=attempt_log)
        execution['isolation'] = self.executor.isolation
        if execution['returncode'] != 0:
            reason = 'PIPELINE_TIMEOUT' if execution['timed_out'] else 'PIPELINE_EXIT'
            return Verdict('FAIL', False, reason, {'execution': execution, 'log': str(attempt_log)})
        warehouse = workspace / 'output' / 'warehouse.duckdb'
        if not warehouse.is_file():
            return Verdict('FAIL', False, 'NO_WAREHOUSE', {'execution': execution, 'log': str(attempt_log)})
        if Path(str(warehouse) + '.wal').exists():      # the lhe client refuses this too
            return Verdict('FAIL', False, 'WAREHOUSE_NOT_CLOSED', {'execution': execution, 'log': str(attempt_log)})
        return self.grade_warehouse(private, meta, urls, warehouse, attempt_id, checkpoint, execution)

    def grade_warehouse(self, private, meta, urls, warehouse, attempt_id, checkpoint, execution):
        with tempfile.TemporaryDirectory(prefix='harness-submit-', dir=private) as work:
            bundle = self._bundle(Path(meta['workspace']), warehouse, Path(work))
            status, body = self._post_submission(urls['loopback'], bundle, attempt_id, checkpoint)
        if status == 200:
            report = self._prior_report(meta, attempt_id)
            if report is None:
                return Verdict('ERROR', False, 'EVALUATION_INFRASTRUCTURE',
                               {'error': 'receipt without a private report', 'receipt': body, 'execution': execution})
            return self._verdict(report, execution, receipt=body)
        if status == 400:
            raise ServiceError('submission rejected by the service: ' + str(body.get('error')))
        failure = self._attempt_dir(meta, attempt_id) / 'infrastructure-error.json'
        detail = json.loads(failure.read_text()) if failure.is_file() else body
        return Verdict('ERROR', False, 'EVALUATION_INFRASTRUCTURE', {'error': detail, 'execution': execution})

    def _bundle(self, workspace, warehouse, work):
        """warehouse.duckdb + code.tar, filtered exactly like `lhe submit`."""
        code = work / 'code.tar'
        with tarfile.open(code, 'w') as archive:
            total = 0
            for path in sorted(workspace.rglob('*')):
                relative = path.relative_to(workspace)
                if (path.is_symlink() or not path.is_file() or path == warehouse
                        or any(p in CODE_EXCLUDED_DIRS for p in relative.parts)
                        or path.suffix in CODE_EXCLUDED_SUFFIXES):
                    continue
                total += path.stat().st_size
                if total > 60 * 1024 * 1024:
                    raise ServiceError('Code exceeds 60 MiB; the workspace holds generated data')
                info = archive.gettarinfo(str(path), arcname=str(relative))
                info.uid = info.gid = 0
                info.uname = info.gname = ''
                info.mtime = 0
                with path.open('rb') as stream:
                    archive.addfile(info, stream)
        bundle = work / 'submission.tar'
        with tarfile.open(bundle, 'w') as archive:
            for name, path in [('warehouse.duckdb', warehouse), ('code.tar', code)]:
                info = archive.gettarinfo(str(path), arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ''
                info.mtime = 0
                with path.open('rb') as stream:
                    archive.addfile(info, stream)
        return bundle

    def _post_submission(self, url, bundle, attempt_id, checkpoint):
        from urllib.parse import urlencode
        query = urlencode({'attempt_id': attempt_id, 'checkpoint': checkpoint})
        with bundle.open('rb') as stream:
            req = urllib.request.Request(f'{url}/v1/episode/submit?{query}', data=stream, method='POST',
                                         headers={'Content-Type': 'application/x-tar',
                                                  'Content-Length': str(bundle.stat().st_size)})
            try:
                with urllib.request.urlopen(req, timeout=self.config.get('evaluation_timeout', 3600)) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as exc:
                body = exc.read()
                try:
                    return exc.code, json.loads(body)
                except ValueError:
                    return exc.code, {'error': body.decode(errors='replace')}

    def _verdict(self, report, execution, receipt=None):
        status = report.get('status')
        if status not in ('PASS', 'FAIL'):
            status = 'ERROR'
        failed = [c.get('check_id') for c in report.get('checks', [])
                  if isinstance(c, dict) and c.get('status') not in ('PASS', None)]
        reason = report.get('error') or (', '.join(str(f) for f in failed[:5]) if failed else None)
        detail = {**report, 'execution': execution}
        if receipt is not None:
            detail['receipt'] = receipt
        return Verdict(status, status == 'PASS', reason, detail)

    def _sync_code(self, code_dir, workspace):
        """Install the submitted snapshot into the persistent workspace; keep output/, state and contracts."""
        for item in code_dir.iterdir():
            if item.name in ('output', '.harness', 'contracts'):
                continue
            target = workspace / item.name
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            elif target.exists() or target.is_symlink():
                target.unlink()
            if item.is_dir():
                shutil.copytree(item, target, symlinks=True)
            else:
                shutil.copy2(item, target)
        entry = workspace / 'run.sh'
        if entry.is_file():
            entry.chmod(entry.stat().st_mode | 0o700)

    def stop(self, private):
        meta = self._meta(private)
        meta['stopped'] = True
        self._save_meta(private, meta)
        self.stop_service(private)

    # -- standard export ---------------------------------------------------------------------
    def publish(self, meta, urls, current, index, complete):
        public = Path(meta['public'])
        visible, contracts = Path(meta['visible']), Path(meta['contracts'])
        state = self._get(urls['loopback'], '/v1/checkpoint')
        units, deliveries = [], visible / 'batch_drops'
        if deliveries.is_dir():
            for delivery in sorted(p for p in deliveries.iterdir() if p.is_dir()):
                files = [(str(f.relative_to(deliveries)), export.sha(f), f.stat().st_size)
                         for f in sorted(delivery.rglob('*')) if f.is_file()]
                units.append(export.unit(f'batch/{delivery.name}', 'reservation_batch', delivery.name, delivery.name,
                                         'file_drop', [('deliveries/' + p, s, b) for p, s, b in files]))
        units += self.source_units(state, current)
        contract_state = json.loads((contracts / 'contract_state.json').read_text()) if (contracts / 'contract_state.json').is_file() else {}
        root = public / current
        export.write(root, episode_id=meta['episode_id'], checkpoint=current, checkpoint_index=index, label=current,
                     source_complete=complete, publication_id=f"{meta['episode_id']}:{current}",
                     source_semantics=self.source_semantics, instruction=public / 'instruction.md',
                     contracts=contracts, units=units, deliveries=deliveries if deliveries.is_dir() else None,
                     services=self.services_doc(state, urls, public), notices=self.notices(contract_state),
                     owner_channel=self.owner_channel_text(urls, public), extra=self.export_extra(contract_state))
        return root

    # -- candidate briefing -------------------------------------------------------------------
    def candidate_notes(self):
        notes = []
        for rel in self.config.get('candidate_documents', []):
            notes.append(f'### {rel}\n\n' + (self.task_root / rel).read_text())
        return '\n\n'.join(notes)

    def acceptance_notes(self):
        return ('When this session ends, the operator installs your code directory into the workspace, runs '
                f'`{self.config.get("candidate_command", "./run.sh run")}` there with the source service URL in '
                f'`{self.source_env_vars[0]}`, then submits `output/warehouse.duckdb` plus your code to the episode '
                'gate exactly as `lhe submit` would. The gate runs every check scheduled for the checkpoint; all must '
                'pass for ACCEPTED, otherwise the checkpoint stays fixed and you may retry. Close every DuckDB '
                'connection before the session ends (a leftover `.wal` is a failed attempt).')
