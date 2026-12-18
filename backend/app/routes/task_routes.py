"""
Sifat — Module 1, Feature 4: Task Management.
Create tasks for a decision (details, assigned person, deadline) and move them
through Pending -> In Progress -> Completed. Every status change is kept in
the task's status_history, so we always know who changed what and when.
"""
from datetime import date, datetime, timezone

from flask import Blueprint, jsonify, request

from .. import activity
from ..db import get_db
from .graph_routes import parse_object_id, serialize_doc

task_bp = Blueprint('tasks', __name__, url_prefix='/api')

STATUSES = ('pending', 'in_progress', 'completed')


def clean(data, field):
    """Return the field as trimmed text ('' if missing or not text)."""
    value = data.get(field)
    return value.strip() if isinstance(value, str) else ''


def parse_deadline(text):
    """'YYYY-MM-DD' -> UTC datetime, or None if the format is wrong."""
    try:
        return datetime.strptime(text, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def task_to_json(task):
    """Convert a task for the browser and add an 'overdue' flag."""
    item = serialize_doc(task)
    item['status_history'] = [serialize_doc(h) for h in task.get('status_history', [])]
    item['overdue'] = task['status'] != 'completed' and task['deadline'].date() < date.today()
    return item


@task_bp.route('/tasks', methods=['POST'])
def create_task():
    data = request.get_json(silent=True) or {}
    decision_id, error = parse_object_id(data.get('decision_id'))
    if error:
        return error

    title = clean(data, 'title')
    assigned_to = clean(data, 'assigned_to')
    if not title:
        return jsonify({'error': 'title is required'}), 400
    if not assigned_to:
        return jsonify({'error': 'assigned_to is required'}), 400

    deadline = parse_deadline(data.get('deadline'))
    if deadline is None:
        return jsonify({'error': 'deadline must be in YYYY-MM-DD format'}), 400
    if deadline.date() < date.today():
        return jsonify({'error': 'deadline cannot be in the past'}), 400

    db = get_db()
    decision = db.decisions.find_one({'_id': decision_id})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404

    now = datetime.now(timezone.utc)
    task = {
        'decision_id': decision_id,
        'decision_title': decision.get('title', ''),  # copy kept for reports and alerts
        'title': title,
        'details': clean(data, 'details'),
        'assigned_to': assigned_to,
        'deadline': deadline,
        'status': 'pending',
        'status_history': [{'from': None, 'to': 'pending', 'changed_at': now}],
        'created_at': now,
        'updated_at': now,
    }
    db.tasks.insert_one(task)
    activity.log_activity(db, decision_id, activity.TASK_CREATED,
                          f"Task created: {title} (assigned to {assigned_to}, due {deadline.date().isoformat()})",
                          {'ref_id': str(task['_id']), 'title': title, 'assigned_to': assigned_to})
    return jsonify(task_to_json(task)), 201


@task_bp.route('/decisions/<decision_id>/tasks', methods=['GET'])
def list_tasks(decision_id):
    oid, error = parse_object_id(decision_id)
    if error:
        return error
    db = get_db()
    decision = db.decisions.find_one({'_id': oid})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404

    query = {'decision_id': oid}
    status = request.args.get('status')  # optional filter: ?status=pending
    if status:
        if status not in STATUSES:
            return jsonify({'error': f'status must be one of: {", ".join(STATUSES)}'}), 400
        query['status'] = status

    tasks = [task_to_json(t) for t in db.tasks.find(query).sort('deadline', 1)]
    summary = {s: db.tasks.count_documents({'decision_id': oid, 'status': s}) for s in STATUSES}
    return jsonify({'decision': decision['title'], 'count': len(tasks),
                    'summary': summary, 'tasks': tasks}), 200


@task_bp.route('/tasks/<task_id>/status', methods=['PATCH'])
def update_status(task_id):
    oid, error = parse_object_id(task_id)
    if error:
        return error
    new_status = (request.get_json(silent=True) or {}).get('status')
    if new_status not in STATUSES:
        return jsonify({'error': f'status must be one of: {", ".join(STATUSES)}'}), 400

    db = get_db()
    task = db.tasks.find_one({'_id': oid})
    if task is None:
        return jsonify({'error': 'Task not found'}), 404
    if task['status'] == new_status:
        return jsonify({'error': f'Task is already {new_status}'}), 409

    now = datetime.now(timezone.utc)
    db.tasks.update_one({'_id': oid}, {
        '$set': {'status': new_status, 'updated_at': now},
        '$push': {'status_history': {'from': task['status'], 'to': new_status, 'changed_at': now}},
    })
    if task.get('decision_id'):
        activity.log_activity(db, task['decision_id'], activity.TASK_STATUS_CHANGED,
                              f"Task \"{task.get('title', '')}\" moved from {task['status']} to {new_status}",
                              {'ref_id': task_id, 'title': task.get('title'), 'from': task['status'], 'to': new_status})
    return jsonify(task_to_json(db.tasks.find_one({'_id': oid}))), 200


@task_bp.route('/tasks/<task_id>', methods=['PUT'])
def update_task(task_id):
    oid, error = parse_object_id(task_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    changes = {}

    for field in ('title', 'assigned_to'):
        if field in data:
            changes[field] = clean(data, field)
            if not changes[field]:
                return jsonify({'error': f'{field} cannot be empty'}), 400
    if 'details' in data:
        changes['details'] = clean(data, 'details')
    if 'deadline' in data:
        changes['deadline'] = parse_deadline(data['deadline'])
        if changes['deadline'] is None:
            return jsonify({'error': 'deadline must be in YYYY-MM-DD format'}), 400

    if not changes:
        return jsonify({'error': 'Send at least one of: title, details, assigned_to, deadline'}), 400

    changes['updated_at'] = datetime.now(timezone.utc)
    db = get_db()
    before = db.tasks.find_one({'_id': oid})
    result = db.tasks.update_one({'_id': oid}, {'$set': changes})
    if result.matched_count == 0:
        return jsonify({'error': 'Task not found'}), 404

    shown = {}
    for field, value in changes.items():
        old = before.get(field)
        if field == 'deadline':
            old = old.date().isoformat() if old else None
            value = value.date().isoformat()
        if field != 'updated_at' and old != value:
            shown[field] = {'from': str(old or ''), 'to': str(value)}
    if shown and before.get('decision_id'):
        activity.log_activity(db, before['decision_id'], activity.TASK_UPDATED,
                              f"Task updated: {changes.get('title') or before.get('title', '')} ({', '.join(shown)})",
                              {'ref_id': task_id, 'title': changes.get('title') or before.get('title'),
                               'changes': shown})
    return jsonify(task_to_json(db.tasks.find_one({'_id': oid}))), 200


@task_bp.route('/tasks/<task_id>', methods=['DELETE'])
def delete_task(task_id):
    oid, error = parse_object_id(task_id)
    if error:
        return error
    db = get_db()
    before = db.tasks.find_one({'_id': oid})
    result = db.tasks.delete_one({'_id': oid})
    if result.deleted_count == 0:
        return jsonify({'error': 'Task not found'}), 404
    if before.get('decision_id'):
        activity.log_activity(db, before['decision_id'], activity.TASK_DELETED,
                              f"Task deleted: {before.get('title', '')}",
                              {'ref_id': task_id, 'title': before.get('title'), 'status': before.get('status')})
    return jsonify({'message': 'Task deleted', '_id': task_id}), 200
