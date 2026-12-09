"""Fresh Codex turn with a public release diff and a file-backed candidate handoff."""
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
from checkpoint_memory.memory import describe_changes, inventory, previous_record, publish
from checkpoint_skills.session import SKILLS, candidate_settings

SKILL_DIR = HERE.parent / "checkpoint_skills"


def run(skills):
    env = os.environ
    index = int(env["ELT_CHECKPOINT_INDEX"])
    directory = Path(env["ELT_CODE_DIR"]).parent / "checkpoint-memory"
    previous, record = previous_record(directory, index)
    current, absent = inventory(Path(env["ELT_PUBLIC_DIR"]))
    changes = describe_changes(current, record["inventory"] if record else None, absent)
    settings = candidate_settings(env)
    files = settings["permissions"]["elt"]["filesystem"]
    shell_env = settings["shell_environment_policy"]["set"]
    prior_instruction = "There is no prior completed handoff in this run."
    if previous:
        files[str(previous)] = "read"
        shell_env["ELT_PREVIOUS_HANDOFF"] = str(previous)
        prior_instruction = (
            f"The most recent saved turn was {record['checkpoint']} (index {record['index']}, "
            f"current index {index}). Read its handoff with "
            """python3 -c 'import json,os; print(json.load(open(os.environ["ELT_PREVIOUS_HANDOFF"]))["handoff"])'."""
        )
    if "test-submission-runtime" in skills:
        probe = str(SKILL_DIR / "runtime_probe.py")
        files[probe] = "read"
        shell_env["ELT_RUNTIME_PROBE"] = probe

    sections = [(HERE / "prompt.md").read_text().format(briefing=env["ELT_SESSION_MD"],
                changes=changes, prior_instruction=prior_instruction).strip()]
    for name in skills:
        body = (SKILL_DIR / "skills" / name / "SKILL.md").read_text().split("---\n", 2)[2]
        sections.append(f"## {name}\n\n{body.strip()}")
    prompt = "\n\n".join(sections)
    model = env.get("CODEX_AGENT_MODEL", "gpt-6.1-sol")
    effort = ReasoningEffort(env.get("CODEX_AGENT_REASONING_EFFORT", "high"))
    workspace = env["ELT_WORKSPACE"]
    checkpoint = env["ELT_CHECKPOINT"]
    with TemporaryDirectory(prefix="elt-sdk-state-") as state, Codex(
        CodexConfig(cwd=workspace, env={"CODEX_SQLITE_HOME": state})
    ) as codex:
        thread = codex.thread_start(cwd=workspace, ephemeral=True, model=model,
                                    approval_mode=ApprovalMode.deny_all, config=settings)
        turn = thread.turn(prompt, effort=effort)
        print(json.dumps({"thread": thread.id, "turn": turn.id, "checkpoint": checkpoint,
                          "model": model, "reasoning_effort": effort.value, "skills": skills,
                          "previous_handoff": record["checkpoint"] if record else None,
                          "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}), flush=True)
        handoff = ""
        for event in turn.stream():
            if event.method not in ("item/completed", "thread/tokenUsage/updated", "error", "turn/completed"):
                continue
            payload = event.payload.model_dump(mode="json", by_alias=True)
            if event.method == "item/completed":
                item = payload["item"]
                if item["type"] == "agentMessage" and item.get("phase") == "final_answer":
                    handoff = item["text"].strip()
            elif event.method == "turn/completed":
                completed = payload["turn"]["status"] == "completed"
                if completed and handoff:
                    publish(directory, index, {"checkpoint": checkpoint, "index": index,
                            "inventory": current, "handoff": handoff})
                elif completed:
                    print(json.dumps({"memory": "no final answer; kept previous handoff"}), flush=True)
            print(json.dumps({"method": event.method, "params": payload}, ensure_ascii=False), flush=True)
            if event.method == "turn/completed":
                return int(not completed)
    raise RuntimeError("Codex stream ended before the turn completed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skills", nargs="*", choices=SKILLS, default=list(SKILLS))
    sys.exit(run(list(dict.fromkeys(parser.parse_args().skills))))
