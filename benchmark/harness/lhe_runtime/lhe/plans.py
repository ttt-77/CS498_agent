"""Resolve checkpoint selections without executing a candidate or evaluator."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import sys
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

import yaml

from .policies import load_policy_cases

METHODS = {
    'data_contract', 'source_reconciliation', 'rule_result', 'preservation',
    'pipeline_state',
}
CONTEXTS = {
    'submission', 'source_boundary', 'public_contract', 'issued_notices',
    'previous_accepted_submission', 'submitted_pipeline', 'isolated_workspace',
    'external_fault_controller',
}


class PlanError(ValueError):
    """A malformed or incomplete static selection must not pass validation."""


class UniqueLoader(yaml.SafeLoader):
    """Reject duplicate configuration keys instead of silently overwriting."""


def unique_mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise PlanError(f'Duplicate or non-string configuration key: {key!r}')
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def require(condition, message):
    if not condition:
        raise PlanError(message)


def fields(value, required, label):
    require(isinstance(value, dict) and set(value) == set(required),
            f'{label}: expected exactly {sorted(required)}')


def strings(value, label, nonempty=False):
    require(isinstance(value, list) and all(isinstance(x, str) and x for x in value),
            f'{label}: expected a list of nonempty strings')
    require(len(value) == len(set(value)), f'{label}: duplicate entries')
    require(not nonempty or bool(value), f'{label}: empty list')
    return value


def checkpoint_id(value):
    require(isinstance(value, str) and re.fullmatch(r'\d{4}(?:-\d{2}(?:-\d{2})?)?', value),
            f'Invalid checkpoint identity: {value!r}')
    try:
        date.fromisoformat(value + '-01-01'[len(value) - 4:])
    except ValueError as exc:
        raise PlanError(f'Invalid checkpoint date: {value}') from exc
    return value


class PlanResolver:
    def __init__(self, task_root):
        self.root = Path(task_root).resolve()
        self.digests = {}
        task = tomllib.loads(self.read('task.toml').decode())
        require(isinstance(task.get('task'), dict), 'Missing task metadata')
        name = task['task'].get('name')
        require(isinstance(name, str) and re.fullmatch(r'[\w-]+/[\w-]+', name),
                'Expected org/task name')
        self.task_id = name.split('/')[1]
        steps = task.get('steps')
        require(isinstance(steps, list) and bool(steps), 'Missing ordered steps')
        require(all(isinstance(s, dict) and isinstance(s.get('name'), str) for s in steps),
                'Invalid step declaration')
        self.calendar = strings([checkpoint_id(s['name']) for s in steps], 'steps', True)
        require(len({len(x) for x in self.calendar}) == 1, 'Mixed checkpoint precision')
        require(self.calendar == sorted(self.calendar), 'Steps are out of order')
        # Component locations come from the package registry (elt-task-layout-v2) when present;
        # the defaults are the original airlines layout. The registry is bound into the plan.
        layout = {}
        if (self.root / 'task_layout.json').is_file():
            layout = json.loads(self.read('task_layout.json'))
        paths = layout.get('paths', {}) if isinstance(layout, dict) else {}
        self.scopes_path = paths.get('lhe_scopes', 'simulator/cleaning_rules/catalog.json')
        self.rules_root = str(Path(self.scopes_path).parent)
        self.catalog_path = paths.get('check_catalog', 'tests/check_catalog.yaml')
        self.steps_dir = paths.get('steps', 'steps')
        step_root = self.root / self.steps_dir
        actual = {p.name for p in step_root.iterdir() if p.is_dir()} if step_root.is_dir() else set()
        require(actual == set(self.calendar), 'Step directories differ from the declared calendar')
        policy = self.load(self.scopes_path)
        require(isinstance(policy, dict) and set(policy) - {'card_format'} == {'format', 'task_id', 'scopes'},
                "policy catalog: expected ['format', 'scopes', 'task_id'] (+ optional card_format)")
        require(policy['format'] == 'lhe-policy-scopes-v3' and policy['task_id'] == self.task_id,
                'Wrong policy format or task')
        self.scopes = policy['scopes']
        require(isinstance(self.scopes, dict), 'Invalid scope catalog')
        try:
            load_policy_cases(self.root / self.rules_root, task_id=self.task_id,
                              catalog_name=Path(self.scopes_path).name,
                              read=lambda path: self.read(self.rules_root + '/' + path))
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise PlanError(f'Invalid policy definition: {exc}') from exc
        for name in ('owner.md', 'adjudicator.json'):        # owner profile files, when the task has them
            if (self.root / self.rules_root / name).is_file():
                self.read(self.rules_root + '/' + name)
        for scope, spec in self.scopes.items():
            # `required_from: null` is an optional scope: a notice is issued on a verified report,
            # but no checkpoint requires it.
            for key in ('available_from', 'required_from'):
                if key == 'required_from' and spec[key] is None:
                    continue
                require(checkpoint_id(spec[key]) in self.calendar, f'{scope}: unknown activation checkpoint')
            require(spec['required_from'] is None or spec['available_from'] <= spec['required_from'], f'{scope}: required before available')
        self.catalog = self.load(self.catalog_path)
        fields(self.catalog, {'format', 'task_id', 'checks', 'bundles', 'coverage_gaps', 'context_files'}, 'check catalog')
        require(self.catalog['format'] == 'lhe-check-catalog-v2'
                and self.catalog['task_id'] == self.task_id, 'Wrong check catalog identity')
        for relative in strings(self.catalog['context_files'], 'context artifacts', True):
            require(relative.startswith(('environment/contracts/', 'tests/')), 'Invalid context artifact location')
            self.read(relative)
        self.checks, self.bundles = self.catalog['checks'], self.catalog['bundles']
        require(isinstance(self.checks, dict) and bool(self.checks), 'Empty check definitions')
        require(isinstance(self.bundles, dict), 'Invalid check bundles')
        for check_id, check in self.checks.items():
            self.validate_check(check_id, check)
        require(any(c['phase'] == 'schema_validation' for c in self.checks.values()),
                'At least one schema validation check is required')
        for bundle, members in self.bundles.items():
            strings(members, f'bundle {bundle}', True)
            require(set(members) <= set(self.checks), f'{bundle}: unknown check reference')
        gaps = self.catalog['coverage_gaps']
        require(isinstance(gaps, list), 'Invalid coverage gaps')
        for gap in gaps:
            fields(gap, {'id', 'reason'}, 'coverage gap')
            require(all(isinstance(v, str) and bool(v.strip()) for v in gap.values()), 'Empty coverage gap')
        strings([g['id'] for g in gaps], 'coverage gap IDs')
        self.common_inputs = dict(self.digests)

    def read(self, relative):
        require(isinstance(relative, str) and bool(relative) and not Path(relative).is_absolute(),
                'Artifact paths must be task-relative')
        path = (self.root / relative).resolve()
        require(path.is_relative_to(self.root) and path.is_file(), f'Missing or unsafe artifact: {relative}')
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        require(relative not in self.digests or self.digests[relative] == digest,
                f'Input changed while resolving: {relative}')
        self.digests[relative] = digest
        return data

    def load(self, relative):
        try:
            return yaml.load(self.read(relative), Loader=UniqueLoader)
        except yaml.YAMLError as exc:
            raise PlanError(f'Invalid document {relative}: {exc}') from exc

    def validate_check(self, identity, check):
        require(isinstance(identity, str) and re.fullmatch(r'[A-Za-z0-9_.#@-]+', identity),
                f'Invalid check identity: {identity}')
        fields(check, {'method', 'kind', 'phase', 'when', 'description', 'requires', 'expectation',
                       'implementation', 'migration_sources'}, identity)
        require(check['method'] in METHODS, f'{identity}: unknown method')
        require(check['kind'] == 'assertion', f'{identity}: unknown executor kind')
        require(check['phase'] in ('schema_validation', 'data_validation'),
                f'{identity}: unknown execution phase')
        if check['phase'] == 'schema_validation':
            require(check['method'] == 'data_contract' and check['when'] == {'kind': 'always'}
                    and 'previous_accepted_submission' not in check['requires'],
                    f'{identity}: schema validation must be an always-selected contract check')
        require(isinstance(check['description'], str) and bool(check['description'].strip()),
                f'{identity}: missing requirement description')
        strings(check['requires'], identity + ' contexts', True)
        require(set(check['requires']) <= CONTEXTS, f'{identity}: unknown context')
        when = check['when']
        require(isinstance(when, dict), f'{identity}: invalid applicability')
        if when.get('kind') == 'scope':
            fields(when, {'kind', 'scope'}, identity + ' applicability')
            require(when['scope'] in self.scopes, f'{identity}: unknown policy scope')
        else:
            fields(when, {'kind'}, identity + ' applicability')
            require(when['kind'] in ('always', 'previous_checkpoint', 'selected'),
                    f'{identity}: unknown applicability')
        expectation = check['expectation']
        fields(expectation, {'kind'}, identity + ' expectation')
        require(expectation['kind'] == 'zero_violations', f'{identity}: invalid expectation')
        implementation = check['implementation']
        require(isinstance(implementation, dict), f'{identity}: invalid implementation')
        if implementation.get('status') == 'PLANNED':
            fields(implementation, {'status', 'path'}, identity + ' implementation')
            require(implementation['path'] is None, f'{identity}: planned implementation has a path')
        else:
            fields(implementation, {'status', 'path', 'sha256'}, identity + ' implementation')
            require(implementation['status'] == 'IMPLEMENTED' and check['kind'] == 'assertion',
                    f'{identity}: only SQL assertions have an implemented executor')
            path = implementation['path']
            require(isinstance(path, str) and path.startswith('tests/') and path.endswith('.sql'),
                    f'{identity}: SQL must be a .sql file under tests/')
            raw = self.read(path)
            require(hashlib.sha256(raw).hexdigest() == implementation['sha256'], f'{identity}: SQL hash mismatch')
        require(isinstance(check['migration_sources'], list), f'{identity}: invalid migration references')
        for source in check['migration_sources']:
            fields(source, {'path', 'check'}, identity + ' migration reference')
            require(all(isinstance(v, str) and bool(v) for v in source.values()),
                    f'{identity}: invalid migration reference')
        # Migration references are provenance strings, never filesystem dependencies.

    def resolve(self, checkpoint):
        require(checkpoint in self.calendar, 'Unknown checkpoint')
        relative = f'{self.steps_dir}/{checkpoint}/tests/checks.yaml'
        selection = self.load(relative)
        fields(selection, {'format', 'task_id', 'checkpoint', 'required_scopes', 'include'}, 'selection')
        require(selection['format'] == 'lhe-checkpoint-selection-v1'
                and selection['task_id'] == self.task_id and selection['checkpoint'] == checkpoint,
                'Selection identity mismatch')
        required_scopes = strings(selection['required_scopes'], 'required scopes')
        expected_scopes = {s for s, spec in self.scopes.items() if spec['required_from'] is not None and spec['required_from'] <= checkpoint}
        require(set(required_scopes) == expected_scopes, 'Selection omits or activates a policy scope early')
        expanded = []
        for reference in strings(selection['include'], 'included checks', True):
            prefix, separator, name = reference.partition(':')
            require(bool(separator) and prefix in ('bundle', 'check'), f'Invalid selection reference: {reference}')
            registry = self.bundles if prefix == 'bundle' else self.checks
            require(name in registry, f'Unknown selection reference: {reference}')
            expanded.extend(self.bundles[name] if prefix == 'bundle' else [name])
        require(len(expanded) == len(set(expanded)), 'Duplicate expanded check identity')
        mandatory, permitted = set(), set()
        for identity, check in self.checks.items():
            when = check['when']
            active = (when['kind'] == 'always'
                      or when['kind'] == 'scope' and when['scope'] in expected_scopes
                      or when['kind'] == 'previous_checkpoint' and checkpoint != self.calendar[0])
            if active:
                mandatory.add(identity)
                permitted.add(identity)
            elif when['kind'] == 'selected':
                permitted.add(identity)
        chosen = set(expanded)
        require(not (mandatory - chosen), f'Missing required checks: {sorted(mandatory - chosen)}')
        require(not (chosen - permitted), f'Inapplicable checks selected: {sorted(chosen - permitted)}')
        require(bool(chosen), 'Empty expanded plan')
        result = {
            'format': 'lhe-resolved-plan-v1', 'task_id': self.task_id, 'checkpoint': checkpoint,
            'validation_status': 'VALID', 'execution_status': 'NOT_READY',
            'checkpoint_accepted': False, 'evaluation_executed': False,
            'required_scopes': sorted(expected_scopes), 'check_count': len(expanded),
            'method_counts': dict(sorted(Counter(self.checks[x]['method'] for x in expanded).items())),
            'checks': [{'check_id': x, **self.checks[x]} for x in expanded],
            'coverage_gaps': self.catalog['coverage_gaps'],
            'implementation_counts': dict(Counter(self.checks[x]['implementation']['status'] for x in expanded)),
            'readiness_blockers': ['Plan resolution alone does not execute a checkpoint. Use the packaged continuous episode entry for acceptance.'],
            'input_sha256': {**self.common_inputs, relative: self.digests[relative]},
        }
        result['plan_sha256'] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        return result

    def validate_all(self):
        plans = [self.resolve(day) for day in self.calendar]
        used = {c['check_id'] for p in plans for c in p['checks']}
        require(used == set(self.checks), f'Unscheduled catalog checks: {sorted(set(self.checks) - used)}')
        return {'validation_status': 'VALID', 'execution_status': 'NOT_READY',
                'checkpoint_accepted': False, 'evaluation_executed': False,
                'task_id': self.task_id, 'checkpoint_count': len(plans),
                'catalog_check_count': len(self.checks), 'coverage_gaps': self.catalog['coverage_gaps'],
                'checkpoints': [{key: p[key] for key in (
                    'checkpoint', 'check_count', 'required_scopes', 'method_counts', 'plan_sha256')}
                    for p in plans]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', type=Path, required=True)
    parser.add_argument('--checkpoint')
    parser.add_argument('--output', type=Path, help='Write a resolved plan/report outside the task package.')
    parser.add_argument('--require-ready', action='store_true', help='Exit 3: this plan-only command does not execute an episode.')
    args = parser.parse_args(argv)
    try:
        resolver = PlanResolver(args.task)
        report = resolver.resolve(args.checkpoint) if args.checkpoint else resolver.validate_all()
        code = 3 if args.require_ready else 0
    except (PlanError, OSError, ValueError, TypeError, KeyError) as exc:
        report = {'validation_status': 'INVALID', 'execution_status': 'NOT_READY',
                  'checkpoint_accepted': False, 'evaluation_executed': False, 'error': str(exc)}
        code = 2
    encoded = json.dumps(report, indent=2) + '\n'
    if args.output:
        target = args.output.resolve()
        if target.is_relative_to(args.task.resolve()):
            print('Plan reports must be outside the task package.', file=sys.stderr)
            return 2
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(encoded)
        except OSError as exc:
            print(f'Cannot write plan report: {exc}', file=sys.stderr)
            return 2
        print(json.dumps({k: v for k, v in report.items() if k not in ('checkpoints', 'checks', 'input_sha256')}))
    else:
        print(encoded, end='')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
