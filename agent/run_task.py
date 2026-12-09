"""Run one LHEBench task with the LHE Agent or the baseline agent.

Examples:
    python agent/run_task.py --task 05-complex-oracle --agent lhe \
        --tasks-root /path/to/lhe-private --run runs/lhe/05-complex-oracle
    python agent/run_task.py --task 05-complex-oracle --agent custom --command "python my_agent.py" \
        --tasks-root /path/to/lhe-private --run runs/mine/05-complex-oracle
"""
import argparse
from contextlib import contextmanager
import fcntl
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys

AGENT = Path(__file__).resolve().parent
REPO = AGENT.parent
HARNESS = REPO / "benchmark" / "harness"
sys.path.insert(0, str(HARNESS))
sys.path.insert(0, str(HARNESS / "lhe_runtime"))
from elt_harness import diagnose  # noqa: E402
from elt_harness.candidates import CommandCandidate  # noqa: E402

SOCCER_WINDOWS = ("13-eu-soccer", "14-eu-soccer", "15-eu-soccer")
REPORT_WINDOWS = {"16-f1db": "F1WindowAdapter", "20-owid-indicators": "OwidWindowAdapter"}


class CheckedSession(CommandCandidate):
    def step(self, ctx, paths, attempt_no):
        log = paths.candidate / f"session-{ctx.label}-{attempt_no:03d}.log"
        offset = log.stat().st_size if log.exists() else 0
        code = super().step(ctx, paths, attempt_no)
        if code is not None:
            return code
        # Distinguish a completed turn with missing code from an SDK/transport failure.
        with log.open("rb") as events:
            events.seek(offset)
            for line in events:
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if (isinstance(event, dict) and event.get("method") == "turn/completed"
                        and event["params"]["turn"]["status"] == "completed"):
                    return None
        raise RuntimeError(f"Candidate SDK did not complete a turn; inspect {log}")


@contextmanager
def trial(target, settings, resume):
    target.parent.mkdir(parents=True, exist_ok=True)
    metadata = target.with_name(target.name + ".trial.json")
    with target.with_name("." + target.name + ".trial.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if resume:
            previous = json.loads(metadata.read_text()) if metadata.is_file() else None
            if previous != settings:
                raise ValueError("Resume requires matching saved trial settings and agent files")
        elif target.exists() or metadata.exists():
            raise FileExistsError("Use an unused run path or resume the matching trial")
        else:
            tmp = metadata.with_suffix(".tmp")
            tmp.write_text(json.dumps(settings, indent=2) + "\n")
            tmp.replace(metadata)
        yield


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    experiment = json.loads((AGENT / "experiment.json").read_text())
    benchmark = json.loads((REPO / "benchmark" / "tasks.json").read_text())
    tasks = {t["id"]: t for t in benchmark["tasks"]}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--task", required=True, choices=sorted(tasks), help="task ID from benchmark/tasks.json")
    parser.add_argument("--agent", choices=("lhe", "baseline", "custom"), default="lhe")
    parser.add_argument("--command", help="with --agent custom: the agent command, started once per checkpoint")
    parser.add_argument("--run", type=Path, required=True, help="new run directory")
    parser.add_argument("--tasks-root", type=Path, default=os.environ.get("ELT_TASKS_ROOT"),
                        help="local copy of the LHE-private dataset (contains tasks/<dataset>/...); "
                             "defaults to $ELT_TASKS_ROOT")
    parser.add_argument("--resume", action="store_true", help="continue an interrupted run with the same settings")
    parser.add_argument("--dry-run", action="store_true", help="print the settings without running")
    args = parser.parse_args()
    if args.tasks_root is None or not (args.tasks_root / "tasks").is_dir():
        parser.error("--tasks-root must point to a local copy of LHE-private (a directory containing tasks/)")

    task = tasks[args.task]
    dataset, days = task["dataset"], task["checkpoints"]
    calendar = benchmark["datasets"][dataset]["calendar"]
    start = calendar.index(days[0])
    if calendar[start:start + len(days)] != days:
        raise ValueError("Task checkpoints are not consecutive in the dataset calendar")

    if (args.agent == "custom") != bool(args.command):
        parser.error("--command is required with --agent custom and only then")

    if args.agent == "custom":
        command, files = shlex.split(args.command), {}
    elif args.agent == "baseline":
        driver = AGENT / "codex_session.py"
        if sha256(driver) != experiment["baseline_driver_sha256"]:
            raise ValueError("The baseline driver differs from the one used in the experiments")
        files = {"codex_session.py": sha256(driver)}
    else:
        driver = AGENT / "checkpoint_memory" / "session.py"
        files = [AGENT / "codex_session.py", AGENT / "checkpoint_skills/session.py",
                 AGENT / "checkpoint_skills/prompt.md", AGENT / "checkpoint_skills/runtime_probe.py",
                 AGENT / "checkpoint_memory/session.py", AGENT / "checkpoint_memory/memory.py",
                 AGENT / "checkpoint_memory/prompt.md", *sorted((AGENT / "checkpoint_skills/skills").glob("*/SKILL.md"))]
        files = {str(p.relative_to(AGENT)): sha256(p) for p in files}
    if args.agent != "custom":
        command = [os.environ.get("CODEX_AGENT_PYTHON", sys.executable), str(driver)]
    os.environ.update(ELT_EXECUTOR=experiment["executor"], CODEX_AGENT_MODEL=experiment["model"],
                      CODEX_AGENT_REASONING_EFFORT=experiment["reasoning_effort"],
                      ELT_TASKS_ROOT=str(args.tasks_root.resolve()))

    if args.task in SOCCER_WINDOWS:
        from elt_harness.eu_soccer_window import SoccerWindowAdapter
        diagnose.ADAPTERS[dataset] = partial(SoccerWindowAdapter, dates=days)
        window_files = ("eu_soccer_window.py",)
    elif args.task in REPORT_WINDOWS:
        from elt_harness import report_window
        diagnose.ADAPTERS[dataset] = partial(getattr(report_window, REPORT_WINDOWS[args.task]), dates=days)
        window_files = ("report_window.py", "eu_soccer_window.py", "diagnose.py")
    elif start == 0:
        # The task opens at the dataset's first checkpoint: run the dataset's episode through the task's last one.
        window_files = ("diagnose.py",)
    else:
        from elt_harness.independent_window import WINDOWS
        diagnose.ADAPTERS[dataset] = partial(WINDOWS[dataset], dates=days)
        window_files = ("independent_window.py", "eu_soccer_window.py", "diagnose.py")
    for name in window_files:
        files["benchmark/harness/elt_harness/" + name] = sha256(HARNESS / "elt_harness" / name)

    target = args.run.resolve()
    settings = {"task": args.task, "dataset": dataset, "agent": args.agent, "first": days[0], "last": days[-1],
                "run": str(target), "command": command, "model": experiment["model"],
                "reasoning_effort": experiment["reasoning_effort"], "executor": experiment["executor"],
                "files_sha256": files}
    print(json.dumps(settings, ensure_ascii=False), flush=True)
    if args.dry_run:
        return 0
    diagnose.CommandCandidate = CheckedSession
    with trial(target, settings, args.resume):
        result = diagnose.diagnose(target, shlex.join(command), through=days[-1], task=dataset)
    # Window episodes have exactly the task's checkpoints; the other tasks open at checkpoint 1.
    return int(result["visited"] != len(days) or result["status"] == "SUSPENDED")


if __name__ == "__main__":
    sys.exit(main())
