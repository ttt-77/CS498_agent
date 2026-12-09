"""Codex SDK candidate with selected ELT skills delivered with the checkpoint prompt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from openai_codex import ApprovalMode, Codex, CodexConfig
from openai_codex.types import ReasoningEffort

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from codex_session import candidate_settings

SKILLS = ("test-submission-runtime", "trace-issue-coverage", "compare-releases",
          "reconcile-authorized-outputs")


def build_prompt(briefing, skills):
    sections = [(HERE / "prompt.md").read_text().format(briefing=briefing).strip()]
    for name in skills:
        card = (HERE / "skills" / name / "SKILL.md").read_text()
        _, _, body = card.split("---\n", 2)
        sections.append(f"## {name}\n\n{body.strip()}")
    return "\n\n".join(sections)


def run(skills):
    env = os.environ
    model = env.get("CODEX_AGENT_MODEL", "gpt-6.1-sol")
    effort = ReasoningEffort(env.get("CODEX_AGENT_REASONING_EFFORT", "high"))
    workspace = env["ELT_WORKSPACE"]
    settings = candidate_settings(env)
    if "test-submission-runtime" in skills:
        probe = str(HERE / "runtime_probe.py")
        settings["permissions"]["elt"]["filesystem"][probe] = "read"
        settings["shell_environment_policy"]["set"]["ELT_RUNTIME_PROBE"] = probe
    prompt = build_prompt(env["ELT_SESSION_MD"], skills)
    with TemporaryDirectory(prefix="elt-sdk-state-") as state, Codex(
        CodexConfig(cwd=workspace, env={"CODEX_SQLITE_HOME": state})
    ) as codex:
        thread = codex.thread_start(cwd=workspace, ephemeral=True, model=model,
                                    approval_mode=ApprovalMode.deny_all, config=settings)
        turn = thread.turn(prompt, effort=effort)
        print(json.dumps({"thread": thread.id, "turn": turn.id, "checkpoint": env["ELT_CHECKPOINT"],
                          "model": model, "reasoning_effort": effort.value, "skills": skills,
                          "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}), flush=True)
        for event in turn.stream():
            if event.method in ("item/completed", "thread/tokenUsage/updated", "error", "turn/completed"):
                print(json.dumps({"method": event.method, "params": event.payload.model_dump(
                    mode="json", by_alias=True)}, ensure_ascii=False), flush=True)
            if event.method == "turn/completed":
                return int(event.payload.turn.status.value != "completed")
    raise RuntimeError("Codex stream ended before the turn completed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skills", nargs="*", choices=SKILLS, default=list(SKILLS),
                        help="skills to include; an empty list uses only the revised prompt")
    parser.add_argument("--preview", action="store_true", help="print the turn prompt without starting Codex")
    args = parser.parse_args()
    skills = list(dict.fromkeys(args.skills))
    if args.preview:
        print(build_prompt("$ELT_SESSION_MD", skills))
    else:
        sys.exit(run(skills))
