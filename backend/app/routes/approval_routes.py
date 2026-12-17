"""
Eshika — Module 2: Approval Chain.
A proposer picks approvers (in order) and submits a decision. Each approver,
in turn, approves, rejects, or requests changes. The decision is approved
only after every approver has approved.

Status flow:
    draft -> pending -> approved            (every step approved)
                     -> rejected            (final)
                     -> changes_requested -> (owner edits) -> pending again
"""
from datetime import datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, g, jsonify, request

from .. import activity
from ..auth import login_required, roles_required
from ..db import get_db
from .decision_routes import TEXT_FIELDS, clean_text
from .graph_routes import parse_object_id, serialize_doc

approval_bp = Blueprint('approvals', __name__, url_prefix='/api')

EDITABLE = ('draft', 'changes_requested')       # owner may edit, set approvers, submit
ACTIONS = {'approve': 'approved', 'reject': 'rejected', 'request_changes': 'changes_requested'}


def find_decision(decision_id):
    """Returns (decision, error_response): one of them is None."""
    oid, error = parse_object_id(decision_id)
    if error:
        return None, error
    decision = get_db().decisions.find_one({'_id': oid})
    if decision is None:
        return None, (jsonify({'error': 'Decision not found'}), 404)
    return decision, None


def owner_check(decision):
    """Error response unless the logged-in user owns this decision and it is editable."""
    if decision.get('created_by') != g.user['_id']:
        return jsonify({'error': 'Only the proposer who created this decision can do this'}), 403
    if decision.get('status') not in EDITABLE:
        return jsonify({'error': f"Not allowed while the decision is {decision.get('status')}"}), 409
    return None


def current_step(decision):
    """The first approver who has not acted yet, or None."""
    return next((s for s in decision.get('approval_steps', []) if s['status'] == 'pending'), None)


def chain_json(decision):
    step = current_step(decision) if decision.get('status') == 'pending' else None
    return {
        '_id': str(decision['_id']),
        'title': decision.get('title', ''),
        'description': decision.get('description', ''),
        'purpose': decision.get('purpose', ''),
        'status': decision.get('status', 'draft'),
        'created_by': str(decision['created_by']) if decision.get('created_by') else None,
        'approval_steps': [serialize_doc(s) for s in decision.get('approval_steps', [])],
        'waiting_for': step['approver_name'] if step else None,
        'waiting_for_id': str(step['approver_id']) if step else None,
    }


# ---------- Lists for the approvals page (one per role) ----------

@approval_bp.route('/approvals/mine', methods=['GET'])
@roles_required('proposer', 'admin')
def my_decisions():
    docs = get_db().decisions.find({'created_by': g.user['_id']}).sort('created_at', -1)
    return jsonify({'decisions': [chain_json(d) for d in docs]}), 200


@approval_bp.route('/approvals/inbox', methods=['GET'])
@roles_required('approver')
def my_inbox():
    me = g.user['_id']
    docs = get_db().decisions.find({'status': 'pending', 'approval_steps.approver_id': me})
    waiting = [chain_json(d) for d in docs if current_step(d) and current_step(d)['approver_id'] == me]
    return jsonify({'decisions': waiting}), 200


@approval_bp.route('/approvals/all', methods=['GET'])
@roles_required('auditor', 'admin')
def all_decisions():
    docs = get_db().decisions.find({'title': {'$exists': True, '$ne': ''}}).sort('created_at', -1)
    return jsonify({'decisions': [chain_json(d) for d in docs]}), 200


@approval_bp.route('/decisions/<decision_id>/approval-chain', methods=['GET'])
@login_required
def approval_chain(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error
    return jsonify(chain_json(decision)), 200


# ---------- Proposer actions ----------

@approval_bp.route('/decisions/<decision_id>', methods=['PUT'])
@roles_required('proposer', 'admin')
def edit_decision(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error
    error = owner_check(decision)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    changes = {}
    for field in ('title', 'description', 'purpose'):
        if field in data:
            value = clean_text(data, field)
            min_len, max_len = TEXT_FIELDS[field]
            if not min_len <= len(value) <= max_len:
                return jsonify({'error': f'{field} must be {min_len} to {max_len} characters'}), 400
            changes[field] = value
    if not changes:
        return jsonify({'error': 'Send at least one of: title, description, purpose'}), 400

    changes['updated_at'] = datetime.now(timezone.utc)
    db = get_db()
    db.decisions.update_one({'_id': decision['_id']}, {'$set': changes})
    # Pritam (Module 3): record what changed (old and new value) so the earlier text is not lost.
    changed = {f: {'from': decision.get(f, ''), 'to': v} for f, v in changes.items()
               if f != 'updated_at' and decision.get(f) != v}
    if changed:
        activity.log_activity(db, decision['_id'], activity.DECISION_UPDATED,
                              'Decision edited: ' + ', '.join(changed), {'changes': changed})
    return jsonify(chain_json(db.decisions.find_one({'_id': decision['_id']}))), 200


@approval_bp.route('/decisions/<decision_id>/approvers', methods=['PUT'])
@roles_required('proposer', 'admin')
def assign_approvers(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error
    error = owner_check(decision)
    if error:
        return error

    ids = (request.get_json(silent=True) or {}).get('approver_ids')
    if not isinstance(ids, list) or not ids:
        return jsonify({'error': 'approver_ids must be a non-empty list'}), 400
    if len(set(ids)) != len(ids):
        return jsonify({'error': 'The same approver is listed twice'}), 400

    db = get_db()
    steps = []
    for order, raw_id in enumerate(ids, start=1):
        try:
            user = db.users.find_one({'_id': ObjectId(raw_id), 'role': 'approver'})
        except (InvalidId, TypeError):
            user = None
        if user is None:
            return jsonify({'error': f'{raw_id} is not an approver'}), 400
        if user['_id'] == g.user['_id']:
            return jsonify({'error': 'You cannot approve your own decision'}), 400
        steps.append({'order': order, 'approver_id': user['_id'], 'approver_name': user['name'],
                      'status': 'pending', 'comment': None, 'acted_at': None})

    db.decisions.update_one({'_id': decision['_id']},
                            {'$set': {'approval_steps': steps, 'updated_at': datetime.now(timezone.utc)}})
    activity.log_activity(db, decision['_id'], activity.APPROVERS_ASSIGNED,
                          'Approvers assigned: ' + ', '.join(s['approver_name'] for s in steps),
                          {'approvers': [s['approver_name'] for s in steps]})
    return jsonify(chain_json(db.decisions.find_one({'_id': decision['_id']}))), 200


@approval_bp.route('/decisions/<decision_id>/submit', methods=['POST'])
@roles_required('proposer', 'admin')
def submit_decision(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error
    error = owner_check(decision)
    if error:
        return error
    steps = decision.get('approval_steps', [])
    if not steps:
        return jsonify({'error': 'Assign at least one approver before submitting'}), 400

    for step in steps:  # a resubmitted decision goes through the whole chain again
        step.update({'status': 'pending', 'comment': None, 'acted_at': None})
    db = get_db()
    previous_status = decision.get('status')
    db.decisions.update_one({'_id': decision['_id']}, {'$set': {
        'status': 'pending', 'approval_steps': steps, 'updated_at': datetime.now(timezone.utc)}})
    # Pritam (Module 3): the line above wipes the old comments, so each round is kept in the activity log.
    round_no = activity.approval_round(db, decision['_id']) + 1
    resubmitted = previous_status == 'changes_requested' or round_no > 1
    activity.log_activity(
        db, decision['_id'], activity.RESUBMITTED if resubmitted else activity.SUBMITTED,
        f"Decision {'resubmitted' if resubmitted else 'submitted'} for approval (round {round_no})",
        {'round': round_no, 'approvers': [s['approver_name'] for s in steps]})
    return jsonify(chain_json(db.decisions.find_one({'_id': decision['_id']}))), 200


# ---------- Approver action ----------

@approval_bp.route('/decisions/<decision_id>/review', methods=['POST'])
@roles_required('approver')
def review_decision(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    action = data.get('action')
    comment = (data.get('comment') or '').strip()
    if action not in ACTIONS:
        return jsonify({'error': f'action must be one of: {", ".join(ACTIONS)}'}), 400
    if action != 'approve' and not comment:
        return jsonify({'error': 'A comment is required to reject or request changes'}), 400
    if decision.get('status') != 'pending':
        return jsonify({'error': f"Decision is {decision.get('status')}, not waiting for approval"}), 409
    if decision.get('created_by') == g.user['_id']:
        return jsonify({'error': 'You cannot approve your own decision'}), 403

    step = current_step(decision)
    if step is None or step['approver_id'] != g.user['_id']:
        return jsonify({'error': 'This decision is not waiting for your approval'}), 403

    now = datetime.now(timezone.utc)
    step.update({'status': ACTIONS[action], 'comment': comment or None, 'acted_at': now})
    if action == 'approve':
        new_status = 'pending' if current_step(decision) else 'approved'  # more approvers left?
    else:
        new_status = ACTIONS[action]

    index = step['order'] - 1
    # The filter only matches if this step is still pending, so two clicks can't both count.
    result = get_db().decisions.update_one(
        {'_id': decision['_id'], 'status': 'pending', f'approval_steps.{index}.status': 'pending'},
        {'$set': {'status': new_status, f'approval_steps.{index}': step, 'updated_at': now}})
    if result.matched_count == 0:
        return jsonify({'error': 'Someone already acted on this step. Reload and try again.'}), 409
    # Pritam (Module 3): permanent copy of this review (the step above is reset on resubmission).
    db = get_db()
    log_type = {'approve': activity.APPROVED, 'reject': activity.REJECTED,
                'request_changes': activity.CHANGES_REQUESTED}[action]
    verb = {'approve': 'approved', 'reject': 'rejected', 'request_changes': 'requested changes to'}[action]
    activity.log_activity(
        db, decision['_id'], log_type, f"{g.user['name']} {verb} the decision",
        {'round': max(activity.approval_round(db, decision['_id']), 1), 'step': step['order'],
         'approver': g.user['name'], 'comment': comment or None, 'decision_status': new_status})
    return jsonify(chain_json(get_db().decisions.find_one({'_id': decision['_id']}))), 200


# ---------- Eshika Module 3: Approval Sign-off Log ----------
# The records are written by review_decision() above through Pritam's activity log
# (activity_logs collection, append-only). This route only reads them: there is
# deliberately no route to create, edit or delete a sign-off record.

@approval_bp.route('/decisions/<decision_id>/signoffs', methods=['GET'])
@login_required
def signoff_log(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error
    db = get_db()
    activity.ensure_indexes(db)
    logs = db.activity_logs.find({'decision_id': decision['_id'],
                                  'type': {'$in': list(activity.REVIEW_TYPES)}}).sort('created_at', 1)
    signoffs = [{
        '_id': str(log['_id']),
        'approver_id': str(log['actor_id']) if log.get('actor_id') else None,
        'approver_name': log.get('metadata', {}).get('approver') or log.get('actor_name'),
        'action': log['type'],
        'comment': log.get('metadata', {}).get('comment'),
        'signed_at': log['created_at'].replace(tzinfo=timezone.utc).isoformat(),  # MongoDB gives back UTC without a zone
        'round': log.get('metadata', {}).get('round'),
        'step': log.get('metadata', {}).get('step'),
    } for log in logs]
    return jsonify({'decision': chain_json(decision), 'count': len(signoffs), 'signoffs': signoffs}), 200