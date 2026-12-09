"""Brazilian E-Commerce adapter over the generic LHE episode service.

The trusted side is `lhe.episode_service` running the task's `tests/lhe_service.py`
(packaged source service, deterministic verified-source owner, check-catalog gate). The
candidate interface follows the task instruction: `BEC_SOURCE_URL`, `BEC_CHECKPOINT_FILE`,
`BEC_CONTRACTS_DIR`, `BEC_OWNER_DIR` (the harness candidate mailbox: `outbox/`, `inbox/`).
"""
from pathlib import Path
import json
import sys

from .lhe_service import LHEServiceAdapter
from .. import export

PROTOCOLS = {'relational': 'append_feed', 'kafka': 'event_stream', 'mongodb': 'document_collection',
             'rest': 'paginated_lookup', 'csv': 'file_drop'}

OWNER_CHANNEL = '''# Brazilian E-Commerce owner channel

Requests may be filed as JSON files in the harness outbox or by
`POST {url}/v1/owner/requests`; both reach the same deterministic channel
(`verified-source`). Use the request schema in `contracts/owner_request.schema.json`
and the protocol in `contracts/owner_channel.md`: one request carries up to eight
issues, each with the source, the affected fields, a description and original examples
taken from the visible source. The owner publishes no vocabulary of conditions; it
decides from the verified examples and the reported fields alone, and the wording of
the description selects nothing.

Every example is verified against the source; a verified condition is approved with
exactly the authored instruction, published under `contracts/approved/` and pinned in
`contracts/contract_state.json`. A condition a baseline rule of the contract covers
(`contracts/baseline_rules.json`) is answered COVERED. Decisions: APPROVE, COVERED,
NEEDS_INFO (with `missing_evidence`), DENY. Verified examples that show no condition with
a ruling are listed under `no_ruling`. A repeated identical request returns the same reply.
'''


class BecAdapter(LHEServiceAdapter):
    task_id = 'brazilian-e-commerce'
    engine = 'duckdb'
    service_module = 'lhe.episode_service'
    owner_request_path = '/v1/owner/requests'
    source_env_vars = ('ELT_SOURCE_URL', 'BEC_SOURCE_URL')
    contracts_env_vars = ('ELT_CONTRACTS_DIR', 'BEC_CONTRACTS_DIR')
    source_semantics = 'monthly-releases-cumulative-through-checkpoint'

    def candidate_env(self, meta, urls, checkpoint, code_dir):
        env = super().candidate_env(meta, urls, checkpoint, code_dir)
        env['ELT_CHECKPOINT_FILE'] = env['BEC_CHECKPOINT_FILE'] = str(Path(meta['public']) / checkpoint / 'checkpoint.json')
        env['ELT_OWNER_DIR'] = env['BEC_OWNER_DIR'] = str(Path(code_dir).parent)   # harness mailbox: outbox/, inbox/
        return env

    def extra_read_only(self, meta, checkpoint, code_dir):
        return [str(Path(meta['public']) / checkpoint), str(Path(code_dir).parent)]   # export + owner mailbox

    def candidate_env_doc(self, urls, public):
        return {**super().candidate_env_doc(urls, public),
                'ELT_CHECKPOINT_FILE': '{public_dir}/checkpoint.json', 'BEC_CHECKPOINT_FILE': '{public_dir}/checkpoint.json',
                'ELT_OWNER_DIR': '{candidate_dir}', 'BEC_OWNER_DIR': '{candidate_dir}'}

    def source_units(self, state, current):
        units = []
        for name, source in sorted(state.get('release', {}).get('sources', {}).items()
                                   if isinstance(state.get('release', {}).get('sources'), dict)
                                   else [(s['name'], s) for s in state.get('release', {}).get('sources', [])]):
            kind = source.get('kind')
            protocol = PROTOCOLS.get(kind, 'service')
            cursor = {k: v for k, v in source.items() if k in ('high_watermark', 'snapshot_id', 'partitions')}
            files = []
            if kind == 'csv':
                files = [(f['url'], f.get('sha256'), f.get('bytes')) for f in source.get('files', [])]
            units.append(export.unit(f'{name}/{current}', name, current, current, protocol,
                                     files, cursor=cursor or None,
                                     record_count=sum(f.get('row_count', 0) for f in source.get('files', [])) if kind == 'csv' else None))
        return units

    def services_doc(self, state, urls, public):
        return {**super().services_doc(state, urls, public),
                'endpoints': ['/v1/checkpoint', '/v1/release', '/v1/relational/<source>', '/v1/kafka/<source>',
                              '/v1/mongodb/<source>', '/v1/rest/<source>', '/v1/files/<id>',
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
                '`./run.sh run` there with `BEC_SOURCE_URL`, `BEC_CHECKPOINT_FILE`, `BEC_CONTRACTS_DIR` and '
                '`BEC_OWNER_DIR` set, then submits `output/warehouse.duckdb` plus your code to the episode gate '
                'exactly as `lhe submit` would. The gate runs every check scheduled for the month (data contract '
                'types and grain first, then source reconciliation, rule results, preservation and pipeline '
                'state); all must pass for ACCEPTED, otherwise the month stays fixed and you may retry. Close '
                'every DuckDB connection before the session ends (a leftover `.wal` is a failed attempt). '
                '`run.sh status` and `run.sh rebuild-silver` must also work.')

    # -- scripted owner requests (validation only) ------------------------------------------
    def scripted_requests(self, private, ctx):
        """Trusted witness reports for every scope the schedule requires at this checkpoint and that
        has no notice yet. Built with the task's author-only evidence helper; the ledger records
        that issue discovery was not the candidate's."""
        meta = self._meta(private)
        task = Path(meta['task_copy'])
        simulated_user = str(task / 'environment/simulator/simulated_user')
        if simulated_user not in sys.path:
            sys.path.insert(0, simulated_user)
        from bec_simulated_user.catalog import Catalog          # noqa: E402
        from bec_simulated_user.evidence import Evidence        # noqa: E402
        scopes = json.loads((task / 'environment/simulator/cleaning_rules/lhe_scopes.json').read_text())['scopes']
        state = json.loads((Path(meta['contracts']) / 'contract_state.json').read_text())
        issued = {n['rule_id'] + (f"#{n['mapping_id']}" if n.get('mapping_id') else '')
                  for n in state.get('active_notices', [])}
        required = [k for k, spec in scopes.items() if spec['required_from'] <= ctx.checkpoint and k not in issued]
        catalog = Catalog()
        evidence = Evidence(catalog.author)
        issues = []
        try:
            for n, key in enumerate(required, 1):
                rule, _, mapping = key.partition('#')
                card = catalog.scoped_card(rule, mapping or None)
                witness = evidence.example_for(card, ctx.checkpoint)
                if witness is None:
                    continue
                example = {'position': witness['position'],
                           'observed': {f: witness['values'][f] for f in card.fields if f in witness['values']}}
                issues.append({'issue_id': f'i{n}', 'source': card.source, 'fields': list(card.fields),
                               'description': 'The cited observations look inconsistent.',
                               'examples': [example]})
        finally:
            evidence.close()
        return [{'request_id': f'scripted-{ctx.checkpoint}-{i // 8 + 1}', 'checkpoint': ctx.checkpoint,
                 'issues': issues[i:i + 8]} for i in range(0, len(issues), 8)]
