"""
Eshika — Module 1: Assumption Capture.
Add and manage the assumptions behind a decision, with supporting info and review dates.
"""
from datetime import date, datetime, timezone

from flask import Blueprint, jsonify, request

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
