"""Run the installed candidate entry in a disposable workspace with the public task variables."""
import argparse
from importlib.metadata import version
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def run(workspace, action):
    scratch = Path(os.environ["TMPDIR"]).resolve()
    workspace = workspace.resolve(strict=True)
    if scratch not in workspace.parents or not (workspace / "run.sh").is_file():
        raise ValueError("Supply a prepared workspace below TMPDIR containing run.sh")
    services = json.loads((Path(os.environ["ELT_PUBLIC_DIR"]) / "sources/services.json").read_text())
    keys = set(services["candidate_env"])
    if services.get("env_var"):
        keys.add(services["env_var"])
    # The SDK has already expanded paths and selected the host-reachable source URL.
    env = {key: os.environ[key] for key in keys}
    with TemporaryDirectory(prefix="elt-probe-", dir=scratch) as temp:
        root = Path(temp)
        lib = root / "lib"
        lib.mkdir()
        for name in ("duckdb", "_duckdb"):
            spec = find_spec(name)
            if spec is None or not spec.origin:
                raise RuntimeError(f"The SDK shell Python environment lacks {name}")
            src = Path(spec.origin)
            src = src.parent if spec.submodule_search_locations else src
            (lib / src.name).symlink_to(src)
        metadata_name = f"duckdb-{version('duckdb')}.dist-info"
        metadata = (lib / "duckdb").resolve().parent / metadata_name
        (lib / metadata_name).symlink_to(metadata)
        # Omit host site-packages. Expose only DuckDB alongside the Python standard library.
        wrapper = root / "python3"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n')
        wrapper.chmod(0o755)
        (root / "python").symlink_to(wrapper)
        env.update(HOME=str(workspace), PATH=f"{root}:/usr/local/bin:/usr/bin:/bin",
                   LANG="C.UTF-8", PYTHONPATH=str(lib), PYTHONDONTWRITEBYTECODE="1")
        # Keep sandbox transport settings for requests to the already authorized source service.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                    "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            if key in os.environ:
                env[key] = os.environ[key]
        return subprocess.run(["./run.sh", action], cwd=workspace, env=env).returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("action", choices=("run", "status", "rebuild-silver"), default="run", nargs="?")
    args = parser.parse_args()
    sys.exit(run(args.workspace, args.action))
