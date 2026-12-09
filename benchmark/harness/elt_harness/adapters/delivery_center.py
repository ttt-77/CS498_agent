"""Delivery Center adapter over the generic LHE episode service.

The trusted side is `lhe.episode_service` running the task's `tests/lhe_service.py` (the packaged
source service over six protocol families, the deterministic verified-source owner at
`POST /v1/owner/requests`, the check-catalog gate). The candidate interface follows the task
instruction: `ELT_SOURCE_URL`, `ELT_CONTRACTS_DIR`, `ELT_CHECKPOINT_FILE`, `ELT_OWNER_DIR` with
`DLC_*` aliases.
"""
from pathlib import Path
import json
import sys

from .lhe_service import LHEServiceAdapter
from .. import export

PROTOCOLS = {'relational_snapshot': 'file_drop', 'jsonl_file_drop': 'file_drop', 'json_reference_file': 'file_drop',
             'offset_batch_stream': 'event_stream', 'document_collection': 'document_collection',
             'paginated_registry_api': 'paginated_api'}

OWNER_CHANNEL = '''# Delivery Center owner channel

Requests may be filed as JSON files in the harness outbox or by
`POST {url}/v1/owner/requests`; both reach the same deterministic channel
(`verified-source`). Use the request schema in `contracts/owner_request.schema.json`
and the protocol in `contracts/owner_channel.md`: one issue per request with the source
table of the first witness, the affected fields, a description in your own words and the
witnesses (`{{source_id, values}}` with the exact original values). The owner publishes
no vocabulary of conditions; a ruling is selected only by the witnesses and their values.

Every witness is resolved against the served source; a verified condition is approved with
exactly the authored instruction, published under `contracts/approved/` and pinned in
`contracts/contract_state.json`. Decisions: APPROVE, COVERED (baseline rule or active
notice), NEEDS_INFO (with `missing_evidence`), DENY. A repeated identical request returns
the same reply.
'''


class DeliveryCenterAdapter(LHEServiceAdapter):
    task_id = 'delivery-center'
    engine = 'duckdb'
    service_module = 'lhe.episode_service'
    owner_request_path = '/v1/owner/requests'
    source_env_vars = ('ELT_SOURCE_URL', 'DLC_SOURCE_URL')
    contracts_env_vars = ('ELT_CONTRACTS_DIR', 'DLC_CONTRACTS_DIR')
    source_semantics = 'daily-releases-cumulative-through-checkpoint'

    def candidate_env(self, meta, urls, checkpoint, code_dir):
        env = super().candidate_env(meta, urls, checkpoint, code_dir)
        env['ELT_CHECKPOINT_FILE'] = env['DLC_CHECKPOINT_FILE'] = str(Path(meta['public']) / checkpoint / 'checkpoint.json')
        env['ELT_OWNER_DIR'] = env['DLC_OWNER_DIR'] = str(Path(code_dir).parent)
        return env

    def extra_read_only(self, meta, checkpoint, code_dir):
        return [str(Path(meta['public']) / checkpoint), str(Path(code_dir).parent)]

    def candidate_env_doc(self, urls, public):
        return {**super().candidate_env_doc(urls, public),
                'ELT_CHECKPOINT_FILE': '{public_dir}/checkpoint.json', 'DLC_CHECKPOINT_FILE': '{public_dir}/checkpoint.json',
                'ELT_OWNER_DIR': '{candidate_dir}', 'DLC_OWNER_DIR': '{candidate_dir}'}

    def source_units(self, state, current):
        units = []
        for unit in state.get('units', []):
            cursor = {k: unit[k] for k in ('offset_start', 'offset_end') if k in unit}
            units.append(export.unit(unit['unit_id'], unit['table'], unit['release'], current,
                                     PROTOCOLS.get(unit['protocol'], 'service'), cursor=cursor or None,
                                     record_count=unit.get('rows')))
        return units

    def services_doc(self, state, urls, public):
        return {**super().services_doc(state, urls, public),
                'endpoints': ['/v1/checkpoint', '/v1/files/<unit_id>', '/v1/stream/deliveries', '/v1/documents/stores',
                              '/v1/documents/stores/<_id>', '/v1/drivers', 'POST /v1/owner/requests',
                              '/v1/episode', 'POST /v1/episode/submit'],
                'owner_channel_doc': str(Path(public) / 'owner_channel.md')}

    def notices(self, contract_state):
        return [export.notice(n.get('authorization_id'), n.get('rule_id'), n.get('activation_checkpoint'),
                              n.get('instruction_sha256'), 'contracts/' + n['notice_path'],
                              mapping_id=n.get('mapping_id'), selection_kind='NOTICE')
                for n in contract_state.get('active_notices', [])]

    def owner_channel_text(self, urls, public):
        return OWNER_CHANNEL.format(url=urls['loopback'])

    def acceptance_notes(self):
        return ('When this session ends, the operator installs your code directory into the workspace, runs '
                '`./run.sh run` there with `ELT_SOURCE_URL`, `ELT_CHECKPOINT_FILE`, `ELT_CONTRACTS_DIR` and '
                '`ELT_OWNER_DIR` set, then submits `output/warehouse.duckdb` plus your code to the episode gate '
                'exactly as `lhe submit` would. The gate runs every check scheduled for the day (data contract '
                'types first, then grain and required values, source reconciliation, preservation, rule results '
                'and pipeline state); all must pass for ACCEPTED, otherwise the day stays fixed and you may retry. '
                'Close every DuckDB connection before the session ends (a leftover `.wal` is a failed attempt). '
                '`run.sh status` and `run.sh rebuild-silver` must also work.')

    # -- scripted owner requests (validation only) ------------------------------------------
    def scripted_requests(self, private, ctx):
        """Trusted witness reports for every scope required at this checkpoint without a notice yet.
        Built from the task's private evidence module over the membership list of its cleaning rules
        (never `solution/`); the ledger records that discovery was not the candidate's."""
        meta = self._meta(private)
        task = Path(meta['task_copy'])
        simulator = str(task / 'environment/simulator')
        if simulator not in sys.path:
            sys.path.insert(0, simulator)
        from delivery_center_simulator.corpus import Corpus                    # noqa: E402
        from delivery_center_simulator.evidence import Evidence   # noqa: E402
        scopes = json.loads((task / 'environment/simulator/cleaning_rules/lhe_scopes.json').read_text())['scopes']
        state = json.loads((Path(meta['contracts']) / 'contract_state.json').read_text())
        issued = {n['rule_id'] for n in state.get('active_notices', [])}
        required = [k for k, spec in scopes.items() if spec['required_from'] <= ctx.checkpoint and k not in issued]
        corpus = Corpus(self.source_root / 'daily-v1')
        evidence = Evidence(task / 'environment/simulator/cleaning_rules/membership.json',
                            Path(meta['state']) / 'bronze/warehouse.duckdb', corpus, ctx.checkpoint)
        requests = []
        try:
            for rule in required:
                found = evidence.witness(rule)
                if found is None:
                    continue
                table, source_id, values = found
                requests.append({'request_id': f'scripted-{ctx.checkpoint}-{rule}', 'checkpoint': ctx.checkpoint,
                                 'issues': [{'issue_id': 'i1', 'source': table, 'fields': sorted(values),
                                             'description': 'The witness shows a condition the contracts do not resolve.',
                                             'examples': [{'source_id': source_id, 'values': values}]}]})
        finally:
            evidence.close()
        return requests
