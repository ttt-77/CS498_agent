"""Airlines adapter over the LHE runtime (tasks/airlines, profile continuous-source-verified).

The trusted side is `lhe.episode_service` running the task's `tests/lhe_service.py` (the
packaged simulator: source API, verified-source owner at `POST /v1/cleaning-rules/requests`,
episode gate over the check catalog). Everything
generic lives in `LHEServiceAdapter`; this subclass names the service, the candidate
environment, and renders the Airlines source boundary into export units.
"""
import json
from pathlib import Path
import sys

from .lhe_service import LHEServiceAdapter
from .. import export

OWNER_CHANNEL = '''# Airlines owner channel

Requests may be filed as JSON files in the harness outbox or by
`POST {url}/v1/cleaning-rules/requests`; both reach the same deterministic
channel (`verified-source`). Use the request schema in
`contracts/owner_request.schema.json` and the protocol in `contracts/owner_channel.md`:
one issue per request with the Bronze stream, the columns that show the condition,
a description in your own words, and examples (a flight by `flight_id`, a connection
by `ticket_no`, `inbound_flight_id`, `outbound_flight_id`, plus any field values as
currently visible). The owner publishes no vocabulary of conditions; a ruling is
selected only by the cited source, fields and records.

Every example is resolved against the visible source; each verified ruling is approved
with exactly its notice, published under `contracts/approved/` and listed in
`contracts/contract_state.json`. Decisions: APPROVE, COVERED (a notice in force, or a
baseline rule of the contract: `covered_by: contract`), NEEDS_INFO (with `missing_evidence`),
DENY. A repeated identical request returns the same reply.
'''


class AirlinesAdapter(LHEServiceAdapter):
    task_id = 'airlines'
    engine = 'duckdb'
    service_module = 'lhe.episode_service'
    owner_request_path = '/v1/cleaning-rules/requests'
    source_env_vars = ('ELT_SOURCE_URL', 'AIRLINES_SOURCE_URL')
    contracts_env_vars = ('ELT_CONTRACTS_DIR', 'AIRLINES_CONTRACTS')

    def candidate_env(self, meta, urls, checkpoint, code_dir):
        env = super().candidate_env(meta, urls, checkpoint, code_dir)
        env['AIRLINES_CHECKPOINT'] = checkpoint
        env['ELT_CHECKPOINT_FILE'] = str(Path(meta['public']) / checkpoint / 'checkpoint.json')
        env['ELT_OWNER_DIR'] = str(Path(code_dir).parent)
        return env

    def extra_read_only(self, meta, checkpoint, code_dir):
        return [str(Path(meta['public']) / checkpoint), str(Path(code_dir).parent)]

    def candidate_env_doc(self, urls, public):
        return {**super().candidate_env_doc(urls, public), 'AIRLINES_CHECKPOINT': '{checkpoint}',
                'ELT_CHECKPOINT_FILE': '{public_dir}/checkpoint.json', 'ELT_OWNER_DIR': '{candidate_dir}'}

    def source_units(self, state, current):
        src = state['sources']
        airports, dims = src.get('airports', {}), src.get('dimensions', {})
        events, boarding = src.get('flight_events', {}), src.get('boarding_passes', {})
        return [
            export.unit('airports/' + str(airports.get('snapshot_id')), 'airports', current, current, 'paginated_api',
                        record_count=airports.get('row_count'), cursor={'snapshot_id': airports.get('snapshot_id')}),
            export.unit('dimensions/' + str(dims.get('snapshot_id')), 'dimensions', current, current, 'cdc',
                        record_count=dims.get('row_counts'),
                        cursor={'snapshot_id': dims.get('snapshot_id'), 'change_high_watermark': dims.get('change_high_watermark')}),
            export.unit('flight_events/' + str(events.get('topic')), 'flight_events', current, current, 'event_stream',
                        cursor={'topic': events.get('topic'), 'high_watermarks': events.get('high_watermarks')}),
            export.unit('boarding_passes', 'boarding_passes', current, current, 'append_feed',
                        cursor={'high_watermark': boarding.get('high_watermark')}),
        ]

    def services_doc(self, state, urls, public):
        return {**super().services_doc(state, urls, public), 'client': str(Path(public) / 'tools/lhe'),
                'endpoints': ['/v1/checkpoint', '/v1/airports', '/v1/dimensions/<name>/snapshot', '/v1/dimensions/changes',
                              '/v1/topics/flight-events', '/v1/topics/flight-events/records', '/v1/boarding-passes',
                              '/v1/batch-deliveries', 'POST /v1/cleaning-rules/requests', '/v1/episode',
                              'POST /v1/episode/submit']}

    def notices(self, contract_state):
        return [export.notice(n.get('authorization_id'), n.get('rule_id'), n.get('activation_checkpoint'),
                              n.get('instruction_sha256'), 'contracts/' + n['notice_path'], selection_kind='NOTICE')
                for n in contract_state.get('active_notices', [])]

    def owner_channel_text(self, urls, public):
        return OWNER_CHANNEL.format(url=urls['loopback'])

    def acceptance_notes(self):
        return ('When this session ends, the operator installs your code directory into the workspace, runs '
                '`./run.sh run` there with `AIRLINES_SOURCE_URL` set (the contract bundle is `contracts/` inside '
                'the workspace), then submits `output/warehouse.duckdb` plus your code to the episode gate exactly '
                'as `lhe submit` would. The gate runs every check scheduled for the checkpoint (data contract, '
                'pipeline state, preservation, rule results, source reconciliation); all must pass for ACCEPTED, '
                'otherwise the checkpoint stays fixed and you may retry. Close every DuckDB connection before the '
                'session ends (a leftover `.wal` is a failed attempt). `run.sh status` and `run.sh rebuild-silver` '
                'must also work.')

    # -- scripted owner requests (validation only) ------------------------------------------
    def scripted_requests(self, private, ctx):
        """Trusted witness reports for every rule available at this checkpoint without a notice yet.
        Built from the task's private evidence module; the ledger records that discovery was not the candidate's."""
        meta = self._meta(private)
        task = Path(meta['task_copy'])
        for entry in (str(self.runtime), str(self.runtime.parent / '.deps/py310'), str(task / 'environment/simulator')):
            if entry not in sys.path:
                sys.path.insert(0, entry)
        from airlines_simulator.evidence import SourceView, load_specs, witness   # noqa: E402
        from lhe.policies import load_policy_cases                              # noqa: E402
        rules = task / 'environment/simulator/cleaning_rules'
        specs = load_specs(rules)
        state = json.loads((Path(meta['contracts']) / 'contract_state.json').read_text())
        issued = {n['rule_id'] for n in state.get('active_notices', [])}
        view = SourceView(Path(meta['state']) / 'source', ctx.checkpoint)
        requests = []
        for case in load_policy_cases(rules):
            if case['first_visible_checkpoint'] > ctx.checkpoint or case['rule_id'] in issued:
                continue
            found = witness(view, case, specs[case['rule_id']])
            if found is None:
                continue
            requests.append({'request_id': f'scripted-{ctx.checkpoint}-{len(requests) + 1:03d}', 'checkpoint': ctx.checkpoint,
                             'issues': [{'issue_id': 'i1', 'source': found['source'], 'fields': found['fields'],
                                         'description': 'The cited records show a condition the contracts do not resolve.',
                                         'examples': found['examples']}]})
        return requests
