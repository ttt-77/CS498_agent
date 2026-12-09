"""Load one business definition per rule, with separate release and witness metadata."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re

import yaml

CARD_FORMAT = 'business-rule-v1'
CATALOG_FORMAT = 'lhe-policy-scopes-v3'


class CardLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    value = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in value:
            raise ValueError('Duplicate or non-string rule field')
        value[key] = loader.construct_object(value_node, deep=deep)
    return value


CardLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def parse_card(text):
    """The YAML header owns machine values; the body explains the business decision."""
    match = re.fullmatch(r'---\n(.*?)\n---\n(.+)', text, re.S)
    if not match:
        raise ValueError('Business rule needs a YAML header and a nonempty Markdown body')
    try:
        policy = yaml.load(match[1], Loader=CardLoader)
    except yaml.YAMLError as exc:
        raise ValueError('Invalid rule header') from exc
    required = {'kind', 'target_relation', 'finding_type', 'operation', 'row_disposition', 'parameters'}
    if not isinstance(policy, dict) or set(policy) != required:
        raise ValueError('Unexpected or missing business rule fields')
    if any(not isinstance(policy[k], str) or not policy[k].strip() for k in required - {'parameters'}):
        raise ValueError('Rule identifiers must be nonempty strings')
    params = policy['parameters']
    if not isinstance(params, dict):
        raise ValueError('Rule parameters must be an object')
    if policy['kind'] == 'flight':
        if (policy['target_relation'] != 'silver.flights' or policy['operation'] != 'SET_NULL'
                or policy['row_disposition'] != 'SILVER' or set(params) != {'status', 'column'}
                or params['column'] != 'actual_arrival'
                or not isinstance(params['status'], str) or not params['status']):
            raise ValueError('Unsupported flight rule operation or parameters')
    elif policy['kind'] == 'connection':
        minimum = params.get('minimum_connection_seconds')
        if (policy['target_relation'] != 'silver.itinerary_connections'
                or policy['operation'] != 'ROUTE_DERIVED_CONNECTION_TO_QUARANTINE'
                or policy['row_disposition'] != 'RULE_DIRECTED_QUARANTINE'
                or set(params) != {'minimum_connection_seconds'}
                or type(minimum) is not int or not 0 < minimum <= 86400):
            raise ValueError('Unsupported connection rule operation or parameters')
    else:
        raise ValueError('Unsupported business rule kind')
    body = match[2].strip()
    if not body.startswith('# ') or '{{' in body or '}}' in body:
        raise ValueError('Business explanation needs a title and no template placeholders')
    return policy, body


GENERIC_CARD_FORMAT = 'private-decision-card-v1'


def _checkpoint(value):
    """Daily (YYYY-MM-DD), monthly (YYYY-MM) or annual (YYYY) checkpoint identities, as the plan calendar allows."""
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}(?:-\d{2}(?:-\d{2})?)?', value):
        raise ValueError('Invalid policy checkpoint')
    date.fromisoformat(value + '-01-01'[len(value) - 4:])
    return value


def load_policy_cases(rules_root, *, read=None, task_id='airlines', catalog_name='catalog.json'):
    """The optional reader lets the plan resolver bind every policy input by hash.

    Two card formats: `business-rule-v1` (airlines: YAML header with a machine-checked
    operation, plus a source-witness verification registry) and `private-decision-card-v1`
    (plain Markdown decision cards; scopes may share a rule card, e.g. mapping scopes).
    """
    root = Path(rules_root).resolve()

    def read_file(relative):
        path = (root / relative).resolve()
        if Path(relative).is_absolute() or not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Missing or unsafe policy input: ' + relative)
        return read(relative) if read is not None else path.read_bytes()

    catalog = json.loads(read_file(catalog_name))
    if (set(catalog) - {'card_format'} != {'format', 'task_id', 'scopes'} or catalog['format'] != CATALOG_FORMAT
            or catalog['task_id'] != task_id or not isinstance(catalog['scopes'], dict)):
        raise ValueError('Invalid policy catalog')
    card_format = catalog.get('card_format', CARD_FORMAT)
    if card_format == GENERIC_CARD_FORMAT:
        return _generic_cases(catalog, read_file)
    if card_format != CARD_FORMAT:
        raise ValueError('Unsupported policy card format')
    verification = json.loads(read_file('verification.json'))
    if verification.get('schema_version') != 'source-witness-v1':
        raise ValueError('Unsupported evidence verification format')
    if set(verification) - {'author_only', 'schema_version', 'note'} != set(catalog['scopes']):
        raise ValueError('Policy and evidence registries have different rule identities')
    cases = []
    for rule, spec in catalog['scopes'].items():
        if (not re.fullmatch(r'[A-Z][A-Z0-9-]+', rule)
                or not isinstance(spec, dict) or set(spec) != {'available_from', 'required_from', 'card'}):
            raise ValueError('Invalid rule index entry')
        for key in ('available_from', 'required_from'):
            _checkpoint(spec[key])
        if spec['available_from'] > spec['required_from']:
            raise ValueError('Policy required before available')
        if not isinstance(spec['card'], str) or Path(spec['card']).name != rule + '.md':
            raise ValueError('Rule card identity differs from its index')
        policy, _ = parse_card(read_file(spec['card']).decode('utf-8'))
        witness = verification[rule]
        if not isinstance(witness, dict) or witness.get('kind') != policy['kind']:
            raise ValueError('Rule and evidence verification kinds disagree')
        count = witness.get('count_field')
        sources, allowed = witness.get('source_relations'), witness.get('allowed_fields')
        groups = witness.get('required_field_sets')
        if (not isinstance(count, str) or not count
                or any(not isinstance(v, list) or not v
                       or any(not isinstance(x, str) or not x for x in v) for v in (sources, allowed))
                or not isinstance(groups, list) or not groups
                or any(not isinstance(g, list) or not g
                       or any(not isinstance(x, str) or x not in allowed for x in g) for g in groups)):
            raise ValueError('Invalid witness verification fields')
        if policy['kind'] == 'flight' and not any({'status', policy['parameters']['column']} <= set(g) for g in groups):
            raise ValueError('Flight evidence must cover the rule predicate')
        cases.append({**policy, 'rule_id': rule, 'card': spec['card'], 'card_format': CARD_FORMAT,
                      'notice_file': rule + '.md', 'first_visible_checkpoint': spec['available_from'],
                      'effective_from_checkpoint': spec['required_from'],
                      'evidence_requirements': [count, 'representative_business_keys']})
    return cases


def _generic_cases(catalog, read_file):
    """Decision cards without a machine-checked operation: identity, calendar and a titled body."""
    cases = []
    for scope, spec in catalog['scopes'].items():
        if (not re.fullmatch(r'[A-Za-z0-9_.#-]+', scope)
                or not isinstance(spec, dict) or set(spec) != {'available_from', 'required_from', 'card'}):
            raise ValueError('Invalid rule index entry')
        _checkpoint(spec['available_from'])
        # `required_from: null` marks an optional scope (issued on report, never required).
        if spec['required_from'] is not None:
            _checkpoint(spec['required_from'])
            if spec['available_from'] > spec['required_from']:
                raise ValueError('Policy required before available')
        if not isinstance(spec['card'], str) or not spec['card'].endswith('.md'):
            raise ValueError('Rule card must be a Markdown file')
        body = read_file(spec['card']).decode('utf-8').strip()
        if not body.startswith('# '):
            raise ValueError('Decision card needs a title: ' + spec['card'])
        cases.append({'rule_id': scope, 'kind': 'decision', 'card': spec['card'], 'card_format': GENERIC_CARD_FORMAT,
                      'notice_file': scope + '.md', 'first_visible_checkpoint': spec['available_from'],
                      'effective_from_checkpoint': spec['required_from'],
                      'evidence_requirements': ['representative_business_keys']})
    return cases
