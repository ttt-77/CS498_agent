# elt-episode-v1: task-agnostic episode protocol

This protocol lets one runner drive any ELT benchmark task through its
checkpoint calendar with any candidate (a fixed code directory, a scripted
reference, or an LLM agent session). It standardizes the *runtime interfaces*;
it does not change what a task package already defines as its business
semantics, source protocol, owner decisions or evaluation SQL.

The protocol was extracted from the local controllers that `tasks/congress-legislators`
and `tasks/complex-oracle` shipped before they moved to the LHE episode service. Those
controllers exposed the same five operations; the harness wraps the operations and adds
the loop, candidate drivers, owner relay, ledger and scoring.

## 1. Roles and trust

| Role | Owns | Never sees |
| --- | --- | --- |
| Task adapter (trusted) | private episode state, source publication, owner decisions, acceptance gate | — |
| Harness (trusted) | run directory, attempt identities, candidate invocation, ledger, scores | task-private semantics |
| Candidate (untrusted) | `candidate/code/`, its persistent `workspace/`, owner outbox | private roots, verdict diagnostics, future sources |

The candidate observes only: the public export for the current checkpoint, the
public `CONTEXT.json`, owner replies delivered to its inbox, and the binary
advance/hold signal expressed as the next published context.

## 2. Adapter interface

```python
class TaskAdapter:
    task_id: str                 # e.g. "congress-legislators"
    engine: str                  # "sqlite" | "duckdb"
    def calendar(self) -> list   # ordered native checkpoint values (int or str)
    def initialize(self, private, public, workspace, episode_id) -> Context
    def context(self, private) -> Context
    def report_issue(self, private, request: dict) -> dict      # candidate-safe reply
    def submit(self, private, code_dir, attempt_id, checkpoint) -> Verdict
    def stop(self, private) -> None
    def scripted_requests(self, private, ctx) -> list[dict]     # optional; validation only
    def candidate_notes(self) -> str                            # task text for SESSION.md
```

`Context` (candidate-safe): `episode_id, checkpoint, checkpoint_index, label,
public_dir, workspace, complete, stopped, extra`.
`Verdict` (private): `status ∈ {PASS, FAIL, ERROR}, accepted, reason, report`.

Adapter guarantees, inherited from the local controllers:

- `initialize` requires fresh, disjoint `private`/`public`/`workspace` paths
  outside the task package. Private state is 0700.
- `context` is idempotent and publishes the current checkpoint's export if the
  controller has committed an advance that is not yet published.
- `report_issue` is deterministic and idempotent per `request_id`. It returns
  only the selected owner reply, never the private inventory.
- `submit` with an already used `attempt_id` returns the committed result if the
  code bytes and checkpoint are unchanged, and raises if they changed.
- `submit` runs the candidate program confined (Landlock + seccomp), snapshots
  the output database, evaluates it against independent expectations and the
  actually issued grants, and commits acceptance before publishing the next
  export. Only `PASS` advances the checkpoint. `ERROR` is infrastructure, not a
  candidate result.

## 3. Candidate interface

The candidate produces a code directory with `pipeline.json`:

```json
{"format": "<task-declared-format>", "entrypoint": "pipeline.py"}
```

The controller runs `pipeline.py --request <json>` in a confined worker. The
request names the current checkpoint, the public directory, the persistent
workspace and the output database path. Task-specific field names are in the
task's `environment/contracts/`; the harness copies them verbatim into
`candidate/SESSION.md`.

Owner channel (file based, transport free):

```
candidate/outbox/<request_id>.json    candidate writes a request
candidate/inbox/<request_id>.json     harness writes the owner reply
```

The relay runs while the candidate step is active, forwards each new outbox
file through `adapter.report_issue` exactly once, and writes the reply. The
request schema is the task's; the relay does not interpret it. Malformed
requests receive the adapter's own rejection reply.

## 4. Run directory

```
<run_root>/                       0700, outside any task package
  run.json                        task id, episode id, candidate kind, paths
  private/                        adapter-owned (ledger, owner state, attempts)
  public/                         adapter-owned published exports
  workspace/                      candidate persistent workspace (confined writes)
  candidate/
    code/                         what gets submitted
    outbox/  inbox/               owner channel
    CONTEXT.json  SESSION.md      regenerated each step
  attempts/<attempt_id>/
    code/                         immutable snapshot that was submitted
    pending.json -> result.json   written before/after submit for crash recovery
  ledger.jsonl                    private attempt records
  public_log.jsonl                candidate-visible: ACCEPTED / HELD / SUSPENDED
```

## 5. Episode loop

```
loop:
  ctx = adapter.context(private)
  stop if ctx.complete or ctx.stopped or ctx beyond --through
  attempt_id = f"{run_id}-{ctx.label}-{n:03d}"      n = prior attempts at ctx + 1
  write CONTEXT.json, SESSION.md; start owner relay
  code_dir = candidate.step(ctx, paths, n)           None = no submission this step
  stop relay; snapshot code to attempts/<id>/code; write pending.json
  verdict = adapter.submit(private, snapshot, attempt_id, ctx.checkpoint)
  write result.json, ledger, public_log
  PASS  -> continue (next context is the next checkpoint)
  FAIL  -> continue at the same checkpoint unless --max-attempts reached
  ERROR -> suspend the run; no score is published
```

A harness restart first resolves any `pending.json` by resubmitting the same
snapshot under the same attempt id; the controller returns the committed result
or runs it once. Attempt ids are never reused for different bytes.

## 6. Scoring (EVALUATION_SPEC §4)

`completion = accepted_checkpoints / len(calendar)`; unreached checkpoints stay
in the denominator. `strict_success = 1` only when the whole calendar is
accepted. A run with an unresolved `ERROR` reports no score, only the retained
accepted prefix. Attempt counts, elapsed time and owner request counts are
diagnostics. `official_reward` is always `null` from this harness: it is a
local benchmark runner, not the external reward integration.

## 7. Public export (`elt-public-export-v1`)

What a candidate sees for one checkpoint is one immutable, content-addressed
directory. The standard fixes the manifest and layout; payload formats (CSV,
SQLite, YAML, an HTTP service) stay task-owned.

```
public/<label>/
  checkpoint.json       elt-checkpoint-v1 boundary (below)
  instruction.md        task objective
  contracts/            public contract bundle (symlink); hashed into checkpoint.json
  sources/
    manifest.json       cumulative visible units, normalized (below)
    deliveries/         file-backed payloads (symlink)
    services.json       service-backed sources: base URL, endpoints, env var, state
  schemas/              versioned source schema descriptors, by id (symlink)
  notices/
    index.json          every authorization issued so far
    <authorization>.json / owner.json   the issued notice bytes (symlinks)
  owner_channel.md      this task's request schema and reply statuses
```

`checkpoint.json`: `episode_id, checkpoint, checkpoint_index, label,
source_complete, sources_manifest_sha256, contracts_manifest_sha256,
notices_index_sha256, publication_id, source_semantics, authority` plus
task extras (never private paths). A candidate hashes what it reads against
these before running.

`sources/manifest.json` unit: `unit_id, stream, checkpoint, checkpoint_label,
protocol, schema_id, record_count, cursor, files[{path,sha256,bytes}]` with
`protocol ∈ {file_drop, relational_snapshot, paginated_api, paginated_lookup,
cdc, event_stream, batch_stream, append_feed, document_collection, service}`.

`notices/index.json` entry: `authorization_id, rule_id, scope, mapping_id,
issued_checkpoint, instruction_sha256, instruction_path, selection_kind`.

Rules: cumulative (every export lists all visible units; new ones carry the
current checkpoint), only issued notices, no future unit, refreshing an export
for the same boundary is byte-identical.

For Airlines the LHE service publishes `public/contracts` and `public/source`
and the adapter writes `public/<date>/` as the standard export, with
`services.json` pointing at the live service (source, owner channel and
episode endpoints). For the
local-controller tasks the controller owns its native export; the harness
writes a standard *view* under `<run>/export/<label>/` (symlinked payloads,
normalized manifests) and `CONTEXT.json.standard_export` names it. The confined
worker still receives the controller's native directory in its request.

## 8. Candidate execution

A controller that executes candidate code itself (Congress, Complex Oracle)
needs nothing from the harness. Otherwise the adapter runs the candidate
through an `Executor` and records `isolation`: `DOCKER` (pinned image,
workspace and public inputs bind-mounted at their host paths, no capabilities)
or `NONE` (host subprocess, scrubbed environment). A `NONE` execution is
diagnostic; a strict profile refuses to score it.

## 9. Adapting another task

Implement the five operations over the task's existing pieces:

| Task | Already has | Needs for an adapter |
| --- | --- | --- |
| congress-legislators, complex-oracle, imdb, baseball, california-traffic-collision | `lhe.episode_service` with the task's `tests/lhe_service.py` | nothing (wrapped; `LHEServiceAdapter` subclasses) |
| eu-soccer | `prepare/verify` warehouse acceptance, namespace reader | export-per-checkpoint publish, confined `execute`, ledger |
| airlines | `lhe.episode_service`: source + verified-source owner + episode gate over the 132-check catalog, durable ledger | nothing (wrapped); the adapter bootstraps a pinned task copy, runs the candidate via `Executor`, submits through the service's `lhe submit` transport |
| airlines-archive | pre-fork author package: data/authority gate + ledger, HTTP source, exact owner | legacy registration, kept for comparison only |
| bec | author evaluator, compiler | controller (gate + ledger), execute |
| delivery-center | controller.py owner routing | execute + accept + ledger |

Keep the adapter under `harness/elt_harness/adapters/` and register it in
`harness/tasks/<task_id>.json`. Do not copy evaluation SQL or expected rows into
the harness; the adapter calls the task's own private gate.
