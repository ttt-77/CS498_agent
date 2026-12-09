"""California Traffic Collision adapter over the generic LHE episode service.

The trusted side is `lhe.episode_service` running the task's `tests/lhe_service.py` (the packaged
source service over the annual release corpus and the SWITRS codebook, the deterministic verified-source owner at
`POST /v1/owner/requests`, the check-catalog gate over the trusted author build). The candidate
interface follows the task instruction: `ELT_SOURCE_URL`, `ELT_CONTRACTS_DIR`,
`ELT_CHECKPOINT_FILE`, `ELT_OWNER_DIR`.
"""
from pathlib import Path
import json
import sys

from .lhe_service import LHEServiceAdapter
from .. import export

OWNER_CHANNEL = '''# California Traffic Collision owner channel

Requests may be filed as JSON files in the harness outbox or by
`POST {url}/v1/owner/requests`; both reach the same deterministic channel
(`verified-source`). Use the request schema in `contracts/owner_request.schema.json`
and the protocol in `contracts/owner_channel.md`: one issue per request with the source
table, the source column names, a description, and examples
(`{{raw_record_id, values}}`: `<delivery_id>:<row_number>` and the exact original cell text).
One request may list many rows of the same condition.

Every example is resolved against the released source; each verified scope is approved with
exactly its authored instruction, published under `contracts/approved/` and listed in
`contracts/contract_state.json`. Decisions: APPROVE, COVERED (notices in force),
NEEDS_INFO (with `missing_evidence`), DENY. A repeated identical request returns the same reply.
'''


class CaliforniaTrafficCollisionAdapter(LHEServiceAdapter):
    task_id = 'california-traffic-collision'
    engine = 'duckdb'
    service_module = 'lhe.episode_service'
    owner_request_path = '/v1/owner/requests'
    source_env_vars = ('ELT_SOURCE_URL',)
    contracts_env_vars = ('ELT_CONTRACTS_DIR',)
    source_semantics = 'retrospective-releases-cumulative-through-checkpoint'

    def candidate_env(self, meta, urls, checkpoint, code_dir):
        env = super().candidate_env(meta, urls, checkpoint, code_dir)
        env['ELT_CHECKPOINT_FILE'] = str(Path(meta['public']) / checkpoint / 'checkpoint.json')
        env['ELT_OWNER_DIR'] = str(Path(code_dir).parent)
        return env

    def extra_read_only(self, meta, checkpoint, code_dir):
        return [str(Path(meta['public']) / checkpoint), str(Path(code_dir).parent)]

    def candidate_env_doc(self, urls, public):
        return {**super().candidate_env_doc(urls, public),
                'ELT_CHECKPOINT_FILE': '{public_dir}/checkpoint.json', 'ELT_OWNER_DIR': '{candidate_dir}'}

    def source_units(self, state, current):
        # The visible units are listed by the checkpoint descriptor (`GET /v1/checkpoint`).
        return []

    def services_doc(self, state, urls, public):
        return {**super().services_doc(state, urls, public),
                'endpoints': ['/v1/checkpoint', '/v1/files/<path>', 'POST /v1/owner/requests', '/v1/episode', 'POST /v1/episode/submit'],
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
                'exactly as `lhe submit` would. The gate runs every check scheduled for the checkpoint (the relations '
                'and columns of the contract first, then keys and required values, source '
                'reconciliation, the content of every relation, rule results, continuity with the previous accepted '
                'warehouse and pipeline state); all must pass for ACCEPTED, otherwise the checkpoint stays fixed and '
                'you may retry. Close every DuckDB connection before the session ends (a leftover `.wal` is a failed '
                'attempt). `run.sh status` and `run.sh rebuild-silver` must also work.')

    # -- scripted owner requests (validation only) ------------------------------------------
    def scripted_requests(self, private, ctx):
        """Trusted witness reports for every scope available at this checkpoint without a notice yet.
        Built from the task's private evidence module over the released corpus (`Evidence.witness`, never the
        author build); the ledger records that discovery was not the candidate's."""
        meta = self._meta(private)
        task = Path(meta['task_copy'])
        simulator = task / 'environment/simulator'
        if str(simulator) not in sys.path:
            sys.path.insert(0, str(simulator))
        from ctc_simulator.corpus import Corpus          # noqa: E402
        from ctc_simulator.evidence import Evidence      # noqa: E402
        rules = simulator / 'cleaning_rules'
        scopes = json.loads((rules / 'lhe_scopes.json').read_text())['scopes']
        # The reviewer reads each accident year once per process; keep its reading for the next checkpoint.
        held = getattr(self, '_witness_evidence', None)
        if held is None or held[0] != str(task):
            held = self._witness_evidence = (str(task), Evidence(Corpus(self.source_root), rules, simulator / 'contract_releases'))
        evidence = held[1]
        state = json.loads((Path(meta['contracts']) / 'contract_state.json').read_text())
        issued = {n['rule_id'] + ('#' + n['mapping_id'] if n.get('mapping_id') else '') for n in state.get('active_notices', [])}
        requests = []
        for key, spec in sorted(scopes.items()):
            if spec['available_from'] > ctx.checkpoint or key in issued:
                continue
            found = evidence.witness(ctx.checkpoint, key)
            if found is None:
                continue
            requests.append({'request_id': f'scripted-{ctx.checkpoint}-{len(requests) + 1:03d}', 'checkpoint': ctx.checkpoint,
                             'issues': [{'issue_id': 'i1', 'source': found['source'], 'fields': found['fields'],
                                         'description': 'Condition observed in the visible source: ' + key,
                                         'examples': [{'raw_record_id': found['raw_record_id'], 'values': found['values']}]}]})
        return requests
