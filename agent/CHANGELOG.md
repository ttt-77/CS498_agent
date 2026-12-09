# Changelog

## Major changes since the draft

1. **Agent.** The draft described a prototype on the Claude Agent SDK. The agent, LHE Agent, now runs on the Codex SDK, so that it shares model and tooling with the baseline.
2. **Memory.** The notes file became a memory system with three stores: release changes, session records, and saved checks.
3. **Skills and runtime probe.** Four skills and a runtime probe were added after analysing the baseline's failures.
4. **Architecture figure.** Figure 1 now shows the agent's architecture, its components and the workflow of each checkpoint, instead of its interaction with the benchmark.
5. **Experiments.** The draft reported three tasks (10/86, 0/120, and 0/77 checkpoints) with no baseline. The evaluation now covers all 20 benchmark tasks against a stock Codex agent with the same model.
6. **Analysis.** The paper adds per-task results, an analysis of what improved and why, issue detection by error type and difficulty band, examples of missed issues, and checkpoint outcomes and cost in the appendix.
7. **Protocol.** Each task runs independently and continues after a failed checkpoint, where the draft stopped at the first failure, so the draft's three results are not comparable with the present ones.
8. **Baselines not run.** The planned ReAct and Claude Code baselines were not run.
9. **Code.** The agent code and the scripts that compute the reported numbers are in this repository.

## Response to TA feedback

1. Following the TA feedback on our benchmark draft, the paper uses the ICLR template's own page header instead of a custom one.
