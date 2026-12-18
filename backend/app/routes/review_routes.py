"""
Sifat — Module 2: Decision Review and Assumption Monitoring.

Assumptions (Eshika's `assumptions` collection) and risks (`risks` collection)
of a decision are monitored together. Each has a review date. A review records
new evidence about one item, gives a verdict, and updates the item's status:

    assumption: supports -> validated, weakens -> active (flagged), contradicts -> invalid
    risk:       still_open -> open, mitigated -> mitigated, occurred -> occurred

Every review is kept in the `reviews` collection, so the history of how an
assumption or risk changed over time is never lost.
"""
from datetime import date, datetime, timedelta, timezone

from bson import ObjectId
from flask import Blueprint, jsonify, request

from .. import activity
from ..db import get_db
from .graph_routes import parse_object_id

review_bp = Blueprint('reviews', __name__, url_prefix='/api')

LEVELS = ('low', 'medium', 'high')
RISK_STATUSES = ('open', 'mitigated', 'occurred')
VERDICTS = {
    'assumption': {'supports': 'validated', 'weakens': 'active', 'contradicts': 'invalid'},
    'risk': {'still_open': 'open', 'mitigated': 'mitigated', 'occurred': 'occurred'},
}
CLOSED = {'assumption': ('invalid',), 'risk': ('mitigated', 'occurred')}
DUE_SOON_DAYS = 7


def to_json(value):
    """MongoDB values -> JSON-friendly values (works on nested dicts and lists)."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: to_json(v) for k, v in value.items() if k != '_seeded'}
    if isinstance(value, list):
        return [to_json(v) for v in value]
    return value


def clean(data, field):
    value = data.get(field)
    return value.strip() if isinstance(value, str) else ''


def parse_date(text):
    """'YYYY-MM-DD' -> UTC datetime, or None."""
    try:
        return datetime.strptime(text, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def review_state(item_type, item, today=None):
    """overdue / due_today / due_soon / scheduled while monitored; closed once settled."""
    if item.get('status') in CLOSED[item_type]:
        return 'closed'
    today = today or date.today()
    due = item['review_date'].date()
    if due < today:
        return 'overdue'
    if due == today:
        return 'due_today'
    if due <= today + timedelta(days=DUE_SOON_DAYS):
        return 'due_soon'
    return 'scheduled'


def risk_score(risk):
    """Likelihood x impact on a 1-3 scale each, so 1 to 9."""
    return (LEVELS.index(risk['likelihood']) + 1) * (LEVELS.index(risk['impact']) + 1)


def item_json(item_type, item, reviews):
    out = to_json(item)
    out['type'] = item_type
    out['review_state'] = review_state(item_type, item)
    out['reviews'] = [to_json(r) for r in reviews]
    if item_type == 'risk':
        out['score'] = risk_score(item)
    return out


def get_decision(db, decision_id):
    oid, error = parse_object_id(decision_id)
    if error:
        return None, None, error
    decision = db.decisions.find_one({'_id': oid})
    if decision is None:
        return None, None, (jsonify({'error': 'Decision not found'}), 404)
    return oid, decision, None


def read_risk_fields(data, partial=False):
    """Validate risk fields. Returns (fields, error_message)."""
    fields = {}
    for name in ('title', 'description', 'owner'):
        if name in data or not partial:
            fields[name] = clean(data, name)
    if 'title' in fields and not fields['title']:
        return None, 'title is required'
    for name in ('likelihood', 'impact'):
        if name in data or not partial:
            value = data.get(name, 'medium' if not partial else None)
            if value not in LEVELS:
                return None, f'{name} must be one of: {", ".join(LEVELS)}'
            fields[name] = value
    if 'review_date' in data or not partial:
        review_date = parse_date(data.get('review_date'))
        if review_date is None:
            return None, 'review_date must be in YYYY-MM-DD format'
        if not partial and review_date.date() < date.today():
            return None, 'review_date cannot be in the past'
        fields['review_date'] = review_date
    return fields, None


@review_bp.route('/risks', methods=['POST'])
def create_risk():
    data = request.get_json(silent=True) or {}
    db = get_db()
    decision_id, decision, error = get_decision(db, data.get('decision_id'))
    if error:
        return error
    fields, message = read_risk_fields(data)
    if message:
        return jsonify({'error': message}), 400

    now = datetime.now(timezone.utc)
    risk = {'decision_id': decision_id, **fields, 'status': 'open', 'review_count': 0,
            'last_verdict': None, 'last_reviewed_at': None, 'created_at': now, 'updated_at': now}
    db.risks.insert_one(risk)
    activity.log_activity(db, decision_id, activity.RISK_CREATED,
                          f"Risk added for monitoring: {risk['title']} (review on {risk['review_date'].date().isoformat()})",
                          {'ref_id': str(risk['_id']), 'title': risk['title']})
    return jsonify(item_json('risk', risk, [])), 201


@review_bp.route('/decisions/<decision_id>/risks', methods=['GET'])
def list_risks(decision_id):
    db = get_db()
    oid, decision, error = get_decision(db, decision_id)
    if error:
        return error
    risks = list(db.risks.find({'decision_id': oid}).sort('review_date', 1))
    return jsonify({'decision': decision['title'], 'count': len(risks),
                    'risks': [item_json('risk', r, []) for r in risks]}), 200


@review_bp.route('/risks/<risk_id>', methods=['PUT'])
def update_risk(risk_id):
    oid, error = parse_object_id(risk_id)
    if error:
        return error
    fields, message = read_risk_fields(request.get_json(silent=True) or {}, partial=True)
    if message:
        return jsonify({'error': message}), 400
    if not fields:
        return jsonify({'error': 'Send at least one of: title, description, owner, likelihood, impact, review_date'}), 400

    db = get_db()
    before = db.risks.find_one({'_id': oid})
    if before is None:
        return jsonify({'error': 'Risk not found'}), 404
    db.risks.update_one({'_id': oid}, {'$set': {**fields, 'updated_at': datetime.now(timezone.utc)}})

    shown = {}
    for name, value in fields.items():
        old = before.get(name)
        if name == 'review_date':
            old, value = old.date().isoformat(), value.date().isoformat()
        if old != value:
            shown[name] = {'from': str(old or ''), 'to': str(value)}
    if shown:
        activity.log_activity(db, before['decision_id'], activity.RISK_UPDATED,
                              f"Risk updated: {fields.get('title') or before['title']} ({', '.join(shown)})",
                              {'ref_id': risk_id, 'title': fields.get('title') or before['title'], 'changes': shown})
    risk = db.risks.find_one({'_id': oid})
    return jsonify(item_json('risk', risk, list(db.reviews.find({'item_id': oid}).sort('created_at', 1)))), 200


@review_bp.route('/risks/<risk_id>', methods=['DELETE'])
def delete_risk(risk_id):
    oid, error = parse_object_id(risk_id)
    if error:
        return error
    db = get_db()
    before = db.risks.find_one({'_id': oid})
    if before is None:
        return jsonify({'error': 'Risk not found'}), 404
    db.risks.delete_one({'_id': oid})
    db.reviews.delete_many({'item_type': 'risk', 'item_id': oid})
    activity.log_activity(db, before['decision_id'], activity.RISK_DELETED,
                          f"Risk removed: {before['title']}", {'ref_id': risk_id, 'title': before['title']})
    return jsonify({'message': 'Risk deleted', '_id': risk_id}), 200


@review_bp.route('/reviews', methods=['POST'])
def record_review():
    data = request.get_json(silent=True) or {}
    item_type = data.get('item_type')
    if item_type not in VERDICTS:
        return jsonify({'error': 'item_type must be assumption or risk'}), 400
    item_id, error = parse_object_id(data.get('item_id'))
    if error:
        return error
    verdict = data.get('verdict')
    if verdict not in VERDICTS[item_type]:
        return jsonify({'error': f'verdict for a {item_type} must be one of: {", ".join(VERDICTS[item_type])}'}), 400
    note = clean(data, 'note')
    if len(note) < 5:
        return jsonify({'error': 'Describe what you found (at least 5 characters)'}), 400

    next_review = None
    if data.get('next_review_date'):
        next_review = parse_date(data['next_review_date'])
        if next_review is None:
            return jsonify({'error': 'next_review_date must be in YYYY-MM-DD format'}), 400
        if next_review.date() <= date.today():
            return jsonify({'error': 'next_review_date must be after today'}), 400

    db = get_db()
    collection = db.assumptions if item_type == 'assumption' else db.risks
    item = collection.find_one({'_id': item_id})
    if item is None:
        return jsonify({'error': f'{item_type.capitalize()} not found'}), 404

    now = datetime.now(timezone.utc)
    reviewer_id, reviewer_name = activity.actor_fields()
    new_status = VERDICTS[item_type][verdict]
    review = {
        'decision_id': item['decision_id'],
        'item_type': item_type,
        'item_id': item_id,
        'item_title': item.get('title', ''),
        'verdict': verdict,
        'note': note,
        'evidence': clean(data, 'evidence'),
        'from_status': item.get('status'),
        'to_status': new_status,
        'next_review_date': next_review,
        'reviewer_id': reviewer_id,
        'reviewer_name': reviewer_name,
        'created_at': now,
    }
    db.reviews.insert_one(review)

    changes = {'status': new_status, 'last_verdict': verdict, 'last_reviewed_at': now, 'updated_at': now}
    if next_review:
        changes['review_date'] = next_review
    collection.update_one({'_id': item_id}, {'$set': changes, '$inc': {'review_count': 1}})

    # The item has been reviewed, so its open review alerts are no longer needed
    db.notifications.update_many({'item_id': item_id, 'kind': f'{item_type}_review', 'read': False},
                                 {'$set': {'read': True}})
    activity.log_activity(db, item['decision_id'], activity.REVIEW_RECORDED,
                          f"{item_type.capitalize()} reviewed: {item.get('title', '')} - {verdict.replace('_', ' ')}"
                          f" ({item.get('status')} to {new_status})",
                          {'ref_id': str(item_id), 'item_type': item_type, 'title': item.get('title'),
                           'verdict': verdict, 'from': item.get('status'), 'to': new_status, 'note': note})

    updated = collection.find_one({'_id': item_id})
    history = list(db.reviews.find({'item_id': item_id}).sort('created_at', 1))
    return jsonify({'review': to_json(review), 'item': item_json(item_type, updated, history)}), 201


@review_bp.route('/decisions/<decision_id>/monitoring', methods=['GET'])
def monitoring_board(decision_id):
    db = get_db()
    oid, decision, error = get_decision(db, decision_id)
    if error:
        return error

    reviews_by_item = {}
    for r in db.reviews.find({'decision_id': oid}).sort('created_at', 1):
        reviews_by_item.setdefault(r['item_id'], []).append(r)

    items = [item_json('assumption', a, reviews_by_item.get(a['_id'], []))
             for a in db.assumptions.find({'decision_id': oid})]
    items += [item_json('risk', r, reviews_by_item.get(r['_id'], []))
              for r in db.risks.find({'decision_id': oid})]
    items.sort(key=lambda i: (i['review_state'] == 'closed', i['review_date']))

    states = [i['review_state'] for i in items]
    summary = {
        'overdue': states.count('overdue'),
        'due_soon': states.count('due_today') + states.count('due_soon'),
        'monitored': len(items) - states.count('closed'),
        'closed': states.count('closed'),
        'assumptions': {s: sum(1 for i in items if i['type'] == 'assumption' and i['status'] == s)
                        for s in ('active', 'validated', 'invalid')},
        'risks': {s: sum(1 for i in items if i['type'] == 'risk' and i['status'] == s) for s in RISK_STATUSES},
    }
    return jsonify({'decision': decision['title'], 'summary': summary, 'items': items}), 200
