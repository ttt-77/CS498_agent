"""OWID indicators adapter over the generic LHE episode service.

The trusted side is `lhe.episode_service` running the task's `tests/lhe_service.py` (the source service over the
release package of three producers with its source notes and reference editions, the live contract bundle with its
schema releases, the deterministic verified-source owner at `POST /v1/owner/requests`, the check-catalog gate over
the trusted author build). The task serves its endpoints through its own handler (`handler_base`). The candidate
interface follows the task instruction: `ELT_SOURCE_URL`, `ELT_CONTRACTS_DIR`, `ELT_CHECKPOINT_FILE`, `ELT_OWNER_DIR`.
"""
from pathlib import Path
import json
import sys

from .lhe_service import LHEServiceAdapter
from .. import export

OWNER_CHANNEL = '''# OWID indicators owner channel

Requests may be filed as JSON files in the harness outbox or by
`POST {url}/v1/owner/requests`; both reach the same deterministic channel
(`verified-source`). Use the request schema in `contracts/owner_request.schema.json`
and the protocol in `contracts/owner_channel.md`: one issue per request with the producer,
the delivered field names, a description in your own words, and up to 300 examples
(`{{raw_record_id, values}}` with the exact delivered text). Report every unresolved entity
label of a producer's release in one request. The owner publishes no vocabulary of
conditions; a ruling is selected only by the cited records and fields.

Every example is resolved against the released source; each verified scope is approved with
exactly its authored instruction, published under `contracts/approved/` and listed in
`contracts/contract_state.json`. Decisions: APPROVE, COVERED, NEEDS_INFO (with
`missing_evidence`), DENY. A repeated identical request returns the same reply.
'''


class OwidIndicatorsAdapter(LHEServiceAdapter):
    task_id = 'owid-indicators'
    engine = 'duckdb'
    service_module = 'lhe.episode_service'
    owner_request_path = '/v1/owner/requests'
    source_env_vars = ('ELT_SOURCE_URL',)
    contracts_env_vars = ('ELT_CONTRACTS_DIR',)
    source_semantics = 'current-release-of-each-producer-at-checkpoint'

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
                'endpoints': ['/v1/checkpoint', '/un-sdg/v1/release', '/un-sdg/v1/goals/<nn>/data.csv', '/un-sdg/v1/codes/units.csv',
                              '/un-sdg/v1/codes/dimensions.json', '/wdi/v1/release', '/wdi/v1/bulk/WDI_CSV.zip', '/imf-weo/v1/release',
                              '/imf-weo/v1/download/<file>', '/notes/v1/<source>.md', '/reference/v1/regions.yml',
                              'POST /v1/owner/requests', '/v1/episode', 'POST /v1/episode/submit'],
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
                'and columns of the schema release in force first, then keys and required values, source '
                'reconciliation, the content of every relation, rule results, continuity with the previous accepted '
                'warehouse and pipeline state); all must pass for ACCEPTED, otherwise the checkpoint stays fixed and '
                'you may retry. Close every DuckDB connection before the session ends (a leftover `.wal` is a failed '
                'attempt). `run.sh status` and `run.sh rebuild-silver` must also work.')

    # -- scripted owner requests (validation only) ------------------------------------------
    def scripted_requests(self, private, ctx):
        """Trusted witness reports for every scope available at this checkpoint without a notice yet: one request per
        producer with all its entity labels, one per rule under set review with all its scopes, one per other scope. Built from the task's private witness tool; the
        ledger records that discovery was not the candidate's."""
        meta = self._meta(private)
        task = Path(meta['task_copy'])
        simulator = str(task / 'environment/simulator')
        if simulator not in sys.path:
            sys.path.insert(0, simulator)
        from owid_indicators_simulator.corpus import Corpus            # noqa: E402
        from owid_indicators_simulator.witness import witnesses        # noqa: E402
        rules = task / 'environment/simulator/cleaning_rules'
        document = json.loads((rules / 'catalog.json').read_text())
        catalog, reviewed = document['scopes'], document.get('review_groups', {})
        state = json.loads((Path(meta['contracts']) / 'contract_state.json').read_text())
        issued = {n['rule_id'] + ('#' + n['mapping_id'] if n.get('mapping_id') else '') for n in state.get('active_notices', [])}
        due = {key for key, scope in catalog.items() if scope['available_from'] <= ctx.checkpoint and key not in issued}
        found = witnesses(Corpus(self.source_root), rules, ctx.checkpoint, due) if due else {}
        groups = {}
        for key in sorted(found):
            scope = catalog[key]
            group = ('entity', scope['source']) if scope['kind'] == 'entity' else ('review', scope['rule_id']) if scope['rule_id'] in reviewed else ('scope', key)
            groups.setdefault(group, []).append(found[key])
        requests = []
        for _group, items in sorted(groups.items()):
            requests.append({'request_id': f'scripted-{ctx.checkpoint}-{len(requests) + 1:03d}', 'checkpoint': ctx.checkpoint,
                             'issues': [{'issue_id': 'i1', 'source': items[0]['source'], 'fields': sorted({f for it in items for f in it['fields']}),
                                         'description': 'The cited records show a condition the contracts do not resolve.',
                                         'examples': [e for it in items for e in it['examples']]}]})
        return requests
