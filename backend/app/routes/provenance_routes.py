"""
Pritam — Module 3: "Why Did We Do This?" query and Decision History Timeline.

GET  /api/decisions/<id>/why        reasons, evidence, transcripts, assumptions, approval history
GET  /api/decisions/<id>/why/explain  the same record explained in plain English by Google Gemini
GET  /api/decisions/<id>/timeline   one chronological list of everything that happened to the decision
POST /api/decisions/<id>/implement  mark an approved decision as implemented
POST /api/decisions/<id>/meetings   add a meeting transcript (pasted text or a .txt file)

History comes from the `activity_logs` collection (see app/activity.py). For things
that happened before logging existed, events are read from the existing records
(decisions, evidence, assumptions, tasks, risk_assessments, meetings) and marked
source = "record". A record that is already in the log is never shown twice.
"""
from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, jsonify, request

from .. import activity, why_ai
from ..auth import login_required, roles_required
from ..db import get_db
from .graph_routes import parse_object_id, serialize_doc

provenance_bp = Blueprint('provenance', __name__, url_prefix='/api')

MAX_TRANSCRIPT = 200_000
SAME_MOMENT = timedelta(seconds=2)


# ---------- small helpers ----------

def aware(dt):
    """Mongo returns naive UTC datetimes; make them explicit UTC."""
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt):
    return aware(dt).isoformat() if dt else None


def find_decision(decision_id):
    oid, error = parse_object_id(decision_id)
    if error:
        return None, None, error
    decision = get_db().decisions.find_one({'_id': oid})
    if decision is None:
        return None, None, (jsonify({'error': 'Decision not found'}), 404)
    return oid, decision, None


def can_implement(decision, user):
    """Approved decisions only; the proposer who owns it, or an admin."""
    if decision.get('status') != 'approved' or user is None:
        return False
    return user['role'] == 'admin' or (user['role'] == 'proposer' and decision.get('created_by') == user['_id'])


def decision_summary(decision, user):
    return {
        '_id': str(decision['_id']),
        'title': decision.get('title', ''),
        'status': decision.get('status', 'draft'),
        'sample': bool(decision.get('_seeded')),
        'can_implement': can_implement(decision, user),
    }


def load_logs(db, oid):
    activity.ensure_indexes(db)
    return list(db.activity_logs.find({'decision_id': oid}).sort('created_at', 1))


# ---------- Why Did We Do This? ----------

def reasons_section(decision, logs):
    current = {
        'title': decision.get('title'), 'description': decision.get('description'),
        'purpose': decision.get('purpose'), 'importance': decision.get('importance'),
        'proposed_by': decision.get('proposed_by'), 'status': decision.get('status', 'draft'),
        'decision_date': iso(decision.get('decision_date')),
    }
    created = next((l for l in logs if l['type'] == activity.DECISION_CREATED), None)
    original = (created or {}).get('metadata', {}).get('original')
    edits = [{'at': iso(l['created_at']), 'actor': l.get('actor_name'),
              'changes': l.get('metadata', {}).get('changes', {})}
             for l in logs if l['type'] == activity.DECISION_UPDATED]
    if original:
        note = ('Original wording as first submitted.' if edits else
                'Original wording as first submitted (no edits recorded since).')
    else:
        note = ('The original wording was not recorded for this decision, so the values shown are the '
                'current recorded information, not necessarily the original.')
    return {'current': current, 'original': original, 'original_recorded': bool(original),
            'edits': edits, 'note': note}


def approvals_section(decision, logs):
    rounds = {}

    def new_round(n):
        return {'round': n, 'submitted_at': None, 'submitted_by': None, 'resubmission': False,
                'approvers': [], 'reviews': []}

    for l in logs:
        md = l.get('metadata', {})
        if l['type'] in activity.SUBMIT_TYPES:
            r = rounds.setdefault(md.get('round', 1), new_round(md.get('round', 1)))
            r.update(submitted_at=iso(l['created_at']), submitted_by=l.get('actor_name'),
                     resubmission=l['type'] == activity.RESUBMITTED, approvers=md.get('approvers', []))
        elif l['type'] in activity.REVIEW_TYPES:
            r = rounds.setdefault(md.get('round', 1), new_round(md.get('round', 1)))
            r['reviews'].append({'action': l['type'], 'approver': md.get('approver') or l.get('actor_name'),
                                 'comment': md.get('comment'), 'at': iso(l['created_at'])})
    steps = [{'order': s.get('order'), 'approver': s.get('approver_name'), 'status': s.get('status'),
              'comment': s.get('comment'), 'acted_at': iso(s.get('acted_at'))}
             for s in decision.get('approval_steps', [])]
    recorded = bool(rounds)
    if recorded:
        note = None
    elif any(s['acted_at'] for s in steps):
        note = ('Earlier approval history was not recorded for this decision. Only the current state of the '
                'approval chain is shown.')
    elif decision.get('status') in ('approved', 'implemented', 'rejected'):
        note = (f"This decision is marked {decision.get('status')}, but no approval record exists for it "
                'in the system.')
    else:
        note = 'This decision has not been through the approval chain yet.'
    return {'recorded': recorded, 'rounds': [rounds[n] for n in sorted(rounds)],
            'current_steps': steps, 'note': note}


def collect_why(db, oid, decision):
    """Everything recorded about why the decision was made."""
    logs = load_logs(db, oid)
    evidence = [{
        '_id': str(e['_id']), 'title': e.get('title'), 'description': e.get('description'),
        'type': e.get('type'), 'source': e.get('source'), 'original_filename': e.get('original_filename'),
        'created_at': iso(e.get('created_at')), 'relevance': (e.get('relevance') or {}),
        'has_file': bool(e.get('stored_filename')),
        'download_url': f"/api/evidence/{e['_id']}/file" if e.get('stored_filename') else None,
        'sample': bool(e.get('_seeded')),
    } for e in db.evidence.find({'decision_id': oid}).sort('created_at', 1)]
    meetings = [{
        '_id': str(m['_id']), 'title': m.get('title'), 'meeting_date': iso(m.get('meeting_date')),
        'attendees': m.get('attendees', []), 'transcript': m.get('transcript', ''),
        'source': m.get('source') or ('Sample data' if m.get('_seeded_meeting') else 'Recorded transcript'),
        'added_by': m.get('created_by_name'), 'created_at': iso(m.get('created_at')),
        'sample': bool(m.get('_seeded_meeting')),
    } for m in db.meetings.find({'decision_id': oid}).sort('meeting_date', 1)]
    assumptions = [{
        '_id': str(a['_id']), 'title': a.get('title'), 'description': a.get('description'),
        'status': a.get('status'), 'review_date': iso(a.get('review_date')),
        'created_at': iso(a.get('created_at')), 'updated_at': iso(a.get('updated_at')),
    } for a in db.assumptions.find({'decision_id': oid}).sort('created_at', 1)]
    return {
        'decision': decision_summary(decision, g.user),
        'implemented': {'at': iso(decision.get('implemented_at')), 'by': decision.get('implemented_by_name')}
        if decision.get('status') == 'implemented' else None,
        'reasons': reasons_section(decision, logs),
        'evidence': evidence,
        'meetings': meetings,
        'assumptions': assumptions,
        'approvals': approvals_section(decision, logs),
        'history_recorded': bool(logs),
    }


@provenance_bp.route('/decisions/<decision_id>/why', methods=['GET'])
@login_required
def why(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    try:
        return jsonify(collect_why(get_db(), oid, decision)), 200
    except Exception:
        activity.logger.exception('why query failed')
        return jsonify({'error': 'Could not load the explanation for this decision'}), 500


# A GET, like the evidence integrity check, so auditors (read-only) can use it too.
@provenance_bp.route('/decisions/<decision_id>/why/explain', methods=['GET'])
@login_required
def explain_why(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    try:
        data = collect_why(get_db(), oid, decision)
        record = why_ai.build_record(data['reasons'], data['evidence'], data['meetings'],
                                     data['assumptions'], data['approvals'])
        return jsonify(why_ai.explain(record)), 200
    except why_ai.ExplainError as exc:
        activity.logger.warning('AI explanation failed for decision %s: %s', oid, exc)
        if exc.code == 'not_configured':
            return jsonify({'error': 'The AI explanation is not set up: add GEMINI_API_KEY to backend/.env '
                                     'and restart the app.', 'code': exc.code}), 503
        return jsonify({'error': 'Gemini could not write an explanation right now. Please try again.',
                        'code': exc.code}), 502
    except Exception:
        activity.logger.exception('why explanation failed')
        return jsonify({'error': 'Could not explain this decision'}), 500


# ---------- Timeline ----------

def build_timeline(db, oid, decision, logs):
    """Merge the activity log with events read from existing records, without duplicates."""
    events = []

    def add(type_, description, at, actor=None, metadata=None, source='record'):
        if at is not None:
            events.append({'type': type_, 'description': description, 'at': iso(at), 'actor': actor,
                           'metadata': metadata or {}, 'source': source, '_t': aware(at)})

    logged = {}  # (type, ref_id) -> [datetimes]
    for l in logs:
        md = l.get('metadata', {})
        add(l['type'], l.get('description', ''), l['created_at'], l.get('actor_name'), md, 'log')
        if md.get('ref_id'):
            logged.setdefault((l['type'], md['ref_id']), []).append(aware(l['created_at']))
    logged_types = {l['type'] for l in logs}

    def is_logged(type_, ref):
        return (type_, str(ref)) in logged

    # creation
    if activity.DECISION_CREATED not in logged_types and decision.get('created_at'):
        creator = None
        if decision.get('created_by'):
            user = db.users.find_one({'_id': decision['created_by']}, {'name': 1})
            creator = user['name'] if user else None
        add(activity.DECISION_CREATED, f"Decision created: {decision.get('title', '')}",
            decision['created_at'], creator or decision.get('proposed_by'),
            {'proposed_by': decision.get('proposed_by')})
    # implementation
    if activity.IMPLEMENTED not in logged_types and decision.get('implemented_at'):
        add(activity.IMPLEMENTED, 'Decision marked as implemented', decision['implemented_at'],
            decision.get('implemented_by_name'))
    # approvals recorded before logging existed (current round only)
    if not logged_types & set(activity.REVIEW_TYPES):
        for s in decision.get('approval_steps', []):
            if s.get('acted_at') and s.get('status') in activity.REVIEW_TYPES:
                add(s['status'], f"{s.get('approver_name')} {s['status'].replace('_', ' ')}", s['acted_at'],
                    s.get('approver_name'), {'comment': s.get('comment'), 'note': 'current approval round only'})
    # evidence
    for e in db.evidence.find({'decision_id': oid}):
        if not is_logged(activity.EVIDENCE_UPLOADED, e['_id']):
            add(activity.EVIDENCE_UPLOADED, f"Evidence uploaded: {e.get('title', '')}", e.get('created_at'),
                None, {'title': e.get('title'), 'filename': e.get('original_filename'), 'type': e.get('type')})
    # assumptions
    for a in db.assumptions.find({'decision_id': oid}):
        if not is_logged(activity.ASSUMPTION_CREATED, a['_id']):
            add(activity.ASSUMPTION_CREATED, f"Assumption added: {a.get('title', '')}", a.get('created_at'))
        created, updated = aware(a.get('created_at')), aware(a.get('updated_at'))
        if (created and updated and updated - created > SAME_MOMENT
                and not is_logged(activity.ASSUMPTION_UPDATED, a['_id'])):
            add(activity.ASSUMPTION_UPDATED, f"Assumption updated: {a.get('title', '')} (details not recorded)",
                updated, None, {'status': a.get('status')})
    # tasks
    for t in db.tasks.find({'decision_id': oid}):
        if not is_logged(activity.TASK_CREATED, t['_id']):
            add(activity.TASK_CREATED, f"Task created: {t.get('title', '')} (assigned to {t.get('assigned_to', '?')})",
                t.get('created_at'), None, {'assigned_to': t.get('assigned_to')})
        for h in t.get('status_history', []):
            if h.get('from') is None:
                continue  # the initial 'pending' entry is the creation
            times = logged.get((activity.TASK_STATUS_CHANGED, str(t['_id'])), [])
            if any(abs(aware(h['changed_at']) - lt) <= SAME_MOMENT for lt in times):
                continue
            add(activity.TASK_STATUS_CHANGED, f"Task \"{t.get('title', '')}\" moved from {h['from']} to {h['to']}",
                h['changed_at'], None, {'from': h['from'], 'to': h['to']})
    # risk assessments
    for r in db.risk_assessments.find({'decision_id': oid}):
        if not is_logged(activity.RISK_ASSESSED, r['_id']):
            add(activity.RISK_ASSESSED,
                f"Market risk assessed ({r.get('base')}/{r.get('quote')}, {r.get('days')} days): {r.get('risk_level')} risk",
                r.get('created_at'), None, {'risk_level': r.get('risk_level')})
    # meeting transcripts
    for m in db.meetings.find({'decision_id': oid}):
        if not is_logged(activity.TRANSCRIPT_ADDED, m['_id']):
            add(activity.TRANSCRIPT_ADDED, f"Meeting transcript on file: {m.get('title', '')}", m.get('created_at'),
                m.get('created_by_name'), {'sample': bool(m.get('_seeded_meeting')),
                                           'meeting_date': iso(m.get('meeting_date'))})

    events.sort(key=lambda e: e['_t'])
    for i, e in enumerate(events):
        e['id'] = i + 1
        del e['_t']
    return events


@provenance_bp.route('/decisions/<decision_id>/timeline', methods=['GET'])
@login_required
def timeline(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    try:
        db = get_db()
        logs = load_logs(db, oid)
        events = build_timeline(db, oid, decision, logs)
        note = None
        if not logs:
            note = ('Detailed history (edits, approvals, status changes) was not recorded for this decision. '
                    'Only events that can be read from existing records are shown.')
        return jsonify({'decision': decision_summary(decision, g.user), 'count': len(events),
                        'events': events, 'history_note': note}), 200
    except Exception:
        activity.logger.exception('timeline failed')
        return jsonify({'error': 'Could not load the timeline for this decision'}), 500


# ---------- Implement ----------

@provenance_bp.route('/decisions/<decision_id>/implement', methods=['POST'])
@roles_required('proposer', 'admin')
def implement_decision(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    if g.user['role'] != 'admin' and decision.get('created_by') != g.user['_id']:
        return jsonify({'error': 'Only the proposer who created this decision (or an admin) can mark it implemented'}), 403
    if decision.get('status') == 'implemented':
        return jsonify({'error': 'This decision is already marked as implemented'}), 409
    if decision.get('status') != 'approved':
        return jsonify({'error': f"Only approved decisions can be implemented (this one is {decision.get('status')})"}), 409

    note = ((request.get_json(silent=True) or {}).get('note') or '').strip()
    if len(note) > 1000:
        return jsonify({'error': 'Note must be at most 1000 characters'}), 400

    now = datetime.now(timezone.utc)
    db = get_db()
    # Only matches while still approved, so two clicks cannot both implement it.
    result = db.decisions.update_one({'_id': oid, 'status': 'approved'}, {'$set': {
        'status': 'implemented', 'implemented_at': now, 'implemented_by': g.user['_id'],
        'implemented_by_name': g.user['name'], 'updated_at': now}})
    if result.matched_count == 0:
        return jsonify({'error': 'This decision is no longer approved. Reload and try again.'}), 409
    activity.log_activity(db, oid, activity.IMPLEMENTED, f"{g.user['name']} marked the decision as implemented",
                          {'note': note or None})
    return jsonify({'decision': decision_summary(db.decisions.find_one({'_id': oid}), g.user),
                    'implemented_at': iso(now), 'implemented_by': g.user['name']}), 200


# ---------- Meeting transcript upload ----------

@provenance_bp.route('/decisions/<decision_id>/meetings', methods=['POST'])
@login_required
def add_meeting(decision_id):
    oid, decision, error = find_decision(decision_id)
    if error:
        return error
    if request.is_json:
        data, upload = request.get_json(silent=True) or {}, None
    else:
        data, upload = request.form, request.files.get('file')

    title = (data.get('title') or '').strip()
    if not 3 <= len(title) <= 200:
        return jsonify({'error': 'Title must be 3 to 200 characters'}), 400

    meeting_date = None
    raw_date = (data.get('meeting_date') or '').strip()
    if raw_date:
        try:
            meeting_date = datetime.strptime(raw_date, '%Y-%m-%d').replace(tzinfo=timezone.utc)
        except ValueError:
            return jsonify({'error': 'meeting_date must be in YYYY-MM-DD format'}), 400

    attendees = [a.strip()[:100] for a in (data.get('attendees') or '').split(',') if a.strip()][:30]

    transcript, source = (data.get('transcript') or '').strip(), 'Pasted text'
    if upload is not None and upload.filename:
        if not upload.filename.lower().endswith('.txt'):
            return jsonify({'error': 'Only .txt transcript files are supported'}), 400
        transcript = upload.read(MAX_TRANSCRIPT * 4 + 1).decode('utf-8', errors='ignore').strip()
        source = f'Uploaded file: {upload.filename[:100]}'
    if not 20 <= len(transcript) <= MAX_TRANSCRIPT:
        return jsonify({'error': f'Transcript must be 20 to {MAX_TRANSCRIPT:,} characters'}), 400

    now = datetime.now(timezone.utc)
    meeting = {'decision_id': oid, 'title': title, 'meeting_date': meeting_date, 'attendees': attendees,
               'transcript': transcript, 'source': source, 'created_by': g.user['_id'],
               'created_by_name': g.user['name'], 'created_at': now}
    db = get_db()
    db.meetings.insert_one(meeting)
    activity.log_activity(db, oid, activity.TRANSCRIPT_ADDED, f'Meeting transcript added: {title}',
                          {'ref_id': str(meeting['_id']), 'title': title, 'source': source})
    return jsonify(serialize_doc(meeting)), 201
