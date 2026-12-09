# Changelog

## Major changes since the draft

1. **Tasks.** The inventory of eleven development artifacts and nine open slots became 20 specified tasks on ten public databases, each with 10 to 24 checkpoints and 230 in total (Table 1; inputs, expected outputs, and success criteria in Appendix A).
2. **Difficulty.** The difficulty bands now have criteria, task counts, and a band for every task.
3. **Run protocol.** The draft stopped a task at its first failed checkpoint. Each task now runs independently from an empty workspace and continues after a failure, so that every checkpoint is observed.
4. **Metrics.** We added issue detection to the draft's two metrics, to measure self-directed issue discovery directly.
5. **Validation.** Benchmark validation now reports controls for every dataset, a human upper bound from the reference pipelines, a human baseline on three tasks, and results for two agents, in place of the draft's infrastructure smoke tests.
6. **Examples.** The Airlines example was replaced by Baseball, because Airlines is not among the 20 tasks.
7. **Materials.** Per-dataset control results, agent results, and usage instructions are in this repository.

## Response to TA feedback

1. *Tasks 12–20 are unspecified.* All 20 tasks are now specified (Table 1, Appendix A).
2. *Difficulty assignments and distribution are missing.* The distribution of 5 easy, 10 medium, and 5 hard tasks and the band criteria are in Table 2; the band of each task is in Appendix A.
3. *Shared resource limits are unspecified.* The limits for comparable runs are stated in Section 4, with the time limit of each task in Table 3.
4. *The paper does not use the ICLR format.* The paper now uses the template's Times font, which the draft's build had silently replaced with the default font, and the template's own page header instead of a custom one.
