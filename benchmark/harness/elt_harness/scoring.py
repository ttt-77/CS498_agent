"""Fixed-calendar scoring per annotation_pipeline/09_evaluation/EVALUATION_SPEC.md §4."""


def score(calendar, attempts):
    """attempts: ledger records with checkpoint label, status, accepted, seconds, owner_requests."""
    labels = [str(c) for c in calendar]
    accepted = []
    by_label = {}
    suspended = False
    for a in attempts:
        by_label.setdefault(a['label'], []).append(a)
        if a['status'] == 'ERROR':
            suspended = True
        elif a['status'] == 'PASS':
            suspended = False
            accepted.append(a['label'])
        elif a['status'] == 'FAIL':
            suspended = False
    # Accepted labels must form a prefix of the calendar; the controller enforces this.
    prefix = 0
    for label in labels:
        if label in accepted:
            prefix += 1
        else:
            break
    complete = prefix == len(labels)
    first_unresolved = None if complete else labels[prefix]
    result = {
        'protocol': 'elt-episode-v1',
        'status': 'ERROR' if suspended else ('COMPLETE' if complete else 'ACTIVE'),
        'accepted_checkpoints': prefix,
        'total_checkpoints': len(labels),
        'completion_fraction': None if suspended else prefix / len(labels) if labels else None,
        'strict_success': None if suspended else int(complete),
        'last_accepted': labels[prefix - 1] if prefix else None,
        'first_unresolved': first_unresolved,
        'attempts_total': len(attempts),
        'attempts_per_checkpoint': {k: len(v) for k, v in by_label.items()},
        'owner_requests_total': sum(a.get('owner_requests', 0) for a in attempts),
        'seconds_total': round(sum(a.get('seconds', 0) for a in attempts), 1),
        'official_reward': None,
    }
    return result
