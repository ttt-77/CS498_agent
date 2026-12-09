"""Adapter interface between the harness and one task's trusted controller."""
from dataclasses import dataclass, field, asdict
from pathlib import Path
import importlib.util
import json
import os
import sys

HARNESS = Path(__file__).resolve().parents[1]
TASKS = HARNESS / 'tasks'


@dataclass
class Context:
    """Candidate-safe projection of the current episode state."""
    episode_id: str
    checkpoint: object          # native value: int year, 'YYYY-MM', ...
    checkpoint_index: int
    label: str
    public_dir: str
    workspace: str
    complete: bool
    stopped: bool
    extra: dict = field(default_factory=dict)

    def public(self):
        return asdict(self)


@dataclass
class Verdict:
    """Private acceptance result. Only ACCEPTED/HELD/SUSPENDED reaches the candidate."""
    status: str                 # PASS | FAIL | ERROR
    accepted: bool
    reason: str = None
    report: dict = field(default_factory=dict)

    @property
    def public_status(self):
        return {'PASS': 'ACCEPTED', 'FAIL': 'HELD'}.get(self.status, 'SUSPENDED')


class TaskAdapter:
    task_id = 'abstract'
    engine = 'sqlite'

    def __init__(self, config):
        self.config = config

    def calendar(self):
        raise NotImplementedError

    def index_of(self, checkpoint):
        return self.calendar().index(checkpoint)

    def initialize(self, private, public, workspace, episode_id):
        raise NotImplementedError

    def context(self, private):
        raise NotImplementedError

    def report_issue(self, private, request):
        raise NotImplementedError

    def submit(self, private, code_dir, attempt_id, checkpoint):
        raise NotImplementedError

    def stop(self, private):
        raise NotImplementedError

    def scripted_requests(self, private, ctx):
        """Validation-only owner requests built from trusted witnesses. Not agent behavior."""
        return []

    def candidate_notes(self):
        return ''

    def acceptance_notes(self):
        """How the operator turns the candidate's code directory into a verdict (for SESSION.md)."""
        return ('When this session ends, the operator runs your `pipeline.py --request <json>` in a '
                'confined worker, snapshots the output database and evaluates it.')

    @property
    def candidate_entry(self):
        return self.config.get('candidate_entry', 'pipeline.json')


def available_tasks():
    return sorted(p.stem for p in TASKS.glob('*.json'))


def load_config(task_id):
    path = TASKS / (task_id + '.json')
    if not path.is_file():
        raise ValueError(f'Unknown task {task_id!r}; available: {available_tasks()}')
    config = json.loads(path.read_text())
    if config.get('format') != 'elt-harness-task-v1' or config.get('task_id') != task_id:
        raise ValueError('Invalid task registration: ' + str(path))
    for key in ('task_root', 'source_root'):
        if config.get(key):
            config[key] = str(resolve_path(config[key]))
    code = config.get('scripted_reference_code')
    if code:                      # inside the task package unless it points out of it (`../archive/...`)
        path = Path(code)
        if path.is_absolute() or path.parts[:1] == ('..',):
            config['scripted_reference_code'] = str(resolve_path(code))
        else:
            config['scripted_reference_code'] = str((Path(config['task_root']) / path).resolve())
    return config


def resolve_path(value):
    """Registry paths are relative to the harness; ELT_TASKS_ROOT relocates `../tasks` and `../archive`
    (the private package root of a release checkout) without editing the registry."""
    path = Path(value)
    if path.is_absolute():
        return path
    override = os.environ.get('ELT_TASKS_ROOT')
    if override and len(path.parts) >= 2 and path.parts[0] == '..' and path.parts[1] in ('tasks', 'archive'):
        return (Path(override) / path.parts[1]).joinpath(*path.parts[2:]).resolve()
    return (HARNESS / path).resolve()


_LOADED = {}


def load_adapter(task_id):
    """One adapter per process: controllers import sibling modules by bare name (`owner`, ...)."""
    if task_id in _LOADED:
        return _LOADED[task_id]
    if _LOADED:
        raise RuntimeError(f'Adapter {list(_LOADED)[0]!r} is already loaded in this process; '
                           f'load {task_id!r} in a separate process')
    config = load_config(task_id)
    module_name, class_name = config['adapter'].rsplit(':', 1)
    module = importlib.import_module(module_name)
    adapter = getattr(module, class_name)(config)
    if adapter.task_id != task_id:
        raise ValueError('Adapter identity mismatch')
    _LOADED[task_id] = adapter
    return adapter


def import_file(name, path, extra_sys_path=()):
    """Import a task-private module by path, with its sibling directories on sys.path."""
    path = Path(path)
    for p in extra_sys_path:
        p = str(p)
        if p not in sys.path:
            sys.path.insert(0, p)
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
