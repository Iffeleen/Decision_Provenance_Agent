"""
Sifat — Module 3: Deadline and Stakeholder Alerts (API).

GET   /api/notifications               my alerts, newest first (?unread=1 for unread only)
PATCH /api/notifications/<id>/read     mark one as read
POST  /api/notifications/read-all      mark all of mine as read
POST  /api/alerts/run                  check deadlines and review dates now
GET   /api/alerts/status               last check, schedule and email settings
"""
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request

from .. import alerts
from ..auth import login_required
from ..db import get_db
from .graph_routes import parse_object_id
from .review_routes import to_json

alert_bp = Blueprint('alerts', __name__, url_prefix='/api')

MAX_LIST = 200


@alert_bp.route('/notifications', methods=['GET'])
@login_required
def my_notifications():
    db = get_db()
    alerts.scan_if_stale(db)
    query = {'user_id': g.user['_id']}
    if request.args.get('unread') in ('1', 'true'):
        query['read'] = False
    notes = db.notifications.find(query).sort([('read', 1), ('created_at', -1)]).limit(MAX_LIST)
    unread = db.notifications.count_documents({'user_id': g.user['_id'], 'read': False})
    return jsonify({'unread': unread, 'notifications': [to_json(n) for n in notes]}), 200


@alert_bp.route('/notifications/<note_id>/read', methods=['PATCH'])
@login_required
def mark_read(note_id):
    oid, error = parse_object_id(note_id)
    if error:
        return error
    result = get_db().notifications.update_one({'_id': oid, 'user_id': g.user['_id']},
                                               {'$set': {'read': True, 'read_at': datetime.now(timezone.utc)}})
    if result.matched_count == 0:
        return jsonify({'error': 'Notification not found'}), 404
    return jsonify({'message': 'Marked as read', '_id': note_id}), 200


@alert_bp.route('/notifications/read-all', methods=['POST'])
@login_required
def mark_all_read():
    result = get_db().notifications.update_many({'user_id': g.user['_id'], 'read': False},
                                                {'$set': {'read': True, 'read_at': datetime.now(timezone.utc)}})
    return jsonify({'message': 'All marked as read', 'updated': result.modified_count}), 200


@alert_bp.route('/alerts/run', methods=['POST'])
@login_required
def run_check():
    return jsonify(alerts.scan(get_db())), 200


@alert_bp.route('/alerts/status', methods=['GET'])
@login_required
def alert_status():
    db = get_db()
    last = db.alert_runs.find_one({'_id': 'last'}) or {}
    return jsonify({
        'last_check': to_json(last.get('at')),
        'last_created': last.get('created'),
        'days_ahead': alerts.days_ahead(),
        'emails_on': alerts.emails_on(),
        'scheduler_on': alerts.scheduler_running(),
        'recheck_minutes': alerts.RECHECK_MINUTES,
    }), 200
