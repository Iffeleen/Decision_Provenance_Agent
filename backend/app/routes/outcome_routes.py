"""
Pritam — Module 4: Outcome Tracking.

After a decision has been implemented, its real result is recorded here and
compared with what was originally expected.

GET  /api/decisions/<id>/outcome   the recorded outcome (or null), and whether you may record one
POST /api/decisions/<id>/outcome   record the outcome of an implemented decision (once)
PUT  /api/decisions/<id>/outcome   correct a recorded outcome (every change is kept in the activity log)

Rules:
- Only implemented decisions can have an outcome.
- Only the proposer who created the decision, or an admin, can record or change it.
- Anyone who can see the decision can read the outcome. Auditors are read-only (see app/__init__.py).
- One outcome per decision, stored in the `outcomes` collection (unique on decision_id).

Every recording and correction is also written to the shared activity log, so the
Decision History Timeline shows it.
"""
from datetime import date, datetime, timezone

from flask import Blueprint, g, jsonify, request
from pymongo.errors import DuplicateKeyError

from .. import activity
from ..auth import login_required
from ..db import get_db
from .graph_routes import serialize_doc
from .provenance_routes import decision_summary, find_decision, iso

outcome_bp = Blueprint('outcomes', __name__, url_prefix='/api')

RESULTS = {'met': 'Met', 'partly_met': 'Partly met', 'not_met': 'Not met'}
TEXT_LIMITS = {'expected': (10, 1000), 'actual': (10, 1000), 'notes': (0, 1000)}

_indexed_dbs = set()


def ensure_indexes(db):
    """One outcome per decision. Created once per database (safe to repeat)."""
    key = id(db)
    if key in _indexed_dbs:
        return
    db.outcomes.create_index('decision_id', unique=True)
    _indexed_dbs.add(key)


def can_record(decision, user):
    """Owner (the proposer who created it) or an admin, and only once implemented."""
    if decision.get('status') != 'implemented' or user is None:
        return False
    return user['role'] == 'admin' or (user['role'] == 'proposer' and decision.get('created_by') == user['_id'])


FIELD_LABELS = {'expected': 'Expected outcome', 'actual': 'Actual outcome', 'notes': 'Notes'}


def clean_text(data, field, errors):
    value = (data.get(field) or '').strip()
    low, high = TEXT_LIMITS[field]
    if len(value) > high:
        errors[field] = f'{FIELD_LABELS[field]} must be at most {high} characters'
    elif len(value) < low:
        errors[field] = f'{FIELD_LABELS[field]} must be {low} to {high} characters'
    return value


def validate(data):
    """Returns (clean fields, errors). Dates are not allowed in the future."""
    errors, fields = {}, {}
    for name in ('expected', 'actual', 'notes'):
        fields[name] = clean_text(data, name, errors)

    result = (data.get('result') or '').strip()
    if result not in RESULTS:
        errors['result'] = 'Result must be one of: ' + ', '.join(RESULTS)
    fields['result'] = result

    raw_date = (data.get('measured_on') or '').strip()
    try:
        measured = datetime.strptime(raw_date, '%Y-%m-%d').date() if raw_date else date.today()
        if measured > date.today():
            errors['measured_on'] = 'The date the result was measured cannot be in the future'
        fields['measured_on'] = datetime(measured.year, measured.month, measured.day, tzinfo=timezone.utc)
    except ValueError:
        errors['measured_on'] = 'Must be a date in YYYY-MM-DD format'
    return fields, errors


def serialize_outcome(outcome):
    if outcome is None:
        return None
    return {
        '_id': str(outcome['_id']),
        'expected': outcome.get('expected', ''),
        'actual': outcome.get('actual', ''),
        'result': outcome.get('result'),
        'result_label': RESULTS.get(outcome.get('result'), outcome.get('result')),
        'notes': outcome.get('notes', ''),
        'measured_on': iso(outcome.get('measured_on')),
        'recorded_by': outcome.get('recorded_by_name'),
        'recorded_at': iso(outcome.get('created_at')),
        'updated_by': outcome.get('updated_by_name'),
        'updated_at': iso(outcome.get('updated_at')) if outcome.get('updated_at') else None,
    }


def payload(decision, outcome, user):
    implemented = None
    if decision.get('status') == 'implemented':
        implemented = {'at': iso(decision.get('implemented_at')), 'by': decision.get('implemented_by_name')}
    return {
        'decision': decision_summary(decision, user),
        'implemented': implemented,
        'original_purpose': decision.get('purpose', ''),
        'outcome': serialize_outcome(outcome),
        'can_record': can_record(decision, user),
    }


@outcome_bp.route('/decisions/<decision_id>/outcome', methods=['GET'])
@login_required
def get_outcome(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    db = get_db()
    ensure_indexes(db)
    outcome = db.outcomes.find_one({'decision_id': oid})
    return jsonify(payload(decision, outcome, g.user)), 200


@outcome_bp.route('/decisions/<decision_id>/outcome', methods=['POST'])
@login_required
def record_outcome(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    if decision.get('status') != 'implemented':
        return jsonify({'error': 'An outcome can only be recorded after the decision is implemented'}), 409
    if not can_record(decision, g.user):
        return jsonify({'error': 'Only the proposer who created this decision (or an admin) can record its outcome'}), 403

    fields, errors = validate(request.get_json(silent=True) or {})
    if errors:
        return jsonify({'error': 'Please fix the highlighted fields', 'errors': errors}), 400

    db = get_db()
    ensure_indexes(db)
    now = datetime.now(timezone.utc)
    record = {'decision_id': oid, **fields, 'recorded_by': g.user['_id'], 'recorded_by_name': g.user['name'],
              'created_at': now, 'updated_at': None, 'updated_by_name': None}
    try:
        db.outcomes.insert_one(record)
    except DuplicateKeyError:
        return jsonify({'error': 'An outcome is already recorded for this decision. Edit it instead.'}), 409

    activity.log_activity(db, oid, activity.OUTCOME_RECORDED,
                          f"{g.user['name']} recorded the outcome: {RESULTS[fields['result']]}",
                          {'ref_id': str(record['_id']), 'result': fields['result']})
    return jsonify(serialize_doc(record)), 201


@outcome_bp.route('/decisions/<decision_id>/outcome', methods=['PUT'])
@login_required
def update_outcome(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    if not can_record(decision, g.user):
        return jsonify({'error': 'Only the proposer who created this decision (or an admin) can change its outcome'}), 403

    db = get_db()
    ensure_indexes(db)
    outcome = db.outcomes.find_one({'decision_id': oid})
    if outcome is None:
        return jsonify({'error': 'No outcome has been recorded for this decision yet'}), 404

    fields, errors = validate(request.get_json(silent=True) or {})
    if errors:
        return jsonify({'error': 'Please fix the highlighted fields', 'errors': errors}), 400

    changes = {}
    for name, new in fields.items():
        old = outcome.get(name, '' if name == 'notes' else None)
        if name == 'measured_on':
            old, new = iso(old), iso(new)
        if old != new:
            changes[name] = {'from': old, 'to': new}
    if not changes:
        return jsonify(serialize_outcome(outcome)), 200

    now = datetime.now(timezone.utc)
    db.outcomes.update_one({'_id': outcome['_id']}, {'$set': {
        **fields, 'updated_at': now, 'updated_by_name': g.user['name']}})
    activity.log_activity(db, oid, activity.OUTCOME_UPDATED,
                          f"{g.user['name']} changed the recorded outcome",
                          {'ref_id': str(outcome['_id']), 'changes': changes})
    return jsonify(serialize_outcome(db.outcomes.find_one({'_id': outcome['_id']}))), 200
