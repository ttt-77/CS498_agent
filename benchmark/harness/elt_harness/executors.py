"""Run a candidate command in its workspace: on the host, or inside a pinned Docker image.

Isolation is recorded, never assumed: a verdict produced after a `NONE`
execution says so, and a strict profile must refuse it.
"""
from pathlib import Path
import os
import shutil
import subprocess
import time

HARNESS = Path(__file__).resolve().parents[1]


class Executor:
    isolation = 'abstract'

    def run(self, workspace, command, env, read_only=(), timeout=1800, log=None):
        """Return {'returncode', 'seconds', 'isolation', 'timed_out'}."""
        raise NotImplementedError

    def describe(self):
        return {'isolation': self.isolation}


class SubprocessExecutor(Executor):
    """Host subprocess with a scrubbed environment. No filesystem or network boundary."""
    isolation = 'NONE'

    def __init__(self, extra_pythonpath=()):
        self.extra_pythonpath = [str(p) for p in extra_pythonpath]

    def run(self, workspace, command, env, read_only=(), timeout=1800, log=None):
        full = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'HOME': str(workspace),
                'PYTHONDONTWRITEBYTECODE': '1', 'TMPDIR': str(workspace), **env}
        if self.extra_pythonpath:
            full['PYTHONPATH'] = ':'.join(self.extra_pythonpath + ([env['PYTHONPATH']] if env.get('PYTHONPATH') else []))
        return _execute(['bash', '-lc', command], full, workspace, timeout, log)


class DockerExecutor(Executor):
    """Pinned image; workspace and public inputs bind-mounted at their host paths."""
    isolation = 'DOCKER'

    def __init__(self, image, network='bridge', sudo=None, extra_args=()):
        self.image, self.network, self.extra_args = image, network, list(extra_args)
        self.sudo = _needs_sudo() if sudo is None else sudo

    def available(self):
        return subprocess.run(self._docker() + ['image', 'inspect', self.image], capture_output=True).returncode == 0

    def _docker(self):
        return (['sudo', '-n'] if self.sudo else []) + ['docker']

    def run(self, workspace, command, env, read_only=(), timeout=1800, log=None):
        workspace = Path(workspace).resolve()
        argv = self._docker() + ['run', '--rm', '--network', self.network, '--security-opt', 'no-new-privileges',
                                 '--cap-drop', 'ALL', '--user', f'{os.getuid()}:{os.getgid()}',
                                 '-e', 'HOME=' + str(workspace), '-w', str(workspace),
                                 '-v', f'{workspace}:{workspace}']
        for path in read_only:
            # Keep the candidate-visible path (it may be a symlink the task contract
            # relies on, e.g. `contracts/` beside the workspace); Docker resolves the source.
            path = Path(path).absolute()
            argv += ['-v', f'{path.resolve()}:{path}:ro']
        for k, v in env.items():
            argv += ['-e', f'{k}={v}']
        argv += self.extra_args + [self.image, 'bash', '-lc', command]
        return _execute(argv, dict(os.environ), workspace, timeout, log)

    def describe(self):
        return {'isolation': self.isolation, 'image': self.image, 'network': self.network}


def _needs_sudo():
    if shutil.which('docker') is None:
        return False
    return subprocess.run(['docker', 'info'], capture_output=True).returncode != 0


def _execute(argv, env, cwd, timeout, log):
    started = time.monotonic()
    out = open(log, 'ab') if log else subprocess.DEVNULL
    try:
        proc = subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                              stdout=out, stderr=subprocess.STDOUT, timeout=timeout)
        return {'returncode': proc.returncode, 'seconds': round(time.monotonic() - started, 1), 'timed_out': False}
    except subprocess.TimeoutExpired:
        return {'returncode': None, 'seconds': round(time.monotonic() - started, 1), 'timed_out': True}
    finally:
        if log:
            out.close()


def build_executor(spec):
    kind = (spec or {}).get('kind', 'subprocess')
    if kind == 'subprocess':
        paths = [HARNESS / p if not str(p).startswith('/') else Path(p) for p in spec.get('pythonpath', [])]
        return SubprocessExecutor(paths)
    if kind == 'docker':
        return DockerExecutor(spec['image'], spec.get('network', 'bridge'), spec.get('sudo'), spec.get('extra_args', ()))
    raise ValueError('Unknown executor kind: ' + str(kind))
