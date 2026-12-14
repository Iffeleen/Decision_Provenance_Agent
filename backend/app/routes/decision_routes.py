"""
Ifreet — Feature 1: Decision Intake Form (backend).

POST /api/decisions creates a decision using the same schema as Pritam's
seed data (title, description, purpose, proposed_by, decision_date, status),
plus `importance`, so new decisions show up in the graph view straight away.
Reading decisions (GET) lives in graph_routes.py.
"""
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request

from ..auth import roles_required
from .. import activity
from ..db import get_db
from .graph_routes import serialize_doc

decision_bp = Blueprint('decisions', __name__, url_prefix='/api')

# field name -> (minimum length, maximum length)
TEXT_FIELDS = {
    'title': (3, 200),
    'description': (10, 2000),
    'purpose': (10, 2000),
    'proposed_by': (2, 100),
}
IMPORTANCE_LEVELS = ('low', 'medium', 'high', 'critical')


def clean_text(data, field):
    value = data.get(field)
    return value.strip() if isinstance(value, str) else ''


@decision_bp.route('/decisions', methods=['POST'])
@roles_required('proposer', 'admin')  # Eshika RBAC
def create_decision():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Request body must be a JSON object'}), 400

    errors = {}
    decision = {}

    for field, (min_len, max_len) in TEXT_FIELDS.items():
        value = clean_text(data, field)
        if not min_len <= len(value) <= max_len:
            errors[field] = f'Must be {min_len} to {max_len} characters'
        decision[field] = value

    importance = clean_text(data, 'importance').lower()
    if importance not in IMPORTANCE_LEVELS:
        errors['importance'] = f'Must be one of: {", ".join(IMPORTANCE_LEVELS)}'
    decision['importance'] = importance

    try:
        decision_date = datetime.strptime(clean_text(data, 'decision_date'), '%Y-%m-%d')
        decision['decision_date'] = decision_date.replace(tzinfo=timezone.utc)
    except ValueError:
        errors['decision_date'] = 'Must be a date in YYYY-MM-DD format'

    if errors:
        return jsonify({'errors': errors}), 400

    now = datetime.now(timezone.utc)
    decision.update({'status': 'draft', 'created_by': g.user['_id'],  # Eshika: owner, for the approval chain
                     'created_at': now, 'updated_at': now})
    db = get_db()
    db.decisions.insert_one(decision)
    # Pritam (Module 3): keep the original wording so "Why?" can show it after later edits.
    activity.log_activity(
        db, decision['_id'], activity.DECISION_CREATED,
        f"Decision created: {decision['title']}",
        {'original': {f: decision[f] for f in ('title', 'description', 'purpose', 'proposed_by', 'importance')}})
    return jsonify(serialize_doc(decision)), 201


@decision_bp.route('/intake/decisions', methods=['GET'])
def list_intake_decisions():
    """Decision picker for the intake page: the team's own decisions plus the seeded examples."""
    docs = get_db().decisions.find(
        {'title': {'$exists': True, '$ne': ''}},  # skips old test records that have no title
        {'title': 1, 'importance': 1, 'status': 1, '_seeded': 1, 'created_at': 1},
    ).sort('created_at', -1)
    decisions = [{'_id': str(d['_id']), 'title': d['title'], 'importance': d.get('importance'),
                  'status': d.get('status'), 'sample': bool(d.get('_seeded'))} for d in docs]
    return jsonify({'decisions': decisions}), 200
