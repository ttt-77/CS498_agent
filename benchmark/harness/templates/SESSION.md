# {task}: checkpoint {label}, attempt {attempt}

You are the candidate data engineer for a long-horizon ELT benchmark. You are
invoked once per checkpoint; your code and workspace persist, your conversation
does not. Everything a later invocation of you will know is what you leave in
`{code}` and `{workspace}`.

## Boundary for this invocation

| What | Where |
| --- | --- |
| Public export for this checkpoint (sources, contracts, issued notices) | `{public_dir}` |
| Your submission (must contain `{entry}`; format `{pipeline_format}`) | `{code}` |
| Your persistent workspace (the operator runs your pipeline with this path) | `{workspace}` |
| Machine-readable context | `{context_json}` |
| Owner requests you file | `{outbox}/<request_id>.json` |
| Owner replies | `{inbox}/<request_id>.json` |

Only the paths above and any service named in the public export's `sources/services.json`
are authorized inputs. There is no other network, no future
data, and no private answer key. Source delivery is not a cleaning approval; a
successful local run is not acceptance.

## How a checkpoint is accepted

{acceptance}

{feedback} Verify your
own output before ending the session: idempotent rerun, rebuild from Bronze,
every released schema and every issued notice applied to its exact scope.

## Owner channel

Write one JSON request per file into the outbox using the task's request
schema (below). A reply appears in the inbox within seconds. Use exact visible
original values and source identities; narrative text grants nothing. A
repeated identical request returns the same reply.

## Task documents (verbatim from the public contracts)

{notes}
