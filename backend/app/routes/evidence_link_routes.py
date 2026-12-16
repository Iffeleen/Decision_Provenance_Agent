"""
Ifreet — Feature 12: Evidence -> Decision linking.

One evidence file can support several decisions, and one decision can have many
evidence files. Each link is a record in the `evidence_links` collection:

    {decision_id, evidence_id, origin ('upload' | 'manual' | 'legacy'), status ('active' | 'unlinked'),
     linked_by, linked_by_name, linked_at, unlinked_by, unlinked_by_name, unlinked_at}

Unlinking never deletes anything: the link is marked 'unlinked' and kept as history,
and the file stays. A unique index allows only one active link per decision and
evidence pair, so a double click or two open tabs cannot create duplicates.
Evidence uploaded before this feature has only `evidence.decision_id`; it gets its
link record ('legacy') the first time either side is looked at.

Who may link or unlink: the proposer who owns the decision, or an admin. A proposer
can only link evidence that belongs to one of their own decisions (or that they
uploaded). Unlinking follows the decision edit lock (draft or changes requested),
so evidence the approvers saw stays linked. Evidence linked after approval is
allowed but marked 'after_approval'.
"""
import re
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request
from pymongo.errors import BulkWriteError, DuplicateKeyError

from .. import activity
from ..auth import login_required, roles_required
from ..db import get_db
from .graph_routes import parse_object_id
from .provenance_routes import aware, iso

evidence_link_bp = Blueprint('evidence_links', __name__, url_prefix='/api')

EVIDENCE_LINKED = 'evidence_linked'      # activity log types (the timeline shows them with its default icon)
EVIDENCE_UNLINKED = 'evidence_unlinked'
UNLINK_ALLOWED = ('draft', 'changes_requested')  # same lock as editing the decision
PAGE_SIZE = 10
MAX_QUERY = 100

_indexed_dbs = set()


def ensure_indexes(db):
    """Indexes for both lookup directions, plus the one-active-link rule (safe to repeat)."""
    if id(db) in _indexed_dbs:
        return
    db.evidence_links.create_index([('decision_id', 1), ('evidence_id', 1)], unique=True,
                                   partialFilterExpression={'status': 'active'}, name='one_active_link')
    db.evidence_links.create_index([('decision_id', 1), ('linked_at', 1)])
    db.evidence_links.create_index([('evidence_id', 1), ('linked_at', 1)])
    _indexed_dbs.add(id(db))


def new_link(decision_id, evidence_id, origin, actor, linked_at=None):
    actor_id, actor_name = actor
    return {'decision_id': decision_id, 'evidence_id': evidence_id, 'origin': origin, 'status': 'active',
            'linked_by': actor_id, 'linked_by_name': actor_name,
            'linked_at': linked_at or datetime.now(timezone.utc)}


def create_link(db, decision_id, evidence_id, origin, actor):
    """Store an active link. Returns the record, or None if the pair is already linked."""
    ensure_indexes(db)
    record = new_link(decision_id, evidence_id, origin, actor)
    try:
        db.evidence_links.insert_one(record)
    except DuplicateKeyError:
        return None
    return record


def backfill_legacy(db, evidence_docs):
    """Give evidence from before this feature its link record, once. A pair that already
    has any record (even an unlinked one) is left alone, so an unlink is never undone."""
    docs = [e for e in evidence_docs if e.get('decision_id')]
    if not docs:
        return
    ensure_indexes(db)
    known = {(l['decision_id'], l['evidence_id']) for l in db.evidence_links.find(
        {'evidence_id': {'$in': [e['_id'] for e in docs]}}, {'decision_id': 1, 'evidence_id': 1})}
    missing = [new_link(e['decision_id'], e['_id'], 'legacy', (None, None), e.get('created_at'))
               for e in docs if (e['decision_id'], e['_id']) not in known]
    if missing:
        try:
            db.evidence_links.insert_many(missing, ordered=False)
        except BulkWriteError:
            pass  # another request stored the same pair first


def approved_at(decision):
    """When the last approver approved, if the decision is approved and that time is known."""
    if decision.get('status') not in ('approved', 'implemented'):
        return None
    times = [aware(s['acted_at']) for s in decision.get('approval_steps', []) if s.get('acted_at')]
    return max(times) if times else None


def approval_timing(link, approved):
    if approved is None or link.get('linked_at') is None:
        return None
    return 'after_approval' if aware(link['linked_at']) > approved else 'before_approval'


def can_manage(decision, user):
    return user['role'] == 'admin' or (user['role'] == 'proposer' and decision.get('created_by') == user['_id'])


def usable_evidence_filter(db, user):
    """Mongo filter for evidence this user may link: from their own decisions, or uploaded by them."""
    if user['role'] == 'admin':
        return {}
    owned = [d['_id'] for d in db.decisions.find({'created_by': user['_id']}, {'_id': 1})]
    linked = db.evidence_links.distinct('evidence_id', {'decision_id': {'$in': owned}})
    return {'$or': [{'uploaded_by': user['_id']}, {'decision_id': {'$in': owned}}, {'_id': {'$in': linked}}]}


def public_evidence(e):
    """Evidence details safe to send to the browser (no stored file name or path)."""
    if e is None:
        return None
    return {
        '_id': str(e['_id']), 'title': e.get('title'), 'description': e.get('description'),
        'type': e.get('type'), 'source': e.get('source'), 'original_filename': e.get('original_filename'),
        'file_size': e.get('file_size'), 'uploaded_at': iso(e.get('created_at')),
        'uploaded_by_name': e.get('uploaded_by_name'),
        'uploaded_for_decision': str(e['decision_id']) if e.get('decision_id') else None,
        'relevance': e.get('relevance'), 'ai_reading': e.get('ai_reading'),
        'download_url': f"/api/evidence/{e['_id']}/file" if e.get('stored_filename') else None,
        'meeting_id': str(e['meeting_id']) if e.get('meeting_id') else None,
    }


def link_json(link, approved):
    return {
        '_id': str(link['_id']), 'decision_id': str(link['decision_id']), 'evidence_id': str(link['evidence_id']),
        'origin': link.get('origin'), 'status': link['status'],
        'linked_at': iso(link.get('linked_at')), 'linked_by_name': link.get('linked_by_name'),
        'unlinked_at': iso(link.get('unlinked_at')), 'unlinked_by_name': link.get('unlinked_by_name'),
        'approval_timing': approval_timing(link, approved),
    }


def wants_history():
    return request.args.get('history') in ('1', 'true')


def load_decision(decision_id):
    """Returns (decision, error_response): one of them is None."""
    oid, err = parse_object_id(decision_id)
    if err:
        return None, err
    decision = get_db().decisions.find_one({'_id': oid})
    if decision is None:
        return None, (jsonify({'error': 'Decision not found'}), 404)
    return decision, None


@evidence_link_bp.route('/decisions/<decision_id>/evidence-links', methods=['GET'])
@login_required
def decision_evidence(decision_id):
    """Evidence supporting a decision (?history=1 also returns unlinked records)."""
    decision, err = load_decision(decision_id)
    if err:
        return err
    db = get_db()
    oid = decision['_id']
    backfill_legacy(db, list(db.evidence.find({'decision_id': oid}, {'decision_id': 1, 'created_at': 1})))
    query = {'decision_id': oid} if wants_history() else {'decision_id': oid, 'status': 'active'}
    links = list(db.evidence_links.find(query).sort('linked_at', -1))
    evidence = {e['_id']: e for e in db.evidence.find({'_id': {'$in': [l['evidence_id'] for l in links]}})}
    approved = approved_at(decision)
    items = [dict(link_json(l, approved), evidence=public_evidence(evidence.get(l['evidence_id']))) for l in links]
    return jsonify({
        'decision_id': str(oid), 'decision_status': decision.get('status'), 'approved_at': iso(approved),
        'can_link': can_manage(decision, g.user) and decision.get('status') != 'rejected',
        'can_unlink': can_manage(decision, g.user) and decision.get('status') in UNLINK_ALLOWED,
        'count': sum(1 for i in items if i['status'] == 'active'), 'links': items,
    }), 200


@evidence_link_bp.route('/evidence/<evidence_id>/decisions', methods=['GET'])
@login_required
def evidence_decisions(evidence_id):
    """Decisions an evidence file supports (?history=1 also returns unlinked records)."""
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    db = get_db()
    evidence = db.evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404
    backfill_legacy(db, [evidence])
    query = {'evidence_id': oid} if wants_history() else {'evidence_id': oid, 'status': 'active'}
    links = list(db.evidence_links.find(query).sort('linked_at', -1))
    decisions = {d['_id']: d for d in db.decisions.find(
        {'_id': {'$in': [l['decision_id'] for l in links]}}, {'title': 1, 'status': 1, 'approval_steps': 1})}
    items = []
    for l in links:
        d = decisions.get(l['decision_id'])
        items.append(dict(link_json(l, approved_at(d) if d else None),
                          decision={'_id': str(d['_id']), 'title': d.get('title') or 'Untitled decision',
                                    'status': d.get('status')} if d else None))
    return jsonify({'evidence': public_evidence(evidence),
                    'count': sum(1 for i in items if i['status'] == 'active'), 'links': items}), 200


@evidence_link_bp.route('/decisions/<decision_id>/evidence-links', methods=['POST'])
@roles_required('proposer', 'admin')
def link_evidence(decision_id):
    """Link evidence that already exists to this decision. Body: {"evidence_id": "..."}"""
    decision, err = load_decision(decision_id)
    if err:
        return err
    if not can_manage(decision, g.user):
        return jsonify({'error': 'Only the proposer who created this decision, or an admin, can link evidence'}), 403
    if decision.get('status') == 'rejected':
        return jsonify({'error': 'This decision was rejected, so evidence can no longer be linked'}), 409

    raw_id = (request.get_json(silent=True) or {}).get('evidence_id')
    if not isinstance(raw_id, str):
        return jsonify({'error': 'evidence_id is required'}), 400
    evidence_oid, err = parse_object_id(raw_id)
    if err:
        return err
    db = get_db()
    evidence = db.evidence.find_one({'_id': evidence_oid, **usable_evidence_filter(db, g.user)})
    if evidence is None:
        exists = db.evidence.count_documents({'_id': evidence_oid}, limit=1)
        return (jsonify({'error': 'You can only link evidence from your own decisions'}), 403) if exists \
            else (jsonify({'error': 'Evidence not found'}), 404)

    backfill_legacy(db, [evidence])  # so an older upload's own link is recorded before this one
    actor = (g.user['_id'], g.user.get('name'))
    link = create_link(db, decision['_id'], evidence_oid, 'manual', actor)
    if link is None:
        return jsonify({'error': 'This evidence is already linked to this decision'}), 409
    activity.log_activity(db, decision['_id'], EVIDENCE_LINKED, f"Evidence linked: {evidence.get('title', '')}",
                          {'ref_id': str(evidence_oid), 'link_id': str(link['_id']), 'title': evidence.get('title')},
                          actor=actor)
    return jsonify(dict(link_json(link, approved_at(decision)), evidence=public_evidence(evidence))), 201


@evidence_link_bp.route('/evidence-links/<link_id>/unlink', methods=['POST'])
@roles_required('proposer', 'admin')
def unlink_evidence(link_id):
    """Mark a link as unlinked. The evidence, its file and the link record all stay."""
    oid, err = parse_object_id(link_id)
    if err:
        return err
    db = get_db()
    link = db.evidence_links.find_one({'_id': oid})
    if link is None:
        return jsonify({'error': 'Link not found'}), 404
    decision = db.decisions.find_one({'_id': link['decision_id']}) or {}
    if not decision or not can_manage(decision, g.user):
        return jsonify({'error': 'Only the proposer who created this decision, or an admin, can unlink evidence'}), 403
    if decision.get('status') not in UNLINK_ALLOWED:
        return jsonify({'error': f"Evidence cannot be unlinked while the decision is {decision.get('status')}: "
                                 'approvers have already seen it'}), 409

    now = datetime.now(timezone.utc)
    changes = {'status': 'unlinked', 'unlinked_by': g.user['_id'], 'unlinked_by_name': g.user.get('name'),
               'unlinked_at': now}
    result = db.evidence_links.update_one({'_id': oid, 'status': 'active'}, {'$set': changes})
    if result.modified_count == 0:
        return jsonify({'error': 'This evidence is already unlinked'}), 409
    link.update(changes)
    evidence = db.evidence.find_one({'_id': link['evidence_id']}, {'title': 1}) or {}
    activity.log_activity(db, link['decision_id'], EVIDENCE_UNLINKED, f"Evidence unlinked: {evidence.get('title', '')}",
                          {'ref_id': str(link['evidence_id']), 'link_id': link_id, 'title': evidence.get('title')},
                          actor=(g.user['_id'], g.user.get('name')))
    return jsonify(link_json(link, approved_at(decision))), 200


@evidence_link_bp.route('/decisions/<decision_id>/linkable-evidence', methods=['GET'])
@roles_required('proposer', 'admin')
def linkable_evidence(decision_id):
    """Evidence this user may link here and that is not linked yet. ?q=search&page=1"""
    decision, err = load_decision(decision_id)
    if err:
        return err
    if not can_manage(decision, g.user):
        return jsonify({'error': 'Only the proposer who created this decision, or an admin, can link evidence'}), 403
    db = get_db()
    q = request.args.get('q', '').strip()[:MAX_QUERY]
    try:
        page = max(1, int(request.args.get('page', 1)))
    except ValueError:
        return jsonify({'error': 'page must be a number'}), 400

    backfill_legacy(db, list(db.evidence.find({'decision_id': decision['_id']}, {'decision_id': 1, 'created_at': 1})))
    linked_here = db.evidence_links.distinct('evidence_id', {'decision_id': decision['_id'], 'status': 'active'})
    conditions = [usable_evidence_filter(db, g.user), {'_id': {'$nin': linked_here}}]
    if q:
        pattern = {'$regex': re.escape(q), '$options': 'i'}
        conditions.append({'$or': [{'title': pattern}, {'original_filename': pattern}]})
    query = {'$and': conditions}
    total = db.evidence.count_documents(query)
    docs = db.evidence.find(query).sort('created_at', -1).skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    return jsonify({'items': [public_evidence(e) for e in docs], 'page': page,
                    'pages': max(1, -(-total // PAGE_SIZE)), 'total': total}), 200
