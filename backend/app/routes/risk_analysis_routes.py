"""
Ifreet — Auto Risk Notes: evidence-grounded suggestions and pre-mortem scenarios.

Collections (new, small):
  risk_analyses     one document per run: mode, the context fingerprint it was made from,
                    the model, the sources it was given (with file fingerprints), conflicts,
                    what was excluded and why, and counts of rejected answers
  risk_suggestions  one document per suggestion or scenario, with its checked sources;
                    `original` keeps the AI's version even after a person edits it

AI suggestions are never risk notes by themselves. Only Accept (or Convert, for a scenario)
adds a note to the decision's existing `risk_notes`, with source 'ai_reviewed' or 'premortem'
and the suggestion's id, under the same owner and lock rules as saving risk notes by hand.
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, g, jsonify, request
from pymongo.errors import DuplicateKeyError

from .. import activity, risk_grounding as rg
from ..auth import login_required, roles_required
from ..db import get_db
from .evidence_routes import can_manage
from .graph_routes import parse_object_id
from .provenance_routes import iso
from .risk_notes_routes import MAX_NOTES

risk_analysis_bp = Blueprint('risk_analysis', __name__, url_prefix='/api')

MODES = ('risks', 'premortem')
EDITABLE_DECISION = ('draft', 'changes_requested')  # same lock as saving risk notes
MAX_RUNS_PER_HOUR = 10
STALE_RUN = timedelta(minutes=5)
RISK_ANALYSIS_GENERATED = 'risk_analysis_generated'  # activity types (timeline default icon)
RISK_SUGGESTION_ACCEPTED = 'risk_suggestion_accepted'
RISK_SUGGESTION_REJECTED = 'risk_suggestion_rejected'
RISK_SUGGESTION_EDITED = 'risk_suggestion_edited'
ERRORS = {
    'not_configured': 'AI analysis is not set up on this server (GEMINI_API_KEY is missing).',
    'invalid_json': 'The AI gave an answer that could not be read. Try again.',
    'invalid_shape': 'The AI gave an answer in the wrong shape. Try again.',
}

_indexed_dbs = set()


def ensure_indexes(db):
    if id(db) in _indexed_dbs:
        return
    # one running analysis per decision and mode, so double clicks never pay twice
    db.risk_analyses.create_index([('decision_id', 1), ('mode', 1)], unique=True,
                                  partialFilterExpression={'status': 'running'}, name='one_running_analysis')
    db.risk_analyses.create_index([('decision_id', 1), ('mode', 1), ('created_at', -1)])
    db.risk_suggestions.create_index([('analysis_id', 1)])
    _indexed_dbs.add(id(db))


def now():
    return datetime.now(timezone.utc)


def error(message, status):
    return jsonify({'error': message}), status


def load_decision(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return None, err
    decision = get_db().decisions.find_one({'_id': oid})
    return (decision, None) if decision else (None, error('Decision not found', 404))


def source_link(decision_id, s):
    """Where 'View source' goes. Every target is behind the normal login."""
    if s.get('meeting_id'):
        t = f"&t={s['timestamp']}" if s.get('timestamp') is not None else ''
        return f"/meetings?decision={decision_id}&meeting={s['meeting_id']}{t}"
    if s.get('evidence_id'):
        page = f"#page={s['page_number']}" if s.get('page_number') else ''
        return f"/api/evidence/{s['evidence_id']}/file{page}"
    if s.get('source_type') == 'assumption':
        return f'/assumptions?decision={decision_id}'
    return f'/intake?decision={decision_id}'


def suggestion_json(s):
    content = {k: s.get(k) for k in s.get('fields', [])}
    return {'_id': str(s['_id']), 'analysis_id': str(s['analysis_id']), 'generation_type': s['generation_type'],
            **content, 'sources': s.get('sources', []), 'review_status': s['review_status'],
            'edited': s.get('edited', False), 'original': s.get('original'), 'saved_note_text': s.get('saved_note_text'),
            'generated_at': iso(s.get('generated_at')), 'reviewed_by_name': s.get('reviewed_by_name'),
            'reviewed_at': iso(s.get('reviewed_at')), 'model': s.get('model')}


def analysis_json(db, decision, analysis):
    if analysis is None:
        return {'analysis': None, 'suggestions': []}
    suggestions = db.risk_suggestions.find({'analysis_id': analysis['_id']}).sort('order', 1)
    current = rg.context_hash(db, decision, analysis['mode'], analysis.get('model'))
    return {
        'analysis': {
            '_id': str(analysis['_id']), 'mode': analysis['mode'], 'status': analysis['status'],
            'created_at': iso(analysis.get('created_at')), 'created_by_name': analysis.get('created_by_name'),
            'model': analysis.get('model'), 'outdated': current != analysis.get('context_hash'),
            'conflicts': analysis.get('conflicts', []), 'excluded': analysis.get('excluded', []),
            'stats': analysis.get('stats', {}), 'source_count': len(analysis.get('sources', [])),
            'error': analysis.get('error'),
        },
        'suggestions': [suggestion_json(s) for s in suggestions],
    }


def note_text(s):
    """Text for the saved risk note (the existing notes allow 300 characters)."""
    if s['generation_type'] == 'premortem':
        text = f"Pre-mortem: {s['title']}. {s.get('root_cause', '')}"
    else:
        text = f"{s['title']}: {s.get('description', '')}"
    return text if len(text) <= 300 else text[:299] + '…'


# ---------- generating ----------

@risk_analysis_bp.route('/decisions/<decision_id>/risk-analysis', methods=['POST'])
@roles_required('proposer', 'admin')
def generate(decision_id):
    """Body: {"mode": "risks" | "premortem", "regenerate": false}. A saved result for the same
    decision content, evidence versions and model is returned without calling the AI again."""
    decision, err = load_decision(decision_id)
    if err:
        return err
    if not can_manage(decision, g.user):
        return error('Only the proposer who created this decision, or an admin, can run AI risk analysis', 403)
    data = request.get_json(silent=True) or {}
    mode = data.get('mode')
    if mode not in MODES:
        return error('mode must be "risks" or "premortem"', 400)
    db = get_db()
    ensure_indexes(db)
    model = rg.model_name()
    fingerprint = rg.context_hash(db, decision, mode, model)
    latest = db.risk_analyses.find_one({'decision_id': decision['_id'], 'mode': mode, 'status': {'$ne': 'running'}},
                                       sort=[('created_at', -1)])
    if latest and latest.get('context_hash') == fingerprint and latest['status'] in ('done', 'insufficient') \
            and not data.get('regenerate'):
        return jsonify(dict(analysis_json(db, decision, latest), cached=True)), 200
    if db.risk_analyses.count_documents({'created_by': g.user['_id'], 'status': {'$ne': 'running'},
                                         'ai_called': True, 'created_at': {'$gte': now() - timedelta(hours=1)}}) \
            >= MAX_RUNS_PER_HOUR:
        return error(f'You can run up to {MAX_RUNS_PER_HOUR} AI analyses an hour. Try again later.', 429)

    run = {'decision_id': decision['_id'], 'mode': mode, 'status': 'running', 'context_hash': fingerprint,
           'model': model, 'prompt_version': rg.PROMPT_VERSION, 'created_at': now(),
           'created_by': g.user['_id'], 'created_by_name': g.user.get('name')}
    try:
        db.risk_analyses.insert_one(run)
    except DuplicateKeyError:
        running = db.risk_analyses.find_one({'decision_id': decision['_id'], 'mode': mode, 'status': 'running'})
        if running and rg_aware(running['created_at']) > now() - STALE_RUN:
            return error('An analysis is already running for this decision. Wait for it to finish.', 409)
        db.risk_analyses.update_one({'_id': running['_id']}, {'$set': {'status': 'failed', 'error': 'Timed out'}})
        db.risk_analyses.insert_one(run)

    sources, excluded, conflicts = rg.build_sources(db, decision)
    changes = {'sources': sources, 'excluded': excluded, 'conflicts': conflicts, 'finished_at': None}
    if rg.context_chars(sources) < rg.MIN_CONTEXT_CHARS:
        changes.update(status='insufficient', stats={}, ai_called=False)
        items = []
    else:
        try:
            raw = rg.analyse(mode, decision, sources, conflicts)
            items, stats = rg.clean_items(raw, mode, sources, decision.get('risk_notes') or [])
            changes.update(status='done', stats=stats, ai_called=True)
        except rg.AnalysisError as exc:
            code = str(exc)
            current_app.logger.warning('Risk analysis failed for decision %s: %s', decision['_id'], code)
            changes.update(status='failed', ai_called=code != 'not_configured',
                           error=ERRORS.get(code, 'AI analysis is unavailable right now. Try again later.'))
            items = []
    changes['finished_at'] = now()
    db.risk_analyses.update_one({'_id': run['_id']}, {'$set': changes})
    run.update(changes)

    if items:
        # Pending suggestions from older runs of this mode are replaced; reviewed ones stay as history.
        db.risk_suggestions.update_many({'decision_id': decision['_id'], 'generation_type': gen_type(mode),
                                         'review_status': 'pending'}, {'$set': {'review_status': 'superseded'}})
        fields = list(rg.TEXT_FIELDS[mode]) + ['likelihood', 'severity'] + \
            (['category', 'confidence'] if mode == 'risks' else ['early_warning_signs'])
        for order, item in enumerate(items):
            for s in item['sources']:
                s['link'] = source_link(str(decision['_id']), s)
            content = {k: item.get(k) for k in fields}
            db.risk_suggestions.insert_one({
                'decision_id': decision['_id'], 'analysis_id': run['_id'], 'generation_type': gen_type(mode),
                'order': order, 'fields': fields, **content, 'original': dict(content), 'sources': item['sources'],
                'review_status': 'pending', 'edited': False, 'generated_at': now(), 'model': model})
    if run['status'] == 'done':
        activity.log_activity(db, decision['_id'], RISK_ANALYSIS_GENERATED,
                              f"AI {'pre-mortem' if mode == 'premortem' else 'risk analysis'}: {len(items)} suggestion(s)",
                              {'ref_id': str(run['_id']), 'mode': mode, **run.get('stats', {})})
    status = 502 if run['status'] == 'failed' else 200
    return jsonify(dict(analysis_json(db, decision, run), cached=False)), status


def rg_aware(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def gen_type(mode):
    return 'premortem' if mode == 'premortem' else 'evidence_grounded'


@risk_analysis_bp.route('/decisions/<decision_id>/risk-analysis', methods=['GET'])
@login_required
def latest_analysis(decision_id):
    """?mode=risks|premortem. The latest run, its suggestions, and whether it is out of date."""
    decision, err = load_decision(decision_id)
    if err:
        return err
    mode = request.args.get('mode', 'risks')
    if mode not in MODES:
        return error('mode must be "risks" or "premortem"', 400)
    db = get_db()
    latest = db.risk_analyses.find_one({'decision_id': decision['_id'], 'mode': mode, 'status': {'$ne': 'running'}},
                                       sort=[('created_at', -1)])
    body = analysis_json(db, decision, latest)
    body['can_review'] = can_manage(decision, g.user)
    body['can_save'] = body['can_review'] and decision.get('status', 'draft') in EDITABLE_DECISION
    return jsonify(body), 200


# ---------- reviewing ----------

def load_suggestion(suggestion_id):
    """Returns (suggestion, decision, None) or (None, None, error) after the ownership check."""
    oid, err = parse_object_id(suggestion_id)
    if err:
        return None, None, err
    db = get_db()
    suggestion = db.risk_suggestions.find_one({'_id': oid})
    if suggestion is None:
        return None, None, error('Suggestion not found', 404)
    decision = db.decisions.find_one({'_id': suggestion['decision_id']}) or {}
    if not decision or not can_manage(decision, g.user):
        return None, None, error('Only the proposer who created this decision, or an admin, can review its suggestions', 403)
    return suggestion, decision, None


def validated_edits(suggestion, data):
    """Changed fields from the request, checked like the AI's answer. Returns (changes, error)."""
    mode = 'premortem' if suggestion['generation_type'] == 'premortem' else 'risks'
    changes = {}
    for key, limit in rg.TEXT_FIELDS[mode].items():
        if key in data:
            value = rg.clean(data[key], limit)
            if key in ('title',) and len(value) < 3:
                return None, 'Title must be at least 3 characters'
            changes[key] = value
    for key in ('likelihood', 'severity'):
        if key in data:
            if data[key] not in rg.LEVELS:
                return None, f'{key} must be low, medium or high'
            changes[key] = data[key]
    if mode == 'risks' and 'category' in data:
        if data['category'] not in rg.CATEGORIES:
            return None, 'Unknown category'
        changes['category'] = data['category']
    if mode == 'premortem' and 'early_warning_signs' in data:
        signs = data['early_warning_signs']
        if not isinstance(signs, list):
            return None, 'early_warning_signs must be a list'
        changes['early_warning_signs'] = [s for s in (rg.clean(x, 200) for x in signs[:6]) if s]
    return changes, None


@risk_analysis_bp.route('/risk-suggestions/<suggestion_id>', methods=['PUT'])
@roles_required('proposer', 'admin')
def edit_suggestion(suggestion_id):
    """Edit a pending suggestion before accepting it. The AI's original stays in `original`."""
    suggestion, decision, err = load_suggestion(suggestion_id)
    if err:
        return err
    if suggestion['review_status'] != 'pending':
        return error(f"This suggestion is already {suggestion['review_status']}", 409)
    changes, problem = validated_edits(suggestion, request.get_json(silent=True) or {})
    if problem:
        return error(problem, 400)
    if not changes:
        return error('No changes to save', 400)
    db = get_db()
    changes.update(edited=True, edited_at=now(), edited_by_name=g.user.get('name'))
    db.risk_suggestions.update_one({'_id': suggestion['_id'], 'review_status': 'pending'}, {'$set': changes})
    activity.log_activity(db, decision['_id'], RISK_SUGGESTION_EDITED, f"AI suggestion edited: {suggestion['title']}",
                          {'ref_id': str(suggestion['_id'])})
    return jsonify(suggestion_json(db.risk_suggestions.find_one({'_id': suggestion['_id']}))), 200


@risk_analysis_bp.route('/risk-suggestions/<suggestion_id>/accept', methods=['POST'])
@roles_required('proposer', 'admin')
def accept_suggestion(suggestion_id):
    """Save a reviewed suggestion (or a pre-mortem scenario) as a risk note. Safe to repeat."""
    suggestion, decision, err = load_suggestion(suggestion_id)
    if err:
        return err
    db = get_db()
    sid = str(suggestion['_id'])
    if suggestion['review_status'] == 'accepted':
        return jsonify(suggestion_json(suggestion)), 200
    if suggestion['review_status'] != 'pending':
        return error(f"This suggestion is already {suggestion['review_status']}", 409)
    if decision.get('status', 'draft') not in EDITABLE_DECISION:
        return error(f"Risk notes cannot change while the decision is {decision.get('status')}", 409)
    note = {'text': note_text(suggestion), 'severity': suggestion['severity'],
            'source': 'premortem' if suggestion['generation_type'] == 'premortem' else 'ai_reviewed',
            'suggestion_id': sid}
    when = now()
    result = db.decisions.update_one(
        {'_id': decision['_id'], 'status': {'$in': list(EDITABLE_DECISION) + [None]},
         'risk_notes.suggestion_id': {'$ne': sid}, f'risk_notes.{MAX_NOTES - 1}': {'$exists': False}},
        {'$push': {'risk_notes': note}, '$set': {'risk_notes_updated_at': when, 'updated_at': when}})
    if result.modified_count == 0:
        fresh = db.decisions.find_one({'_id': decision['_id']}, {'risk_notes': 1})
        if not any(n.get('suggestion_id') == sid for n in fresh.get('risk_notes') or []):
            return error(f'A decision can have at most {MAX_NOTES} risk notes', 409)
    db.risk_suggestions.update_one({'_id': suggestion['_id'], 'review_status': 'pending'}, {'$set': {
        'review_status': 'accepted', 'reviewed_by': g.user['_id'], 'reviewed_by_name': g.user.get('name'),
        'reviewed_at': when, 'saved_note_text': note['text']}})
    activity.log_activity(db, decision['_id'], RISK_SUGGESTION_ACCEPTED, f"AI suggestion saved as a risk note: {suggestion['title']}",
                          {'ref_id': sid, 'type': suggestion['generation_type']})
    body = suggestion_json(db.risk_suggestions.find_one({'_id': suggestion['_id']}))
    body['note'] = note
    return jsonify(body), 200


@risk_analysis_bp.route('/risk-suggestions/<suggestion_id>/reject', methods=['POST'])
@roles_required('proposer', 'admin')
def reject_suggestion(suggestion_id):
    """Reject a suggestion, or dismiss a pre-mortem scenario. It stays in the history."""
    suggestion, decision, err = load_suggestion(suggestion_id)
    if err:
        return err
    if suggestion['review_status'] != 'pending':
        return error(f"This suggestion is already {suggestion['review_status']}", 409)
    db = get_db()
    status = 'dismissed' if suggestion['generation_type'] == 'premortem' else 'rejected'
    db.risk_suggestions.update_one({'_id': suggestion['_id'], 'review_status': 'pending'}, {'$set': {
        'review_status': status, 'reviewed_by': g.user['_id'], 'reviewed_by_name': g.user.get('name'),
        'reviewed_at': now()}})
    activity.log_activity(db, decision['_id'], RISK_SUGGESTION_REJECTED, f"AI suggestion {status}: {suggestion['title']}",
                          {'ref_id': str(suggestion['_id'])})
    return jsonify(suggestion_json(db.risk_suggestions.find_one({'_id': suggestion['_id']}))), 200


@risk_analysis_bp.route('/risk-suggestions/<suggestion_id>', methods=['GET'])
@login_required
def get_suggestion(suggestion_id):
    """One suggestion with its sources, for audits of a saved note (via its suggestion_id)."""
    oid, err = parse_object_id(suggestion_id)
    if err:
        return err
    suggestion = get_db().risk_suggestions.find_one({'_id': oid})
    if suggestion is None:
        return error('Suggestion not found', 404)
    return jsonify(suggestion_json(suggestion)), 200

