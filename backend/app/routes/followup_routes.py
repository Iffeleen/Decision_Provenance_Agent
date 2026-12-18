"""
Sifat — Module 4: Follow-Up Activity Log.

A record of every change made to tasks and review items (assumptions, risks
and their reviews) for a decision: what changed, from what to what, by whom
and when. It reads Pritam's shared `activity_logs` collection and adds task
status changes that happened before the activity log existed (from each task's
status_history). The same list can be downloaded as a PDF.

GET /api/decisions/<id>/followup-log?scope=all|tasks|reviews
GET /api/decisions/<id>/followup-log.pdf?scope=all|tasks|reviews
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, Response, jsonify, request

from .. import activity
from ..db import get_db
from ..pdf_reports import followup_pdf
from .review_routes import get_decision

followup_bp = Blueprint('followup', __name__, url_prefix='/api')

TASK_TYPES = {
    activity.TASK_CREATED: 'Task created',
    activity.TASK_STATUS_CHANGED: 'Status changed',
    activity.TASK_UPDATED: 'Task edited',
    activity.TASK_DELETED: 'Task deleted',
}
REVIEW_TYPES = {
    activity.ASSUMPTION_CREATED: 'Assumption added',
    activity.ASSUMPTION_UPDATED: 'Assumption edited',
    activity.ASSUMPTION_DELETED: 'Assumption removed',
    activity.RISK_CREATED: 'Risk added',
    activity.RISK_UPDATED: 'Risk edited',
    activity.RISK_DELETED: 'Risk removed',
    activity.REVIEW_RECORDED: 'Review recorded',
}
SCOPES = {'all': 'Tasks and review items', 'tasks': 'Tasks only', 'reviews': 'Review items only'}
SAME_EVENT = timedelta(seconds=5)


def as_utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def area_of(log):
    if log['type'] in TASK_TYPES:
        return 'Task'
    if log['type'] == activity.REVIEW_RECORDED:
        return (log.get('metadata', {}).get('item_type') or 'item').capitalize()
    return 'Assumption' if log['type'].startswith('assumption') else 'Risk'


def readable(value):
    """in_progress -> in progress, so the log reads like normal text."""
    return value.replace('_', ' ') if isinstance(value, str) else value


def changes_of(log):
    meta = log.get('metadata') or {}
    if meta.get('changes'):
        return [{'field': k.replace('_', ' '), 'from': readable(v.get('from')), 'to': readable(v.get('to'))}
                for k, v in meta['changes'].items()]
    if 'from' in meta or 'to' in meta:
        return [{'field': 'status', 'from': readable(meta.get('from')), 'to': readable(meta.get('to'))}]
    return []


def entry_from_log(log):
    meta = log.get('metadata') or {}
    action = {**TASK_TYPES, **REVIEW_TYPES}[log['type']]
    if log['type'] == activity.REVIEW_RECORDED and meta.get('verdict'):
        action += f" ({meta['verdict'].replace('_', ' ')})"
    return {'at': as_utc(log['created_at']).isoformat(), 'type': log['type'], 'area': area_of(log),
            'item': meta.get('title') or log.get('description', ''), 'action': action,
            'changes': changes_of(log), 'note': meta.get('note'), 'by': log.get('actor_name'),
            'description': log.get('description', ''), 'source': 'activity_log'}


def entries_for(db, oid, scope):
    types = {'all': {**TASK_TYPES, **REVIEW_TYPES}, 'tasks': TASK_TYPES, 'reviews': REVIEW_TYPES}[scope]
    logs = list(db.activity_logs.find({'decision_id': oid, 'type': {'$in': list(types)}}))
    entries = [entry_from_log(log) for log in logs]

    if scope in ('all', 'tasks'):
        logged = [(log.get('metadata', {}).get('ref_id'), log.get('metadata', {}).get('to'), as_utc(log['created_at']))
                  for log in logs if log['type'] in (activity.TASK_CREATED, activity.TASK_STATUS_CHANGED)]
        for task in db.tasks.find({'decision_id': oid}):
            tid = str(task['_id'])
            for h in task.get('status_history', []):
                at = as_utc(h['changed_at'])
                created = h.get('from') is None
                if any(ref == tid and (to == h['to'] or (created and to is None)) and abs(t - at) <= SAME_EVENT
                       for ref, to, t in logged):
                    continue
                entries.append({'at': at.isoformat(), 'type': 'task_created' if created else 'task_status_changed',
                                'area': 'Task', 'item': task.get('title', ''),
                                'action': 'Task created' if created else 'Status changed',
                                'changes': [] if created else [{'field': 'status', 'from': readable(h['from']),
                                                                      'to': readable(h['to'])}],
                                'note': None, 'by': None, 'description': '', 'source': 'task_record'})

    entries.sort(key=lambda e: e['at'], reverse=True)
    return entries


def read_scope():
    scope = request.args.get('scope', 'all')
    return scope if scope in SCOPES else None


@followup_bp.route('/decisions/<decision_id>/followup-log', methods=['GET'])
def followup_log(decision_id):
    scope = read_scope()
    if scope is None:
        return jsonify({'error': 'scope must be one of: all, tasks, reviews'}), 400
    db = get_db()
    oid, decision, error = get_decision(db, decision_id)
    if error:
        return error
    entries = entries_for(db, oid, scope)
    return jsonify({'decision': decision['title'], 'scope': scope, 'count': len(entries), 'entries': entries}), 200


@followup_bp.route('/decisions/<decision_id>/followup-log.pdf', methods=['GET'])
def followup_log_pdf(decision_id):
    scope = read_scope()
    if scope is None:
        return jsonify({'error': 'scope must be one of: all, tasks, reviews'}), 400
    db = get_db()
    oid, decision, error = get_decision(db, decision_id)
    if error:
        return error
    now = datetime.now(timezone.utc)
    pdf = followup_pdf(decision['title'], entries_for(db, oid, scope), now.strftime('%Y-%m-%d %H:%M UTC'), SCOPES[scope])
    filename = f"followup-log-{now.strftime('%Y%m%d')}.pdf"
    return Response(pdf, mimetype='application/pdf',
                    headers={'Content-Disposition': f'attachment; filename="{filename}"'})
