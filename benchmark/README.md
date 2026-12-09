# LHEBench

LHEBench tests whether an agent can keep an ELT pipeline correct as real data keeps changing. Each task follows one public dataset through 10 to 24 consecutive releases (checkpoints). At every checkpoint the agent gets the newly released source data and the current contracts. It updates its pipeline so that a DuckDB warehouse exposes the contracted Bronze, Silver, Quarantine, lineage and audit relations. When the data shows an issue, the agent reports it to a simulated data owner. The owner approves a cleaning rule only when the reported examples show a condition it has a rule for, and the evaluator then requires that rule.

## Tasks

The 20 tasks are listed in [tasks.json](tasks.json) with every checkpoint label. R is the number of tracked cleaning rules, Silver the number of Silver relations the warehouse must expose, and Limit the minutes allowed for one pipeline run and for its evaluation.

| ID | Dataset | Checkpoints | K | R | Band | Silver | Limit |
| --- | --- | --- | --: | --: | --- | --: | --: |
| 01 | Baseball | 1908–1925 | 18 | 4 | Medium | 25 | 60 |
| 02 | Brazilian E-Commerce | 2016-09 – 2017-08 | 12 | 4 | Medium | 9 | 30 |
| 03 | Brazilian E-Commerce | 2017-11 – 2018-10 | 12 | 4 | Easy | 9 | 30 |
| 04 | California Traffic Collision | 2002–2011 | 10 | 4 | Medium | 3 | 120 |
| 05 | Complex Oracle | 2018-12 – 2019-09 | 10 | 3 | Medium | 13 | 120 |
| 06 | Complex Oracle | 2019-12 – 2020-09 | 10 | 3 | Medium | 13 | 120 |
| 07 | Complex Oracle | 2021-11 – 2022-12 | 14 | 3 | Medium | 13 | 120 |
| 08 | Congress Legislators | 1973–1982 | 10 | 3 | Medium | 19 | 120 |
| 09 | Congress Legislators | 2005–2014 | 10 | 4 | Easy | 19 | 120 |
| 10 | Congress Legislators | 2017–2026 | 10 | 4 | Hard | 19 | 120 |
| 11 | Delivery Center | 2021-01-01 – 01-10 | 10 | 3 | Medium | 7 | 30 |
| 12 | Delivery Center | 2021-01-11 – 02-03 | 24 | 3 | Medium | 7 | 30 |
| 13 | EU Soccer | 1996–2005 | 10 | 4 | Easy | 7 | 120 |
| 14 | EU Soccer | 2006–2014 | 10 | 3 | Easy | 7 | 120 |
| 15 | EU Soccer | 2019-06 – 2019-10 | 10 | 3 | Easy | 7 | 120 |
| 16 | F1DB | 2017–2026 | 10 | 4 | Medium | 39 | 120 |
| 17 | IMDb | 1999–2008 | 10 | 4 | Hard | 7 | 240 |
| 18 | IMDb | 2018–2027 | 10 | 3 | Hard | 7 | 240 |
| 19 | OWID Indicators | 2023-01 – 2025-01 | 10 | 4 | Hard | 3 | 240 |
| 20 | OWID Indicators | 2025-04 – 2026-10 | 10 | 4 | Hard | 3 | 240 |

Difficulty bands: **Easy**, every tracked issue can be recognized within one record; **Medium**, at least one issue requires cross-record or cross-table checks; **Hard**, at least one issue requires an earlier release or outside knowledge.

## Protocol

- Each task is an independent episode. It starts with an empty warehouse, code directory and owner mailbox.
- At each checkpoint the agent is started once, in a new session. It finds the instruction, the public contracts, the source service address and the owner mailbox in environment variables, and must leave a pipeline whose entry point is `run.sh` (`run`, `status`, `rebuild-silver`).
- The operator runs `./run.sh run` in the pinned container within the time limit and evaluates the warehouse. A checkpoint passes when every applicable check passes and every earlier checkpoint of the task has passed. Checks cover source completeness, output contracts, transformations, required approvals, extraction positions and preservation of unaffected history.
- A failed checkpoint is not resubmitted. The calendar advances, and code, warehouse and approved rules persist.
- In a task that opens after its dataset's first checkpoint, the agent first backfills from the public sources visible at the task's first checkpoint. In tasks 03 and 20 the source service also serves the earlier releases under `/archive/<checkpoint>/...`. In tasks 09 and 10, whose rows take the columns of the Silver schema version in force when they were released, the versions in force before the first checkpoint are published under `contracts/schema_history/`. Rules that came into force earlier must be requested from this episode's owner at the first checkpoint, and continuity checks start at the second checkpoint. All other checks are the same as at that checkpoint of the dataset's full calendar.

For $N$ tasks with $K_i$ checkpoints and $P_i$ passed checkpoints:

- **Success rate (SR)**: the share of tasks with $P_i = K_i$.
- **Average task completion rate (ATCR)**: the mean of $P_i / K_i$. Every task weighs the same, whatever its length.
- **Issue detection**: the share of tracked rules (69 in total) that the agent reported, and the owner approved, at the checkpoint where the issue first appears.

## 1. Get the task packages

The packages are in the gated Hugging Face dataset [`tttjjj/LHE-private`](https://huggingface.co/datasets/tttjjj/LHE-private). Request access on the dataset page. Once access is granted:

```bash
pip install huggingface_hub
huggingface-cli login                       # with the account that was granted access
huggingface-cli download tttjjj/LHE-private --repo-type dataset --local-dir lhe-private-download
mkdir -p lhe-private
for archive in lhe-private-download/common.tar.gz lhe-private-download/tasks/*/*.tar*; do
    tar -xf "$archive" -C lhe-private
done
```

Every archive keeps paths relative to the tree root, so `lhe-private/tasks/<dataset>/tasks/<dataset>/` is the package of each dataset. Pass `lhe-private` as `--tasks-root`. The dataset also holds tasks that are not part of the 20 above.

IMDb's terms do not allow its dataset files to be redistributed, so the IMDb package comes without its corpus. `lhe-private/tasks/imdb/docs/CORPUS.md` explains how to rebuild the corpus and verify it against the pinned hashes.

## 2. Set up

Requirements: Linux, Python 3.10 or later, Docker, and access to the agent's model through the Codex SDK.

```bash
pip install -r requirements.txt                       # from the repository root
docker build --build-arg UID=$(id -u) -t elt-candidate-duckdb:1.5.5 \
    -f benchmark/harness/executors/duckdb_candidate.Dockerfile benchmark/harness/executors
# DuckDB for the Python that the agent's sandboxed shell runs (the system python3)
python3 -m pip install --target .deps/py310 duckdb==1.5.5 PyYAML==6.0.2
```

The operator runs each submission in the `elt-candidate-duckdb:1.5.5` image (Python 3.12 and DuckDB 1.5.5). The Docker bridge `docker0` must be reachable, because the source service listens on it for the container. `.deps/py310` at the repository root gives the agent's shell the same DuckDB version for its own tests. The folder name is historical, and the packages must match the version of the system `python3`.

## 3. Run a task

```bash
python agent/run_task.py --task 03-brazilian-e-commerce --agent lhe      --tasks-root lhe-private --run runs/lhe/03
python agent/run_task.py --task 03-brazilian-e-commerce --agent baseline --tasks-root lhe-private --run runs/codex/03
python agent/run_task.py --task 03-brazilian-e-commerce --agent custom --command "python my_agent.py" \
    --tasks-root lhe-private --run runs/mine/03
```

`--agent lhe` runs LHE Agent and `--agent baseline` the stock Codex agent, both with the model settings of [agent/experiment.json](../agent/experiment.json). A custom agent is a command started once per checkpoint. It reads `ELT_CHECKPOINT`, `ELT_PUBLIC_DIR`, `ELT_CODE_DIR`, `ELT_WORKSPACE`, `ELT_OUTBOX`, `ELT_INBOX`, `ELT_SESSION_MD` and `ELT_CONTEXT_JSON`, and leaves its code in `ELT_CODE_DIR`. A nonzero exit status counts as no submission. [agent/codex_session.py](../agent/codex_session.py) is a complete example. An interrupted run continues with `--resume`. `--dry-run` prints the settings without starting the run.

## 4. Read the results

A run directory holds:

- `ledger.jsonl`: one line per checkpoint with its `status` (`PASS`, `FAIL`, `UNSCORED`, `NO_SUBMISSION`) and `reason`. `UNSCORED` means that the checks ran but an earlier checkpoint had failed.
- `attempts/<id>/result.json`: the evaluation report, with every check and example violations.
- `private/state/owner/notice_publications.sqlite`: every request to the owner and its decision.
- `candidate/session-*.log`: the agent's session logs.
- `diagnostic_summary.json`: outcomes and failed checks so far.

[agent/scripts/paper_numbers.py](../agent/scripts/paper_numbers.py) computes SR, ATCR, checkpoint outcomes and issue detection from these files. A run directory also contains a copy of the private task package, so do not publish run directories.

## Validation

The reference pipeline of every dataset passes every checkpoint of its control run, and single-defect variants of its submissions are rejected (Brazilian E-Commerce has no such set). The results are in [results/controls.md](results/controls.md). Agent results are in [agent/results/](../agent/results/README.md).

## Layout

```text
benchmark/
  tasks.json                 the 20 tasks and the calendar of each dataset
  results/controls.md        control results per dataset
  harness/
    PROTOCOL.md              the episode protocol
    elt_harness/             task-agnostic runner: episode loop, owner relay, ledger, executors
      diagnose.py            the protocol above (one attempt per checkpoint; the calendar advances)
      independent_window.py, report_window.py, eu_soccer_window.py
                             tasks that open after their dataset's first checkpoint
      adapters/              one thin adapter per dataset over its package's trusted runtime
    lhe_runtime/lhe/         shared runtime: plan resolver, owner channel, notice publication
    tasks/<dataset>.json     registration of each dataset (paths relative to the task packages)
    executors/               Dockerfile of the candidate image
    templates/SESSION.md     the briefing given to the agent at each checkpoint
```
