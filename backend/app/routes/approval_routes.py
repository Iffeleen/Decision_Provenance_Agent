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
import os
from datetime import datetime, timezone

from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, g, jsonify, request

from .. import activity
from ..auth import login_required, roles_required
from ..db import get_db
from .decision_routes import TEXT_FIELDS, clean_text
from .evidence_link_routes import backfill_legacy
from .evidence_routes import UPLOAD_FOLDER, file_sha256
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
        'importance': decision.get('importance'),
        'high_risks': high_risks(decision),  # Module 3 extra: approvers must tick each one before approving
    }


# ---------- Eshika Module 2 extra: risk-aware routing + readiness gate ----------

def high_risks(decision):
    """Text of every High-severity risk note (Ifreet's risk_notes field)."""
    return [n['text'] for n in decision.get('risk_notes') or [] if n.get('severity') == 'high']


def approvers_required(decision):
    """Critical decisions, or decisions with a High risk, need a second approver."""
    return 2 if decision.get('importance') == 'critical' or high_risks(decision) else 1


def linked_evidence(db, decision):
    """Evidence actively linked to this decision (Ifreet's evidence_links), oldest first."""
    backfill_legacy(db, list(db.evidence.find({'decision_id': decision['_id']}, {'decision_id': 1, 'created_at': 1})))
    ids = db.evidence_links.distinct('evidence_id', {'decision_id': decision['_id'], 'status': 'active'})
    return list(db.evidence.find({'_id': {'$in': ids}}).sort('created_at', 1))


def readiness(db, decision):
    """What is still missing before this decision may be submitted."""
    relevant = [e for e in linked_evidence(db, decision)
                if (e.get('relevance') or {}).get('status') != 'possibly_unrelated']
    need = approvers_required(decision)
    have = len(decision.get('approval_steps', []))
    missing = []
    if not relevant:
        missing.append('Attach at least one relevant evidence file')
    if not decision.get('risk_notes'):
        missing.append('Save at least one risk note')
    if have < need:
        why = 'it is critical' if decision.get('importance') == 'critical' else 'it has a High-severity risk'
        missing.append(f'Assign at least {need} approvers, because {why}')
    return {'ready': not missing, 'missing': missing, 'approvers_required': need, 'approvers_assigned': have,
            'relevant_evidence': len(relevant), 'risk_notes': len(decision.get('risk_notes') or []),
            'high_risks': high_risks(decision)}


@approval_bp.route('/decisions/<decision_id>/readiness', methods=['GET'])
@login_required
def decision_readiness(decision_id):
    decision, error = find_decision(decision_id)
    if error:
        return error
    return jsonify(readiness(get_db(), decision)), 200


# ---------- Eshika Module 3 extra: approval snapshot + change flag ----------

def fingerprint(evidence):
    """SHA-256 of the evidence file now (stored value if Ifreet saved one), or None if there is no file."""
    if evidence.get('sha256'):
        return evidence['sha256']
    path = os.path.join(UPLOAD_FOLDER, evidence.get('stored_filename') or '')
    return file_sha256(path) if evidence.get('stored_filename') and os.path.isfile(path) else None


def take_snapshot(db, decision):
    """What the approver could see at sign-off: evidence ids + fingerprints, and the risk notes."""
    return {
        'evidence': [{'evidence_id': str(e['_id']), 'title': e.get('title'), 'sha256': fingerprint(e)}
                     for e in linked_evidence(db, decision)],
        'risk_notes': [{'text': n.get('text'), 'severity': n.get('severity')} for n in decision.get('risk_notes') or []],
    }


def evidence_changes(snapshot, current):
    """Compare a sign-off snapshot with the evidence now. current = {evidence_id: (title, sha256)}."""
    then = {e['evidence_id']: e for e in snapshot['evidence']}
    changes = []
    for eid, e in then.items():
        if eid not in current:
            changes.append({'evidence_id': eid, 'title': e['title'], 'change': 'removed'})
        elif current[eid][1] != e['sha256']:
            changes.append({'evidence_id': eid, 'title': e['title'], 'change': 'file_changed'})
    changes += [{'evidence_id': eid, 'title': title, 'change': 'added'}
                for eid, (title, _) in current.items() if eid not in then]
    return changes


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
    db = get_db()
    gate = readiness(db, decision)  # Module 2 extra: readiness gate + risk-aware routing
    if not gate['ready']:
        return jsonify({'error': 'Not ready to submit: ' + '; '.join(gate['missing']), 'missing': gate['missing']}), 400

    for step in steps:  # a resubmitted decision goes through the whole chain again
        step.update({'status': 'pending', 'comment': None, 'acted_at': None, 'acknowledged_risks': []})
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

    # Module 3 extra: approve with eyes open. Every High risk must be ticked before approving.
    acknowledged = []
    if action == 'approve':
        ticked = data.get('acknowledged_risks') or []
        if not isinstance(ticked, list):
            return jsonify({'error': 'acknowledged_risks must be a list of risk texts'}), 400
        acknowledged = high_risks(decision)
        unticked = [r for r in acknowledged if r not in ticked]
        if unticked:
            return jsonify({'error': 'Acknowledge every High-severity risk before approving',
                            'unacknowledged': unticked}), 400

    now = datetime.now(timezone.utc)
    step.update({'status': ACTIONS[action], 'comment': comment or None, 'acted_at': now,
                 'acknowledged_risks': acknowledged})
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
         'approver': g.user['name'], 'comment': comment or None, 'decision_status': new_status,
         # Module 3 extra: kept in the append-only log, so a later sign-off never overwrites it
         'acknowledged_risks': acknowledged, 'snapshot': take_snapshot(db, decision)})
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
    current = {str(e['_id']): (e.get('title'), fingerprint(e)) for e in linked_evidence(db, decision)}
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
        'acknowledged_risks': log.get('metadata', {}).get('acknowledged_risks', []),
        'snapshot': log.get('metadata', {}).get('snapshot'),  # None for sign-offs made before this feature
        'evidence_changes': (evidence_changes(log['metadata']['snapshot'], current)
                             if log.get('metadata', {}).get('snapshot') else None),
    } for log in logs]
    changed = any(s['evidence_changes'] for s in signoffs if s['action'] == activity.APPROVED)
    return jsonify({'decision': chain_json(decision), 'count': len(signoffs), 'signoffs': signoffs,
                    'evidence_changed_after_approval': changed}), 200