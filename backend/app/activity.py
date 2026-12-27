"""
Pritam — Module 3: shared activity log.

Every important thing that happens to a decision is appended to the
`activity_logs` collection. Records are only ever added, never changed or
deleted, so editing or resubmitting a decision keeps the earlier history.

    {decision_id, type, actor_id, actor_name, description, metadata, created_at}

`log_activity` never raises: the operation that triggered it has already been
saved, so a logging problem must not turn it into an error response. A failed
write is reported with logger.error together with the whole record, so the
event can be recovered from the server log instead of vanishing silently.
"""
import json
import logging
from datetime import datetime, timezone

from .auth import current_user

logger = logging.getLogger(__name__)

# Activity types (the `type` field). The timeline page maps each one to an icon.
DECISION_CREATED = 'decision_created'
DECISION_UPDATED = 'decision_updated'
APPROVERS_ASSIGNED = 'approvers_assigned'
SUBMITTED = 'submitted_for_approval'
RESUBMITTED = 'resubmitted_for_approval'
APPROVED = 'approved'
REJECTED = 'rejected'
CHANGES_REQUESTED = 'changes_requested'
IMPLEMENTED = 'implemented'
EVIDENCE_UPLOADED = 'evidence_uploaded'
EVIDENCE_DELETED = 'evidence_deleted'
ASSUMPTION_CREATED = 'assumption_created'
ASSUMPTION_UPDATED = 'assumption_updated'
ASSUMPTION_DELETED = 'assumption_deleted'
TASK_CREATED = 'task_created'
TASK_STATUS_CHANGED = 'task_status_changed'
RISK_ASSESSED = 'risk_assessed'
TRANSCRIPT_ADDED = 'transcript_added'

# Sifat: task follow-up, decision review and assumption monitoring
TASK_UPDATED = 'task_updated'
TASK_DELETED = 'task_deleted'
RISK_CREATED = 'risk_created'
RISK_UPDATED = 'risk_updated'
RISK_DELETED = 'risk_deleted'
REVIEW_RECORDED = 'review_recorded'

SUBMIT_TYPES = (SUBMITTED, RESUBMITTED)
# Pritam: outcome tracking (result of an implemented decision)
OUTCOME_RECORDED = 'outcome_recorded'
OUTCOME_UPDATED = 'outcome_updated'

REVIEW_TYPES = (APPROVED, REJECTED, CHANGES_REQUESTED)

_indexed_dbs = set()


def ensure_indexes(db):
    """Create the activity_logs indexes once per database (safe to repeat)."""
    key = id(db)
    if key in _indexed_dbs:
        return
    db.activity_logs.create_index([('decision_id', 1), ('created_at', 1)])
    db.activity_logs.create_index([('type', 1)])
    _indexed_dbs.add(key)


def actor_fields():
    """(actor_id, actor_name) of the logged-in user, or (None, None)."""
    try:
        user = current_user()
    except Exception:
        return None, None
    if not user:
        return None, None
    return user['_id'], user.get('name')


def log_activity(db, decision_id, type, description, metadata=None, actor=None):
    """
    Append one event. Returns True if it was stored, False if not. Never raises.
    `actor` may be (id, name) to override the logged-in user.
    """
    actor_id, actor_name = actor if actor is not None else actor_fields()
    record = {
        'decision_id': decision_id,
        'type': type,
        'actor_id': actor_id,
        'actor_name': actor_name,
        'description': description,
        'metadata': metadata or {},
        'created_at': datetime.now(timezone.utc),
    }
    try:
        ensure_indexes(db)
        db.activity_logs.insert_one(record)
        return True
    except Exception:
        logger.exception('ACTIVITY LOG WRITE FAILED - event not stored: %s',
                         json.dumps(record, default=str))
        return False


def approval_round(db, decision_id):
    """Number of times the decision has been submitted so far (0 = never logged)."""
    return db.activity_logs.count_documents({'decision_id': decision_id, 'type': {'$in': list(SUBMIT_TYPES)}})
