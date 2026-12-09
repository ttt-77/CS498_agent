# LHEBench and LHE Agent

Code and results for two CS498 final papers:

- **LHEBench** (benchmark paper): can an agent keep an ELT pipeline correct while real data keeps changing? A task is a run of 10 to 24 consecutive checkpoints of one public dataset; there are 20 tasks and 230 checkpoints on 10 datasets.
- **LHE Agent** (agent paper): a Codex-based agent for these tasks, with a memory system, four skills, and a runtime probe, compared with a stock Codex agent on the same model.

| Folder | Contents |
| --- | --- |
| [benchmark/](benchmark/README.md) | The evaluation harness, the 20 task definitions, how to get the task packages and run a task, control results. |
| [agent/](agent/README.md) | LHE Agent, the baseline agent, the run driver, the scripts that compute the reported numbers, and the results. |

## The private part is on Hugging Face

The task packages are not in this repository. They contain the source data, the simulated data owner with its cleaning rules, and the evaluator with its expected outputs. An agent that could read them would see the answers. They are in the gated Hugging Face dataset [`tttjjj/LHE-private`](https://huggingface.co/datasets/tttjjj/LHE-private). Request access on that page. Once access is granted, download and unpack it ([benchmark/README.md](benchmark/README.md#1-get-the-task-packages)) and run any task with `agent/run_task.py`.

## Quick start

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
# download and unpack LHE-private into ./lhe-private (see benchmark/README.md)
python agent/run_task.py --task 13-eu-soccer --agent lhe --tasks-root lhe-private --run runs/lhe/13-eu-soccer
```

## Changelogs

- [benchmark/CHANGELOG.md](benchmark/CHANGELOG.md): changes to the benchmark paper since the draft.
- [agent/CHANGELOG.md](agent/CHANGELOG.md): changes to the agent paper since the draft.
