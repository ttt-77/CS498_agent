# LHE Agent

LHE Agent maintains an LHEBench pipeline across checkpoints. It runs on the Codex SDK (`openai-codex` 0.171.0) with `gpt-6.1-sol` at high reasoning effort. Each checkpoint is one turn of a new, ephemeral session. Code, warehouse state and memory files persist across checkpoints, but the conversation does not.

## Components

- **Memory system** ([checkpoint_memory/](checkpoint_memory/)), three file-based stores:
  - *Release changes*: the driver lists in the prompt which public release metadata (data units, schemas, contract relations, issued rules) was added, changed or removed since the previous checkpoint ([memory.py](checkpoint_memory/memory.py)).
  - *Session records*: each session's final answer (changed sources, processing done and where the code is, open leads, owner request and notice IDs) is saved and read first by the next session.
  - *Saved checks*: discovery queries are kept in the workspace under `.checkpoint-checks/` and rerun on each release.
- **Skills** ([checkpoint_skills/skills/](checkpoint_skills/skills/)), four text modules appended to the prompt, each written from a failure of the stock agent:
  - [test-submission-runtime](checkpoint_skills/skills/test-submission-runtime/SKILL.md): exercise the submission under the operator's calling convention when its entry point, paths, imports or output files change.
  - [trace-issue-coverage](checkpoint_skills/skills/trace-issue-coverage/SKILL.md): establish all affected records and reconcile them with owner decisions when an issue has several instances or mappings.
  - [compare-releases](checkpoint_skills/skills/compare-releases/SKILL.md): investigate plausible values whose meaning depends on units, populations, periods or upstream revisions.
  - [reconcile-authorized-outputs](checkpoint_skills/skills/reconcile-authorized-outputs/SKILL.md): check Silver, Quarantine, lineage and audit outputs against issued notices after a repair or exclusion.
- **Runtime probe** ([checkpoint_skills/runtime_probe.py](checkpoint_skills/runtime_probe.py)): runs the submission with only the operator's environment variables and libraries before the agent submits.
- **Prompt**: [checkpoint_memory/prompt.md](checkpoint_memory/prompt.md), building on [checkpoint_skills/prompt.md](checkpoint_skills/prompt.md).

Workflow of each checkpoint session: (1) verify what changed, (2) read the memory system, (3) rerun saved checks, (4) test the submission, (5) update the memory system.

The baseline is the stock Codex agent [codex_session.py](codex_session.py): the same SDK, model, entry points, persistent workspace and fresh contexts, with a short prompt and without the memory system, skills and probe. `run_task.py` refuses to run it if the file differs from the one used in the experiments ([experiment.json](experiment.json) pins its SHA-256).

## Run

Set up the benchmark first ([../benchmark/README.md](../benchmark/README.md): task packages, requirements, Docker image). The Codex SDK must be signed in or have an API key for the model. Then, from the repository root:

```bash
python agent/run_task.py --task 13-eu-soccer --agent lhe      --tasks-root lhe-private --run runs/lhe/13-eu-soccer
python agent/run_task.py --task 13-eu-soccer --agent baseline --tasks-root lhe-private --run runs/codex/13-eu-soccer
```

To run the agent under a different Python interpreter from the harness, set `CODEX_AGENT_PYTHON`. Offline unit tests, which need no model call:

```bash
(cd agent/checkpoint_skills && python -m unittest test_variant)
(cd agent/checkpoint_memory && python -m unittest test_memory)
```

## Reproduce the numbers

[scripts/paper_numbers.py](scripts/paper_numbers.py) and [scripts/token_usage.py](scripts/token_usage.py) compute every number of the papers from the run directories of the two agents. See [scripts/README.md](scripts/README.md). The results are in [results/](results/README.md).

## Files

```text
agent/
  run_task.py                run one task with LHE Agent, the baseline or a custom agent
  experiment.json            model, reasoning effort, executor, and the pinned baseline driver
  codex_session.py           the stock Codex agent (baseline)
  checkpoint_skills/         prompt, four skills, runtime probe, and their offline tests
  checkpoint_memory/         memory system and the LHE Agent driver (session.py)
  scripts/                   computation of the reported numbers
  results/                   results of both agents
```
