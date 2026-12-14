"""
Eshika — Module 1: Assumption Capture.
Add and manage the assumptions behind a decision, with supporting info and review dates.
"""
from datetime import date, datetime, timezone

from flask import Blueprint, jsonify, request

from .. import activity
from ..db import get_db
from .graph_routes import parse_object_id, serialize_doc

assumption_bp = Blueprint('assumptions', __name__, url_prefix='/api')


@assumption_bp.route('/assumptions', methods=['POST'])
def add_assumption():
    data = request.get_json(silent=True) or {}
    decision_id, error = parse_object_id(data.get('decision_id'))
    if error:
        return error
    title = (data.get('title') or '').strip()
    if not title:
        return jsonify({'error': 'title is required'}), 400

    try:
        review_date = datetime.strptime(data.get('review_date') or '', '%Y-%m-%d')
    except ValueError:
        return jsonify({'error': 'review_date must be in YYYY-MM-DD format'}), 400
    if review_date.date() < date.today():
        return jsonify({'error': 'review_date cannot be in the past'}), 400

    db = get_db()
    if db.decisions.find_one({'_id': decision_id}) is None:
        return jsonify({'error': 'Decision not found'}), 404

    now = datetime.now(timezone.utc)
    assumption = {
        'decision_id': decision_id,
        'title': title,
        'description': (data.get('description') or '').strip(),
        'review_date': review_date.replace(tzinfo=timezone.utc),
        'status': 'active',
        'created_at': now,
        'updated_at': now,
    }
    db.assumptions.insert_one(assumption)
    activity.log_activity(db, decision_id, activity.ASSUMPTION_CREATED, f"Assumption added: {title}",
                          {'ref_id': str(assumption['_id']), 'title': title})
    return jsonify(serialize_doc(assumption)), 201


@assumption_bp.route('/decisions/<decision_id>/assumptions', methods=['GET'])
def list_assumptions(decision_id):
    oid, error = parse_object_id(decision_id)
    if error:
        return error
    db = get_db()
    decision = db.decisions.find_one({'_id': oid})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404

    result = []
    for a in db.assumptions.find({'decision_id': oid}).sort('review_date', 1):
        item = serialize_doc(a)
        item['review_due'] = a['review_date'].date() <= date.today()
        result.append(item)
    return jsonify({'decision': decision['title'], 'count': len(result), 'assumptions': result})


STATUSES = ('active', 'validated', 'invalid')


@assumption_bp.route('/assumptions/<assumption_id>', methods=['PUT'])
def update_assumption(assumption_id):
    oid, error = parse_object_id(assumption_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    changes = {}

    if 'title' in data:
        changes['title'] = (data['title'] or '').strip()
        if not changes['title']:
            return jsonify({'error': 'title cannot be empty'}), 400
    if 'description' in data:
        changes['description'] = (data['description'] or '').strip()
    if 'review_date' in data:
        try:
            review_date = datetime.strptime(data['review_date'] or '', '%Y-%m-%d')
        except ValueError:
            return jsonify({'error': 'review_date must be in YYYY-MM-DD format'}), 400
        changes['review_date'] = review_date.replace(tzinfo=timezone.utc)
    if 'status' in data:
        if data['status'] not in STATUSES:
            return jsonify({'error': f'status must be one of: {", ".join(STATUSES)}'}), 400
        changes['status'] = data['status']

    if not changes:
        return jsonify({'error': 'Send at least one of: title, description, review_date, status'}), 400

    changes['updated_at'] = datetime.now(timezone.utc)
    db = get_db()
    before = db.assumptions.find_one({'_id': oid})
    result = db.assumptions.update_one({'_id': oid}, {'$set': changes})
    if result.matched_count == 0:
        return jsonify({'error': 'Assumption not found'}), 404
    shown = {k: {'from': str(before.get(k)), 'to': str(v)} for k, v in changes.items()
             if k != 'updated_at' and before.get(k) != v}
    if shown:
        activity.log_activity(db, before['decision_id'], activity.ASSUMPTION_UPDATED,
                              f"Assumption updated: {changes.get('title') or before.get('title')} ({', '.join(shown)})",
                              {'ref_id': assumption_id, 'changes': shown})
    return jsonify(serialize_doc(db.assumptions.find_one({'_id': oid}))), 200


@assumption_bp.route('/assumptions/<assumption_id>', methods=['DELETE'])
def delete_assumption(assumption_id):
    oid, error = parse_object_id(assumption_id)
    if error:
        return error
    db = get_db()
    before = db.assumptions.find_one({'_id': oid})
    result = db.assumptions.delete_one({'_id': oid})
    if result.deleted_count == 0:
        return jsonify({'error': 'Assumption not found'}), 404
    if before and before.get('decision_id'):
        activity.log_activity(db, before['decision_id'], activity.ASSUMPTION_DELETED,
                              f"Assumption deleted: {before.get('title', '')}", {'ref_id': assumption_id})
    return jsonify({'message': 'Assumption deleted', '_id': assumption_id}), 200
