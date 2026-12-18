import re
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify, request

from ..auth import roles_required
from ..db import get_db
from ..risk_ai import SEVERITIES, RiskSuggestionError, suggest_risks
from .graph_routes import parse_object_id

risk_notes_bp = Blueprint('risk_notes', __name__, url_prefix='/api')

SOURCES = ('ai', 'ai_edited', 'manual', 'ai_reviewed', 'premortem')  # last two: accepted evidence-grounded suggestions
SUGGESTION_ID = re.compile(r'^[0-9a-f]{24}$')  # links a note back to its AI suggestion and sources
MAX_NOTES = 20


@risk_notes_bp.route('/decisions/<decision_id>/risk-notes/suggest', methods=['POST'])
def suggest_risk_notes(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err

    decision = get_db().decisions.find_one(
        {'_id': oid},
        {'title': 1, 'description': 1, 'purpose': 1, 'importance': 1},
    )
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404

    try:
        suggestions = suggest_risks(decision)
    except RiskSuggestionError as exc:
        current_app.logger.warning('Risk suggestion failed: %s', exc)
        return jsonify({'error': 'AI suggestions are unavailable right now. You can add risks yourself.'}), 502

    return jsonify({'decision_id': decision_id, 'suggestions': suggestions}), 200


@risk_notes_bp.route('/decisions/<decision_id>/risk-notes', methods=['GET'])
def get_risk_notes(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err

    decision = get_db().decisions.find_one({'_id': oid}, {'risk_notes': 1, 'risk_notes_updated_at': 1})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404

    updated_at = decision.get('risk_notes_updated_at')
    return jsonify({
        'decision_id': decision_id,
        'risk_notes': decision.get('risk_notes', []),
        'updated_at': updated_at.isoformat() if updated_at else None,
    }), 200


@risk_notes_bp.route('/decisions/<decision_id>/risk-notes', methods=['PUT'])
@roles_required('proposer', 'admin')  # Eshika: backend permission check
def save_risk_notes(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err
    decision = get_db().decisions.find_one({'_id': oid}, {'created_by': 1, 'status': 1})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404
    if g.user['role'] != 'admin' and decision.get('created_by') != g.user['_id']:
        return jsonify({'error': 'Only the proposer who created this decision can change its risk notes'}), 403
    # Approvers sign off on these notes, so they are locked while under review or after the final decision.
    if decision.get('status', 'draft') not in ('draft', 'changes_requested'):
        return jsonify({'error': f"Risk notes cannot change while the decision is {decision.get('status')}"}), 409

    data = request.get_json(silent=True)
    notes = data.get('risk_notes') if isinstance(data, dict) else None
    if not isinstance(notes, list) or len(notes) > MAX_NOTES:
        return jsonify({'error': f'Send {{"risk_notes": [...]}} with at most {MAX_NOTES} notes'}), 400

    cleaned, errors = [], {}
    for index, note in enumerate(notes):
        if not isinstance(note, dict):
            errors[str(index)] = 'Each note must be an object'
            continue
        text = str(note.get('text', '')).strip()
        severity = str(note.get('severity', '')).lower()
        source = str(note.get('source', 'manual'))
        if not 5 <= len(text) <= 300:
            errors[str(index)] = 'Text must be 5 to 300 characters'
        elif severity not in SEVERITIES:
            errors[str(index)] = f'Severity must be one of: {", ".join(SEVERITIES)}'
        elif source not in SOURCES:
            errors[str(index)] = f'Source must be one of: {", ".join(SOURCES)}'
        else:
            note_out = {'text': text, 'severity': severity, 'source': source}
            if SUGGESTION_ID.match(str(note.get('suggestion_id', ''))):
                note_out['suggestion_id'] = note['suggestion_id']
            cleaned.append(note_out)
    if errors:
        return jsonify({'errors': errors}), 400

    now = datetime.now(timezone.utc)
    result = get_db().decisions.update_one(
        {'_id': oid},
        {'$set': {'risk_notes': cleaned, 'risk_notes_updated_at': now, 'updated_at': now}},
    )
    if result.matched_count == 0:
        return jsonify({'error': 'Decision not found'}), 404

    return jsonify({'decision_id': decision_id, 'risk_notes': cleaned, 'updated_at': now.isoformat()}), 200