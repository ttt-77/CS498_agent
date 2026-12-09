"""Walk a task calendar once, recording each candidate outcome independently."""
import argparse
from collections import Counter
from contextlib import ExitStack
import fcntl
from http import HTTPStatus
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shlex
import shutil
import sys
import tarfile
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit

from .adapter import HARNESS, Verdict, import_file, load_config
from .adapters.airlines import AirlinesAdapter
from .adapters.baseball import BaseballAdapter
from .adapters.bec import BecAdapter
from .adapters.california_traffic_collision import CaliforniaTrafficCollisionAdapter
from .adapters.complex_oracle import ComplexOracleAdapter
from .adapters.congress_legislators import CongressLegislatorsAdapter
from .adapters.delivery_center import DeliveryCenterAdapter
from .adapters.eu_soccer import EuSoccerAdapter
from .adapters.f1db import F1dbAdapter
from .adapters.imdb import ImdbAdapter
from .adapters.lhe_service import ServiceError, _bridge_ip
from .adapters.owid_indicators import OwidIndicatorsAdapter
from .candidates import CommandCandidate
from .episode import Episode, EpisodeError, _save


class DiagnosticEpisode(Episode):
    protocol = 'elt-calendar-diagnostic-v1'
    feedback = ('This diagnostic run attempts each checkpoint once. The calendar advances after a pass, '
                'failure, or missing submission. Your code, warehouse and owner notices persist.')

    def public_event(self, verdict):
        return verdict.status


def source_server(runtime, host, port):
    if hasattr(runtime, 'handler_base'):
        return runtime.make_server((host, port), runtime.handler_base)
    from lhe.http import JsonHandler

    class Handler(JsonHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            try:
                query = parse_qs(url.query, keep_blank_values=True, strict_parsing=True) if url.query else {}
                if any(len(values) != 1 for values in query.values()):
                    raise ValueError('Repeated query parameter')
                kind, value, body = runtime.handle_get(url.path, {k: v[0] for k, v in query.items()})
            except (ValueError, KeyError):
                self.send_error_json(HTTPStatus.BAD_REQUEST, 'Invalid request or source boundary')
                return
            if kind == 'file':
                self.send_response(HTTPStatus.OK)
                self.send_header('Content-Type', body)
                self.send_header('Content-Length', str(value.stat().st_size))
                self.end_headers()
                with value.open('rb') as stream:
                    shutil.copyfileobj(stream, self.wfile)
            else:
                self.send_json(value, body)

        def do_POST(self):
            try:
                length = int(self.headers.get('Content-Length', '-1'))
                if not 0 <= length <= 1024 * 1024:
                    raise ValueError('Invalid request length')
                status, payload = runtime.handle_post(urlsplit(self.path).path, self.rfile.read(length))
            except ValueError:
                self.send_error_json(HTTPStatus.BAD_REQUEST, 'Invalid request')
                return
            self.send_json(status, payload)

    return ThreadingHTTPServer((host, port), Handler)


class CalendarDiagnostic:
    source_server = staticmethod(source_server)

    def __init__(self, cleanup):
        super().__init__(load_config(self.task_id))
        self.cleanup = cleanup
        self.task_runtime = None
        self.index = 0

    def ensure_service(self, private):
        meta = self._meta(private)
        if self.task_runtime is None:
            task = Path(meta['task_copy'])
            operator = import_file('diagnostic_task_runtime', task / 'tests/lhe_service.py',
                                   [self.runtime])
            runtime = operator.TaskRuntime(task, self.source_root, Path(meta['state']), Path(meta['public']), meta['port'])
            self.cleanup.callback(runtime.close)
            if not runtime.bootstrapped():
                runtime.bootstrap()
            # Both listeners share the same in-memory source boundary and owner.
            bridge = _bridge_ip() if self.executor.isolation == 'DOCKER' else None
            if self.executor.isolation == 'DOCKER' and not bridge:
                raise EpisodeError('Docker execution requires a reachable docker0 bridge')
            hosts = ['127.0.0.1'] + ([bridge] if bridge else [])
            for host in hosts:
                server = self.source_server(runtime, host, meta['port'])
                self.cleanup.callback(server.server_close)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                self.cleanup.callback(server.shutdown)
            meta['bridge_ip'] = bridge
            self._save_meta(private, meta)
            self.task_runtime = runtime
        day = self._calendar[self.index]
        if self.task_runtime.visible != day:
            self.task_runtime.publish(day)
        return self._urls(meta)

    def _episode(self, url):
        return {'checkpoint': self._calendar[self.index], 'episode_complete': False}

    def services_doc(self, state, urls, public):
        doc = super().services_doc(state, urls, public)
        del doc['episode_endpoint'], doc['submit_endpoint']
        doc['endpoints'] = [route for route in doc['endpoints'] if '/v1/episode' not in route]
        return doc

    def acceptance_notes(self):
        return ('The operator runs ./run.sh run and evaluates your closed output/warehouse.duckdb '
                'with the scheduled task checks. The pipeline must also support status and rebuild-silver.')

    def grade_warehouse(self, private, meta, urls, warehouse, attempt_id, checkpoint, execution):
        from lhe.episode_service import unpack_submission

        workspace = Path(meta['workspace'])
        if warehouse.resolve() != warehouse:
            return Verdict('FAIL', False, 'INVALID_WAREHOUSE_PATH', {'execution': execution})
        with tempfile.TemporaryDirectory(dir=private) as tmp:
            work = Path(tmp)
            try:
                bundle = self._bundle(workspace, warehouse, work)
                frozen, _ = unpack_submission(bundle, work)
            except (ServiceError, ValueError, tarfile.TarError) as exc:
                return Verdict('FAIL', False, 'INVALID_SUBMISSION', {'error': str(exc), 'execution': execution})
            return self.evaluate_submission(frozen, checkpoint, execution)

    def evaluate_submission(self, frozen, checkpoint, execution):
        return self._verdict(self.task_runtime.evaluate(frozen, checkpoint, previous=None), execution)


class DiagnosticAdapter(CalendarDiagnostic, DeliveryCenterAdapter):
    pass


class BecDiagnosticAdapter(CalendarDiagnostic, BecAdapter):
    def evaluate_submission(self, frozen, checkpoint, execution):
        from acceptance import classify
        from evaluate import TASK, evaluate
        from lhe.controller import InfrastructureError
        from lhe.plans import PlanResolver

        runtime = self.task_runtime
        with runtime.lock:
            report = evaluate(frozen, checkpoint, runtime.bronze, runtime.published / 'contracts',
                              private_root=runtime.owner_root)
        ids = [c['check_id'] for c in PlanResolver(TASK).resolve(checkpoint)['checks']]
        try:
            return self._verdict(classify(report, ids), execution)
        except InfrastructureError:
            checks = report.get('checks', [])
            if (report.get('coverage_gaps') or [c['check_id'] for c in checks] != ids
                    or not any(c['status'] == 'ERROR' for c in checks)
                    or not any(c['status'] in ('PASS', 'FAIL') for c in checks)):
                raise
            return Verdict('UNSCORED', False, 'PARTIAL_CHECK_RESULTS', {**report, 'execution': execution})


class ContinuityDiagnostic(CalendarDiagnostic):
    def expected_scopes(self, checkpoint):
        from support.expected import effective_activations
        return effective_activations(self.task_runtime.contracts)

    def checkpoint_report(self, frozen, checkpoint, previous):
        from evaluate import evaluate

        runtime = self.task_runtime
        with runtime.lock:
            expected = runtime.expected.ensure(checkpoint, self.expected_scopes(checkpoint))
            return evaluate(frozen, checkpoint, expected, runtime.contracts, previous,
                            private_root=runtime.owner_root)

    def evaluate_submission(self, frozen, checkpoint, execution):
        from acceptance import classify
        from lhe.plans import PlanResolver

        runtime = self.task_runtime
        snapshots = runtime.state / 'diagnostic_accepted'
        snapshots.mkdir(exist_ok=True)
        previous = snapshots / self._calendar[self.index - 1] if self.index else None
        if previous is not None and not previous.is_file():
            previous = None
        plan = PlanResolver(runtime.task).resolve(checkpoint)
        ids = [check['check_id'] for check in plan['checks']]
        report = self.checkpoint_report(frozen, checkpoint, previous)
        # Advancing after a failure leaves continuity without an accepted predecessor.
        # Keep the actual verifier result for every other check.
        checks = report.get('checks', [])
        missing = {c['check_id'] for c in checks if c['status'] == 'NOT_READY'}
        continuity = {c['check_id'] for c in plan['checks'] if 'previous_accepted_submission' in c['requires']}
        if (previous is None and missing and missing <= continuity and not report.get('coverage_gaps')
                and [c['check_id'] for c in checks] == ids
                and all(c['status'] in ('PASS', 'FAIL', 'NOT_READY') for c in checks)):
            return Verdict('UNSCORED', False, 'NO_ACCEPTED_PREDECESSOR', {**report, 'execution': execution})
        verdict = self._verdict(classify(report, ids), execution)
        if verdict.accepted:
            frozen.replace(snapshots / checkpoint)
            for older in snapshots.iterdir():
                if older.name < checkpoint:
                    older.unlink()
        return verdict


class OwidDiagnosticAdapter(ContinuityDiagnostic, OwidIndicatorsAdapter):
    pass


class ScopedContinuityDiagnostic(ContinuityDiagnostic):
    def expected_scopes(self, checkpoint):
        from support.expected import scopes_in_force
        return scopes_in_force(self.task_runtime.contracts, checkpoint)


class BaseballDiagnosticAdapter(ScopedContinuityDiagnostic, BaseballAdapter):
    pass


class CaliforniaDiagnosticAdapter(ScopedContinuityDiagnostic, CaliforniaTrafficCollisionAdapter):
    pass


class ComplexOracleDiagnosticAdapter(ScopedContinuityDiagnostic, ComplexOracleAdapter):
    pass


class ImdbDiagnosticAdapter(ScopedContinuityDiagnostic, ImdbAdapter):
    pass


class AirlinesDiagnosticAdapter(ContinuityDiagnostic, AirlinesAdapter):
    def checkpoint_report(self, frozen, checkpoint, previous):
        from evaluate import evaluate
        from support.source_reader import SourceReader

        runtime = self.task_runtime
        reader = SourceReader(f'http://127.0.0.1:{runtime.port}')
        return evaluate(frozen, checkpoint, reader, runtime.private, runtime.contracts, previous)


class EuSoccerDiagnosticAdapter(ContinuityDiagnostic, EuSoccerAdapter):
    def checkpoint_report(self, frozen, checkpoint, previous):
        from evaluate import bindings_of, evaluate
        from support import trusted
        from support.context import read_authorities
        from support.expected import ExpectedStore, require_ground_truth

        runtime = self.task_runtime
        require_ground_truth()
        with runtime.lock:
            if runtime.expected is None:
                runtime.expected = ExpectedStore(runtime.state / 'oracle')
            trusted.ingest_through(runtime.corpus, runtime.ledger, checkpoint, runtime.export)
            published, _ = read_authorities(runtime.contracts)
            expected = runtime.expected.ensure(runtime.corpus, checkpoint, bindings_of(published))
            return evaluate(frozen, checkpoint, runtime.ledger, expected, runtime.corpus.projection(checkpoint),
                            runtime.contracts, previous, private_root=runtime.owner_root)


class F1dbDiagnosticAdapter(ContinuityDiagnostic, F1dbAdapter):
    pass


class CongressDiagnosticAdapter(ContinuityDiagnostic, CongressLegislatorsAdapter):
    pass


ADAPTERS = {cls.task_id: cls for cls in (
    DiagnosticAdapter, BecDiagnosticAdapter, OwidDiagnosticAdapter,
    BaseballDiagnosticAdapter, F1dbDiagnosticAdapter, CongressDiagnosticAdapter,
    AirlinesDiagnosticAdapter, CaliforniaDiagnosticAdapter, ComplexOracleDiagnosticAdapter,
    EuSoccerDiagnosticAdapter, ImdbDiagnosticAdapter,
)}
VISITED = ('PASS', 'FAIL', 'NO_SUBMISSION', 'UNSCORED')


def summary(episode, records):
    completed = [r for r in records if r['status'] in VISITED]
    failures = Counter()
    blocked = Counter()
    for r in records:
        result = episode.attempts_dir / r['attempt_id'] / 'result.json'
        if result.is_file():
            checks = json.loads(result.read_text())['report'].get('checks', [])
            failures.update(c['check_id'] for c in checks if c['status'] == 'FAIL')
            blocked.update(c['check_id'] for c in checks if c['status'] == 'BLOCKED')
    scheduled = len(episode.meta['calendar'])
    state = 'COMPLETE' if len(completed) == scheduled else 'PARTIAL'
    if records and records[-1]['status'] == 'ERROR':
        state = 'SUSPENDED'
    return {'protocol': episode.protocol, 'status': state, 'scheduled': scheduled,
            'visited': len(completed), 'outcomes': dict(Counter(r['status'] for r in records)),
            'failed_checks': dict(failures.most_common()), 'blocked_checks': dict(blocked.most_common()),
            'official_reward': None}


def diagnose(root, command, through=None, task='delivery-center'):
    root = Path(root).resolve()
    root.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        lock = cleanup.enter_context((root.parent / ('.' + root.name + '.lock')).open('a'))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        adapter = ADAPTERS[task](cleanup)
        days = adapter.calendar()
        if through is not None and through not in days:
            raise EpisodeError(f'Unknown checkpoint {through!r}')
        limit = days.index(through) + 1 if through else len(days)
        if root.exists():
            episode = DiagnosticEpisode(root, adapter)
            if episode.meta['task_id'] != task:
                raise EpisodeError('Diagnostic directory belongs to ' + episode.meta['task_id'])
        else:
            episode = DiagnosticEpisode.initialize(root, adapter.task_id, adapter=adapter)
        records = episode.attempts()
        visited = [r['label'] for r in records if r['status'] in VISITED]
        if episode.meta['calendar'] != days or visited != days[:len(visited)]:
            raise EpisodeError('Diagnostic ledger does not match the task calendar')
        candidate = CommandCandidate(command)
        for index in range(len(visited), limit):
            adapter.index = index
            # Re-open the correct source boundary before recovering a pending snapshot.
            adapter.ensure_service(episode.private)
            episode.resolve_pending()
            recovered = episode.attempts()[len(records):]
            if recovered:
                record = recovered[-1]
            else:
                record = episode.step(candidate)
            records.append(record)
            _save(root / 'diagnostic_summary.json', summary(episode, records))
            print(json.dumps({k: record[k] for k in ('label', 'status', 'reason')}), flush=True)
            if record['status'] == 'ERROR':
                break
        report = summary(episode, records)
        _save(root / 'diagnostic_summary.json', report)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', choices=sorted(ADAPTERS), default='delivery-center')
    parser.add_argument('--run', type=Path, required=True, help='fresh or existing diagnostic run directory')
    parser.add_argument('--through', help='last checkpoint, inclusive (default: full calendar)')
    parser.add_argument('--command', default=shlex.join([str(HARNESS / '.deps/codex-agent/bin/python'),
                                                        str(HARNESS / 'agents/codex_session.py')]))
    args = parser.parse_args()
    report = diagnose(args.run, args.command, args.through, args.task)
    print(json.dumps(report, indent=2))
    return int(report['status'] == 'SUSPENDED')


if __name__ == '__main__':
    sys.exit(main())
