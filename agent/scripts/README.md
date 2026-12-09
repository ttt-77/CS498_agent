# Scripts

Both scripts read the run directory of every task for both agents and print or write the numbers reported in the papers.

```bash
python agent/scripts/paper_numbers.py --runs runs.json --tracked-rules tracked_rules.csv \
    --error-types error_types.json --out paper_numbers.json
python agent/scripts/token_usage.py --runs runs.json --out token_usage.json
```

`runs.json` maps each agent and task ID to the task's run directory. Relative paths are resolved against the file's folder.

```json
{"codex": {"01-baseball": "runs/codex/01-baseball", "...": "..."},
 "lhe":   {"01-baseball": "runs/lhe/01-baseball",   "...": "..."}}
```

`tracked_rules.csv` (columns `task, rule, scope, available_from`) lists the tracked cleaning rules of each task and the checkpoint at which each rule scope first becomes visible. `error_types.json` maps each error type to its rules. Both files name private rules, so they are not in this repository. Without them, `paper_numbers.py` still computes success rate, ATCR, checkpoint outcomes and requests, but not issue detection.

On the authors' run directories, these scripts give the numbers in [../results/results_summary.json](../results/results_summary.json).
