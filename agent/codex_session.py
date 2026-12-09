"""Run one ELT candidate attempt with the official Python Codex SDK."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from codex_cli_bin import bundled_package_dir
from openai_codex import ApprovalMode, Codex, CodexConfig
from openai_codex.types import ReasoningEffort


def candidate_settings(env):
    public = Path(env["ELT_PUBLIC_DIR"])
    code = Path(env["ELT_CODE_DIR"])
    scratch = code.parent / "scratch"
    scratch.mkdir(exist_ok=True)
    workspace = env["ELT_WORKSPACE"]
    services = json.loads((public / "sources/services.json").read_text())
    source_url = services["url"]
    substitutions = dict(public_dir=str(public), candidate_dir=str(code.parent),
                         checkpoint=env["ELT_CHECKPOINT"])
    # The SDK runs on the operator host. The evaluator may run in Docker.
    candidate_env = {
        key: source_url if value == services.get("url_from_docker") else value.format(**substitutions)
        for key, value in services.get("candidate_env", {}).items()
    }
    if services.get("env_var"):
        candidate_env[services["env_var"]] = source_url
    keys = ("ELT_TASK", "ELT_CHECKPOINT", "ELT_ATTEMPT", "ELT_SESSION_MD", "ELT_CONTEXT_JSON",
            "ELT_PUBLIC_DIR", "ELT_CODE_DIR", "ELT_WORKSPACE", "ELT_OUTBOX", "ELT_INBOX")
    shell_env = {key: env[key] for key in keys}
    shell_env.update(candidate_env, PATH="/usr/local/bin:/usr/bin:/bin", HOME=workspace,
                     TMPDIR=str(scratch), LANG="C.UTF-8", PYTHONDONTWRITEBYTECODE="1")
    files = {":minimal": "read", str(bundled_package_dir()): "read",
             str(public.parent): "read", workspace: "write",
             str(code): "write", str(scratch): "write",
             env["ELT_OUTBOX"]: "write", env["ELT_INBOX"]: "read",
             env["ELT_SESSION_MD"]: "read", env["ELT_CONTEXT_JSON"]: "read"}
    duckdb = Path(__file__).resolve().parents[1] / ".deps/py310"
    if duckdb.is_dir():
        files[str(duckdb)] = "read"
        shell_env["PYTHONPATH"] = str(duckdb)
    host = urlsplit(source_url).hostname
    if not host:
        raise ValueError("Missing source service hostname in public export")
    return {
        "default_permissions": "elt",
        "permissions": {"elt": {"filesystem": files, "network": {
            "enabled": True, "domains": {host: "allow"}}}},
        "features": {"network_proxy": True, "apps": False, "multi_agent": False},
        "web_search": "disabled",
        "shell_environment_policy": {"inherit": "none", "set": shell_env},
    }


def run():
    env = os.environ
    model = env.get("CODEX_AGENT_MODEL", "gpt-6.2-astra")
    effort = ReasoningEffort(env.get("CODEX_AGENT_REASONING_EFFORT", "high"))
    workspace = env["ELT_WORKSPACE"]
    briefing = Path(env["ELT_SESSION_MD"])
    prompt = (
        f"Complete the ELT benchmark checkpoint using the briefing in {briefing}. "
        "Read the briefing and the public export before writing the pipeline. Use the "
        "source service and owner mailbox as documented. Write the submission directly "
        "into ELT_CODE_DIR. Run your local tests in TMPDIR, outside the submitted code and workspace. "
        "Use environment variables for runtime paths. The operator runs and submits "
        "your pipeline when this turn finishes. Summarize what you tested."
    )
    with TemporaryDirectory(prefix="elt-sdk-state-") as state, Codex(
        CodexConfig(cwd=workspace, env={"CODEX_SQLITE_HOME": state})
    ) as codex:
        thread = codex.thread_start(cwd=workspace, ephemeral=True, model=model,
                                    approval_mode=ApprovalMode.deny_all, config=candidate_settings(env))
        turn = thread.turn(prompt, effort=effort)
        print(json.dumps({"thread": thread.id, "turn": turn.id, "checkpoint": env["ELT_CHECKPOINT"],
                          "model": model, "reasoning_effort": effort.value}),
              flush=True)
        for event in turn.stream():
            if event.method in ("item/completed", "thread/tokenUsage/updated", "error", "turn/completed"):
                print(json.dumps({"method": event.method,
                                  "params": event.payload.model_dump(mode="json", by_alias=True)},
                                 ensure_ascii=False), flush=True)
            if event.method == "turn/completed":
                return 0 if event.payload.turn.status.value == "completed" else 1
    raise RuntimeError("Codex stream ended before the turn completed")


if __name__ == "__main__":
    sys.exit(run())
