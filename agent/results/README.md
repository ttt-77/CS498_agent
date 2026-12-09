# Results

LHE Agent and the stock Codex agent on the 20 LHEBench tasks (230 checkpoints). Both use `gpt-6.1-sol` at high reasoning effort through the Codex SDK (`openai-codex` 0.171.0), with the same container image and task inputs. Each task runs once per agent. The numbers are in [results_summary.json](results_summary.json), computed by [../scripts/paper_numbers.py](../scripts/paper_numbers.py) and [../scripts/token_usage.py](../scripts/token_usage.py).

## Main results

Detected: tracked rules reported on time. Ran: submissions that ran for the operator.

| System | Success rate | Avg. completion | Passed | Detected | Ran | Requests (approved) |
| --- | --- | --- | --- | --- | --- | --- |
| LHE Agent | 5% (1/20) | 9.8% | 20/230 | 40/69 | 189/230 | 558 (123) |
| Codex | 0% (0/20) | 0% | 0/230 | 39/69 | 100/230 | 3,591 (130) |

## Per task

K: checkpoints. Passed: passed checkpoints. Ran: submissions that ran for the operator. Det.: tracked rules reported on time, of those visible.

| ID | Dataset | Band | K | Codex passed | Codex ran | Codex det. | LHE passed | LHE ran | LHE det. |
| --- | --- | --- | --: | --: | --: | --: | --: | --: | --: |
| 01 | Baseball | Medium | 18 | 0 | 0 | 1/4 | 1 | 18 | 2/4 |
| 02 | Brazilian E-Commerce | Medium | 12 | 0 | 11 | 2/4 | 0 | 11 | 3/4 |
| 03 | Brazilian E-Commerce | Easy | 12 | 0 | 12 | 3/4 | 0 | 12 | 1/4 |
| 04 | California Traffic | Medium | 10 | 0 | 10 | 3/4 | 0 | 10 | 1/4 |
| 05 | Complex Oracle | Medium | 10 | 0 | 10 | 3/3 | 0 | 3 | 3/3 |
| 06 | Complex Oracle | Medium | 10 | 0 | 10 | 2/2 | 0 | 0 | 2/2 |
| 07 | Complex Oracle | Medium | 14 | 0 | 2 | 2/3 | 0 | 0 | 3/3 |
| 08 | Congress | Medium | 10 | 0 | 0 | 1/3 | 0 | 10 | 2/3 |
| 09 | Congress | Easy | 10 | 0 | 0 | 3/4 | 0 | 10 | 2/4 |
| 10 | Congress | Hard | 10 | 0 | 0 | 0/4 | 0 | 2 | 1/4 |
| 11 | Delivery Center | Medium | 10 | 0 | 8 | 3/3 | 0 | 10 | 3/3 |
| 12 | Delivery Center | Medium | 24 | 0 | 24 | 0/3 | 0 | 24 | 2/3 |
| 13 | EU Soccer | Easy | 10 | 0 | 0 | 4/4 | 10 | 10 | 4/4 |
| 14 | EU Soccer | Easy | 10 | 0 | 5 | 2/3 | 5 | 10 | 1/3 |
| 15 | EU Soccer | Easy | 10 | 0 | 8 | 1/2 | 4 | 10 | 1/2 |
| 16 | F1DB | Medium | 10 | 0 | 0 | 3/4 | 0 | 10 | 2/4 |
| 17 | IMDb | Hard | 10 | 0 | 0 | 2/4 | 0 | 10 | 1/4 |
| 18 | IMDb | Hard | 10 | 0 | 0 | 2/3 | 0 | 10 | 2/3 |
| 19 | OWID Indicators | Hard | 10 | 0 | 0 | 2/4 | 0 | 9 | 3/4 |
| 20 | OWID Indicators | Hard | 10 | 0 | 0 | 0/4 | 0 | 10 | 1/4 |
| | **Total** | | 230 | 0 | 100 | 39/69 | 20 | 189 | 40/69 |

By difficulty band, LHE Agent reports 9 of 17 tracked rules on time in easy tasks, 23 of 33 in medium tasks, and 8 of 19 in hard tasks. The Codex agent reports 13, 20, and 6.

## Checkpoint outcomes

Each checkpoint is counted under the first row that applies.

| Outcome | Codex | LHE Agent |
| --- | --: | --: |
| Passed | 0 | 20 |
| Pipeline crashed when the operator ran it | 130 | 1 |
| Submission refused before running (code directory too large) | 0 | 40 |
| A required user approval is missing | 77 | 133 |
| Other checks failed | 15 | 36 |
| All checks pass, blocked only by an earlier failure | 8 | 0 |

## Issue detection by error type

Tracked rules reported on time. The error types are our grouping of the tracked rules, one type per rule.

| Error type | Visible | Codex | LHE Agent |
| --- | --: | --: | --: |
| Out-of-range values | 7 | 4 | 6 |
| Within-record contradiction | 12 | 8 | 9 |
| Duplicates and identity | 8 | 4 | 5 |
| Cross-table inconsistency | 15 | 10 | 9 |
| Text formatting and encoding | 8 | 6 | 4 |
| Placeholders and missing markers | 5 | 3 | 2 |
| Facts needing outside knowledge | 8 | 4 | 3 |
| Cross-release anomaly | 6 | 0 | 2 |
