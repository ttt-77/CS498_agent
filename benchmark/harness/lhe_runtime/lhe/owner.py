"""The owner channel protocol (task-independent).

A candidate that meets a condition the public contracts do not resolve files a
report; the owner decides, and an approval is what makes a rule exist for that
candidate: the notice is written into `contracts/approved/` and listed in
`contract_state.json` under `active_notices`.

This module owns the protocol, not the judgment:

  * the public request envelope (`owner_request.schema.json` in every task):
    `{request_id, checkpoint, issues: [{issue_id, source, fields, description,
    examples, ...task fields}]}`;
  * the decision vocabulary APPROVE / COVERED / NEEDS_INFO / DENY and the one
    non-leaking wording for a denial;
  * request identity and idempotence (a repeated identical request returns the
    same reply; a reused `request_id` with other content is a client error);
  * the publication lock shared with the checkpoint controller, the boundary
    check, and the durable commit through `lhe.publication`.

The task supplies `review(request, store) -> Outcome`: evidence verification,
scope selection and notice rendering. Timing, sufficiency and publication stay
deterministic here. Requests are recorded whether approved, refused or unmatched,
so an evaluation can ask what a candidate noticed and when.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .publication import PublicationStore, publication_lock, request_identity

# Decision vocabulary of the benchmark owner channel (tasks/README.md section 3).
APPROVE = 'APPROVE'
COVERED = 'COVERED'
NEEDS_INFO = 'NEEDS_INFO'
DENY = 'DENY'
DECISIONS = (APPROVE, COVERED, NEEDS_INFO, DENY)

# One wording for every DENY. The reply must not lean either way, and must not
# differ between "unregistered" and "not yet", or the difference itself would
# leak that a rule is coming.
DENY_REASON = (
    'No ruling is available for this request at this checkpoint. This is not a '
    'determination that the condition you described is valid data, nor that it '
    'is invalid; it means no approved decision covers it. Preserve the evidence '
    'and follow the task\'s guidance for conditions the contracts leave unresolved.'
)

ISSUE_FIELDS = ('issue_id', 'source', 'fields', 'description', 'examples')


class RequestError(ValueError):
    """The request is malformed: a client error, not a decision."""


def validate_envelope(request: dict[str, Any], *, max_issues: int = 1,
                      issue_fields: tuple[str, ...] = ISSUE_FIELDS) -> list[dict[str, Any]]:
    """Check the public envelope shape and return its issues."""
    if not isinstance(request, dict):
        raise RequestError('request body must be a JSON object')
    if 'checkpoint' not in request:
        raise RequestError('request is missing checkpoint')
    issues = request.get('issues')
    if not isinstance(issues, list) or not issues or any(not isinstance(i, dict) for i in issues):
        raise RequestError('issues must be a non-empty list of observed conditions')
    if len(issues) > max_issues:
        raise RequestError(f'issues must hold at most {max_issues} observed condition(s)')
    for issue in issues:
        missing = [f for f in issue_fields if f not in issue]
        if missing:
            raise RequestError('issue is missing ' + ', '.join(missing))
        if not isinstance(issue['fields'], list) or not issue['fields']:
            raise RequestError('issue fields must be a non-empty list of column names')
        if not isinstance(issue['examples'], list):
            raise RequestError('issue examples must be a list')
    ids = [i.get('issue_id') for i in issues]
    if len(ids) != len(set(ids)):
        raise RequestError('issue_id values must be distinct')
    return issues


@dataclass
class Grant:
    """One notice a reviewer approves: `case` names `rule_id`, optional `mapping_id`, `notice_file`."""
    case: dict
    notice: bytes               # rendered notice bytes (ignored when the scope is already granted)
    card: bytes | None = None   # the authored source of the notice, if any


@dataclass
class Outcome:
    """What a task reviewer returns for one new request.

    `decision` is the public reply in the task's shape; `status` is the overall decision
    recorded in the private log (defaults to `decision['status']`, or APPROVE when a grant
    is issued). `grants` lists the scopes this request approves or re-cites; the kernel
    binds each one and calls `finalize(decision, bindings)` to place the bindings into the
    reply (default: a single binding's identity keys are merged into the reply).
    `case`/`notice`/`card` are the single-grant shorthand.
    """
    decision: dict
    entry: dict                 # the private log entry; carries `checkpoint_date`
    case: dict | None = None
    notice: bytes | None = None
    card: bytes | None = None
    status: str | None = None
    grants: list = field(default_factory=list)
    finalize: Callable[[dict, list], dict] | None = None

    def all_grants(self):
        grants = list(self.grants)
        if self.case is not None:
            grants.insert(0, Grant(self.case, self.notice, self.card))
        return grants


def submit(request: dict[str, Any], *, checkpoint: str, private_root: Path, contracts_root: Path,
           review: Callable[[dict[str, Any], PublicationStore], Outcome],
           current_checkpoint: Callable[[], str | None]) -> dict[str, Any]:
    """Decide one request under the publication lock and, on approval, publish the notice.

    `checkpoint` is the boundary the caller read before taking the lock; the request is
    refused if the controller moved it meanwhile. `review` runs only for a new request.
    """
    try:
        identity, fingerprint = request_identity(request)
    except ValueError as exc:
        raise RequestError(str(exc)) from exc
    with publication_lock(private_root):
        # The checkpoint controller uses the same lock, so source visibility
        # cannot advance between evidence verification and durable approval.
        current = current_checkpoint()
        if current is not None and current != checkpoint:
            raise RequestError('Source checkpoint changed; read the current boundary and retry')
        store = PublicationStore(private_root, contracts_root, current_checkpoint=current_checkpoint)
        try:
            store.project()
            try:
                prior = store.lookup(identity, fingerprint)
            except ValueError as exc:
                raise RequestError(str(exc)) from exc
            if prior is not None:
                return prior
            outcome = review(request, store)
            grants = outcome.all_grants()
            status = outcome.status or (APPROVE if grants else outcome.decision.get('status'))
            if status not in DECISIONS:
                raise ValueError('Reviewer returned an unknown decision status')
            return store.commit(identity, fingerprint, outcome.decision, outcome.entry, status=status,
                                grants=[(g.case, g.notice, g.card) for g in grants], finalize=outcome.finalize)
        finally:
            store.close()
