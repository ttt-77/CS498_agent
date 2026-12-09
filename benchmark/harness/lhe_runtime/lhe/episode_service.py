"""Trusted LHE episode service for any task that ships an LHE runtime module.

    python3 -m lhe.episode_service serve  --task T --release-root R --state S --published P --host H --port N
    python3 -m lhe.episode_service export --task T --release-root R --state S --published P --output F

The task's `task_layout.json` (elt-task-layout-v2) names, under `paths`:

    lhe_service_module   a Python file exporting `TaskRuntime` (default tests/lhe_service.py)
    lhe_assets_lock      the asset lock over the release root (default sources/assets.lock.json)

`TaskRuntime(task, release_root, state, published, port)` provides:

    bootstrapped() -> bool          private state already initialized
    bootstrap()                     first-time initialization (contracts, owner, first release)
    publish(checkpoint)             idempotent: make exactly this checkpoint visible
    evaluate(warehouse, checkpoint, previous) -> gate report (status PASS|FAIL, checks[...])
    close()
and serves the task's own endpoints in one of two ways:
    handle_get(path, query) -> ('json', status, payload) | ('file', Path, content_type)
    handle_post(path, body) -> (status, payload)
or  handler_base                    a BaseHTTPRequestHandler subclass that implements them
    make_server(address, handler_class) -> an HTTPServer carrying whatever the handler needs

This module adds what every task shares: the durable `lhe.controller.Controller`
(acceptance ledger, publication on acceptance, recovery), the episode endpoints
`GET /v1/episode` and `POST /v1/episode/submit` with the `lhe submit` transport,
`/health`, input binding (plans, programs, asset lock) and the trusted export.
The airlines task keeps its own `lhe.airlines_service`; this is the generic one.
"""
from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from urllib.parse import parse_qs, urlsplit

from lhe.controller import Controller, InfrastructureError, digest
from lhe.plans import PlanResolver


# A fuse against a runaway pipeline, not a task requirement. It has to stay well above the largest
# honest warehouse of any task (owid-indicators: 6.7 GiB for the reference candidate at its last checkpoint).
MAX_SUBMISSION_BYTES = 16 * 1024**3


def unpack_submission(archive, directory):
    """Accept two regular members; do not extract candidate paths or code."""
    import shutil
    with tarfile.open(archive, mode='r:') as bundle:
        members = bundle.getmembers()
        if (len(members) != 2 or {m.name for m in members} != {'warehouse.duckdb', 'code.tar'}
                or any(not m.isfile() for m in members)
                or any(m.name == 'code.tar' and m.size > 64 * 1024 * 1024 for m in members)):
            raise ValueError('Expected warehouse.duckdb and code.tar as regular files')
        for member in members:
            with bundle.extractfile(member) as source, (directory / member.name).open('wb') as target:
                shutil.copyfileobj(source, target)
    code = directory / 'code.tar'
    if code.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('Code archive exceeds 64 MiB')
    with tarfile.open(code, mode='r:') as archive:
        members = archive.getmembers()
        names = [m.name for m in members]
        if ('run.sh' not in names or len(names) != len(set(names)) or len(names) > 10000
                or any(not m.isfile() or Path(m.name).is_absolute() or '..' in Path(m.name).parts
                       for m in members)):
            raise ValueError('Code must include run.sh and only unique relative regular files')
    return directory / 'warehouse.duckdb', code

SUPPORTED_EPISODE = {
    'format': 'lhe-episode-v1', 'profile': 'continuous-source-verified',
    'calendar': 'task.toml', 'agent_workspace': '/workspace',
    'warehouse': '/workspace/output/warehouse.duckdb', 'pipeline_entrypoint': '/workspace/run.sh',
    'source_url': 'http://benchmark:8000',
    'submission': {'command': 'lhe submit', 'payload': 'closed-duckdb-and-code-archive', 'feedback': 'acceptance-only'},
    'progression': {'require_all_checks': True, 'retry_same_checkpoint': True,
                    'max_attempts': None, 'checkpoint_timeout_sec': None, 'episode_timeout_sec': None},
    'score': {'primary': 'accepted_checkpoints_over_scheduled_checkpoints', 'success': 'all_checkpoints_accepted'},
    'harbor': {'projection': 'single-trial-with-episode-service', 'checkpoint_owner': 'lhe-controller',
               'verifier': 'separate', 'result_transport': 'trusted-sidecar-artifact'},
}


def layout_paths(task):
    registry = task / 'task_layout.json'
    if not registry.is_file():
        return {}
    doc = json.loads(registry.read_text())
    return doc.get('paths', {}) if isinstance(doc, dict) else {}


def inputs(task, release):
    """Bind every input the episode depends on: plans, programs, assets."""
    resolver = PlanResolver(task)
    resolver.validate_all()
    if resolver.load('episode.yaml') != SUPPORTED_EPISODE:
        raise InfrastructureError('Unsupported episode profile; protocol changes require an adapter implementation')
    paths = layout_paths(task)
    lock_path = task / paths.get('lhe_assets_lock', 'sources/assets.lock.json')
    lock = json.loads(lock_path.read_text())
    for relative, expected in lock['files'].items():
        path = (release / relative).resolve()
        if not path.is_relative_to(release.resolve()) or not path.is_file() or digest(path) != expected:
            raise InfrastructureError('Source asset digest mismatch: ' + relative)
    plans = {day: resolver.resolve(day)['plan_sha256'] for day in resolver.calendar}
    programs = {}
    release_inside = release.resolve().is_relative_to(task.resolve())
    for prefix, root in [('task', task), ('runtime', Path(__file__).resolve().parent)]:
        for path in sorted(root.rglob('*')):
            if not path.is_file() or '__pycache__' in path.parts:
                continue
            if release_inside and prefix == 'task' and path.resolve().is_relative_to(release.resolve()):
                continue                       # the corpus is bound by the asset lock, not as a program
            programs[prefix + '/' + str(path.relative_to(root))] = digest(path)
    return resolver.calendar, {'asset_lock_sha256': digest(lock_path), 'programs': programs, 'plans': plans,
                               'profile': 'continuous-source-verified', 'service': 'lhe.episode_service'}


def load_runtime_class(task):
    relative = layout_paths(task).get('lhe_service_module', 'tests/lhe_service.py')
    path = (task / relative).resolve()
    if not path.is_relative_to(task.resolve()) or not path.is_file():
        raise InfrastructureError('Task runtime module missing: ' + relative)
    spec = importlib.util.spec_from_file_location('lhe_task_runtime', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.TaskRuntime


def open_runtime(task, release, state, published, port, *, initialize=False):
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    published.mkdir(parents=True, exist_ok=True)
    runtime = load_runtime_class(task)(task, release, state, published, port)
    if initialize and not runtime.bootstrapped():
        runtime.bootstrap()
    calendar, bindings = inputs(task, release)
    controller = Controller(state / 'episode', calendar, bindings, runtime.publish, runtime.evaluate)
    return runtime, controller


def serve(task, release, state, published, host, port):
    runtime, controller = open_runtime(task, release, state, published, port, initialize=True)
    base = getattr(runtime, 'handler_base', None) or BaseHTTPRequestHandler
    delegated = hasattr(runtime, 'handle_get')

    class Handler(base):
        def log_message(self, fmt, *args):      # quiet; the service log is for the operator
            sys.stderr.write('%s - - [%s] %s\n' % (self.address_string(), self.log_date_time_string(), fmt % args))

        def _send(self, status, payload):
            body = (json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str) + '\n').encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _error(self, status, message):
            self._send(status, {'error': message, 'status': int(status)})

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == '/health':
                self._send(HTTPStatus.OK, {'status': 'ok'})
                return
            if parsed.path == '/v1/episode':
                try:
                    self._send(HTTPStatus.OK, controller.status())
                except Exception:
                    self._error(HTTPStatus.SERVICE_UNAVAILABLE, 'Episode infrastructure unavailable')
                return
            if not delegated:
                super().do_GET()                     # the task's own handler serves its endpoints
                return
            try:
                query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True) if parsed.query else {}
                if any(len(v) != 1 for v in query.values()):
                    raise ValueError('Repeated query parameter')
                result = runtime.handle_get(parsed.path, {k: v[0] for k, v in query.items()})
            except (ValueError, KeyError) as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc)[:300] or 'Invalid request')
                return
            except Exception as exc:
                print(f'GET failure: {type(exc).__name__}: {exc}', file=sys.stderr)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, 'Source infrastructure unavailable')
                return
            if result[0] == 'file':
                _, path, content_type = result
                self.send_response(HTTPStatus.OK)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(path.stat().st_size))
                self.end_headers()
                with path.open('rb') as stream:
                    while block := stream.read(1048576):
                        self.wfile.write(block)
            else:
                _, status, payload = result
                self._send(status, payload)

        def do_POST(self):
            parsed = urlsplit(self.path)
            if parsed.path != '/v1/episode/submit':
                try:
                    length = int(self.headers.get('Content-Length', '-1'))
                    if not 0 <= length <= 1024 * 1024:
                        raise ValueError('Invalid request length')
                    if not delegated:
                        super().do_POST()            # e.g. the owner channel of a task handler
                        return
                    body = self.rfile.read(length)
                    status, payload = runtime.handle_post(parsed.path, body)
                except ValueError as exc:
                    self.close_connection = True
                    self._error(HTTPStatus.BAD_REQUEST, str(exc)[:300] or 'Invalid request')
                    return
                except Exception as exc:
                    print(f'POST failure: {type(exc).__name__}: {exc}', file=sys.stderr)
                    self._error(HTTPStatus.SERVICE_UNAVAILABLE, 'Owner infrastructure unavailable')
                    return
                self._send(status, payload)
                return
            try:
                query = parse_qs(parsed.query, strict_parsing=True)
                if set(query) != {'attempt_id', 'checkpoint'} or any(len(v) != 1 for v in query.values()):
                    raise ValueError('Supply one attempt_id and one checkpoint')
                length = int(self.headers.get('Content-Length', '-1'))
                if not 0 < length <= MAX_SUBMISSION_BYTES:
                    raise ValueError('Submission size must be between 1 byte and 16 GiB')
                with tempfile.TemporaryDirectory(prefix='upload-', dir=state) as work:
                    directory = Path(work)
                    archive = directory / 'submission.tar'
                    self.connection.settimeout(60)
                    with archive.open('wb') as stream:
                        remaining = length
                        while remaining:
                            block = self.rfile.read(min(1024 * 1024, remaining))
                            if not block:
                                raise ValueError('Incomplete submission upload')
                            stream.write(block)
                            remaining -= len(block)
                    self.connection.settimeout(None)
                    warehouse, code = unpack_submission(archive, directory)
                    receipt = controller.submit(query['attempt_id'][0], query['checkpoint'][0],
                                                digest(archive), warehouse, code)
                self._send(HTTPStatus.OK, receipt)
            except (ValueError, tarfile.TarError, TimeoutError) as exc:
                self.close_connection = True
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
            except Exception as exc:
                print(f'Submission infrastructure failure: {type(exc).__name__}: {exc}', file=sys.stderr)
                self._error(HTTPStatus.SERVICE_UNAVAILABLE, 'Episode infrastructure unavailable')

    factory = getattr(runtime, 'make_server', None)
    server = factory((host, port), Handler) if factory else ThreadingHTTPServer((host, port), Handler)
    print(json.dumps({'status': 'READY', 'port': server.server_port}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        runtime.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('serve', 'export'))
    parser.add_argument('--task', type=Path, default=Path(os.environ.get('LHE_TASK_ROOT', '/opt/lhe/task')))
    parser.add_argument('--release-root', type=Path, default=Path('/opt/releases'))
    parser.add_argument('--state', type=Path, default=Path('/state'))
    parser.add_argument('--published', type=Path, default=Path('/published'))
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--output', type=Path, default=Path('/trusted-export/episode.json'))
    args = parser.parse_args()
    if args.command == 'serve':
        serve(args.task.resolve(), args.release_root.resolve(), args.state.resolve(),
              args.published.resolve(), args.host, args.port)
    else:
        try:
            runtime, controller = open_runtime(args.task.resolve(), args.release_root.resolve(),
                                               args.state.resolve(), args.published.resolve(), args.port)
            report = controller.export()
            runtime.close()
        except Exception as exc:
            report = {'format': 'lhe-result-v1', 'status': 'INFRASTRUCTURE_ERROR', 'error': str(exc)}
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.output.with_suffix('.tmp')
        temporary.write_text(json.dumps(report, indent=2) + '\n')
        temporary.replace(args.output)


if __name__ == '__main__':
    main()
