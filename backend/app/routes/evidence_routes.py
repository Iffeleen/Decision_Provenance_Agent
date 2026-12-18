"""
Ifreet — Feature 2: Evidence Attachments and Feature 12: Evidence -> Decision linking.

Files are saved in backend/uploads/ under a random name; MongoDB stores the
details plus `decision_id`, which is the link the graph view follows.
Evidence documents keep Pritam's fields (title, description, type, source)
so uploaded files appear as evidence nodes in the graph.

Images and scanned PDFs are also read by AI after upload (see evidence_ai.py);
the result is saved on the evidence as the optional `ai_reading` field.
"""
import hashlib
import os
import re
import uuid
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify, request, send_from_directory
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from werkzeug.utils import secure_filename

from .. import activity, evidence_ai
from ..auth import roles_required
from ..db import get_db
from .evidence_link_routes import can_manage, create_link
from .graph_routes import parse_object_id, serialize_doc

evidence_bp = Blueprint('evidence', __name__, url_prefix='/api')

UPLOAD_FOLDER = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'uploads'))
ALLOWED_EXTENSIONS = {'pdf', 'txt', 'png', 'jpg', 'jpeg', 'xlsx', 'csv'}
STOP_WORDS = {'that', 'this', 'with', 'from', 'have', 'will', 'their', 'they',
              'them', 'into', 'which', 'been', 'were', 'also', 'than', 'then',
              'these', 'those', 'such', 'more', 'most', 'about', 'over'}
RELEVANCE_THRESHOLD = 0.3
# First bytes every real file of that type starts with (txt and csv are checked as plain text)
SIGNATURES = {'png': b'\x89PNG\r\n\x1a\n', 'jpg': b'\xff\xd8\xff', 'jpeg': b'\xff\xd8\xff', 'xlsx': b'PK\x03\x04'}
MAX_EVIDENCE_BYTES = 10 * 1024 * 1024  # own limit, since Flask's limit is sized for meeting recordings
READING_FAILED = 'AI could not read this file right now. The file is saved, so you can try again.'


def get_extension(filename):
    return filename.rsplit('.', 1)[1].lower() if '.' in filename else ''


def extract_text(path, extension):
    if extension == 'txt':
        with open(path, encoding='utf-8', errors='ignore') as f:
            return f.read()
    if extension == 'pdf':
        return ' '.join(page.extract_text() or '' for page in PdfReader(path).pages)
    return None


def content_matches(path, extension):
    """The file's content must match its extension, so a renamed program or web page is rejected."""
    with open(path, 'rb') as f:
        head = f.read(8192)
    if extension == 'pdf':
        return b'%PDF-' in head[:1024]
    if extension in SIGNATURES:
        return head.startswith(SIGNATURES[extension])
    return head.startswith((b'\xff\xfe', b'\xfe\xff')) or b'\x00' not in head  # text, or UTF-16 text


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            digest.update(chunk)
    return digest.hexdigest()


def keywords(text):
    return {w for w in re.findall(r'[a-z]{4,}', text.lower()) if w not in STOP_WORDS}


def check_relevance(file_text, decision):
    # Pritam's schema has no abstract, so the decision's own words stand in for it.
    reference = ' '.join(decision.get(f, '') for f in ('title', 'description', 'purpose'))
    reference_words = keywords(reference)
    if file_text is None or not reference_words:
        return {'status': 'not_checked', 'score': None,
                'reason': 'Content check supports PDF and TXT files only'}
    matched = reference_words & keywords(file_text)
    score = round(len(matched) / len(reference_words), 2)
    status = 'relevant' if score >= RELEVANCE_THRESHOLD else 'possibly_unrelated'
    return {'status': status, 'score': score, 'matched_keywords': sorted(matched)[:20]}


def run_ai_reading(db, evidence, path, file_text, decision):
    """Read an image or scanned PDF with AI and save the result on the evidence.
    Returns the reading, or None if this file is not one AI reads. Never raises:
    the evidence is already saved, and a failed reading must not lose it."""
    if not evidence_ai.enabled():
        return None
    try:
        mime_type, skip_reason = evidence_ai.plan_reading(path, evidence['type'])
    except Exception:
        mime_type, skip_reason = None, 'This file could not be opened for AI reading.'
    if mime_type is None and skip_reason is None:
        return None

    now = datetime.now(timezone.utc)
    if skip_reason:
        reading = {'status': 'skipped', 'reason': skip_reason, 'processed_at': now}
    else:
        sha256 = file_sha256(path)
        # The same file was read before (on any decision): reuse it instead of a second AI call.
        earlier = db.evidence.find_one({'ai_reading.sha256': sha256, 'ai_reading.status': 'done'}, {'ai_reading': 1})
        if earlier:
            reading = dict(earlier['ai_reading'], processed_at=now)
        else:
            try:
                reading = {'status': 'done', **evidence_ai.read_file(path, mime_type),
                           'sha256': sha256, 'processed_at': now}
            except evidence_ai.ReadingError as exc:
                # Evidence id and error type only: the file's content never goes in the log.
                current_app.logger.warning('AI reading failed for evidence %s: %s', evidence['_id'], exc)
                reading = {'status': 'failed', 'error': READING_FAILED, 'sha256': sha256, 'processed_at': now}

    updates = {'ai_reading': reading}
    if reading['status'] == 'done' and reading['text']:
        # Scans and photos have no typed text, so check relevance on what the AI read.
        combined = ' '.join(t for t in (file_text, reading['text']) if t)
        updates['relevance'] = dict(check_relevance(combined, decision), checked_with='ai_reading')
    db.evidence.update_one({'_id': evidence['_id']}, {'$set': updates})
    evidence.update(updates)
    return reading


@evidence_bp.route('/decisions/<decision_id>/evidence', methods=['POST'])
@roles_required('proposer', 'admin')  # Eshika: backend permission check
def upload_evidence(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err
    db = get_db()
    decision = db.decisions.find_one({'_id': oid})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404
    if not can_manage(decision, g.user):
        return jsonify({'error': 'Only the proposer who created this decision can add evidence to it'}), 403

    file = request.files.get('file')
    if file is None or file.filename == '':
        return jsonify({'error': "No file uploaded. Send it in a form-data field named 'file'"}), 400

    original_name = secure_filename(file.filename)
    extension = get_extension(original_name)
    if extension not in ALLOWED_EXTENSIONS:
        allowed = ', '.join(sorted(ALLOWED_EXTENSIONS))
        return jsonify({'error': f'File type not allowed. Allowed types: {allowed}'}), 400

    description = request.form.get('description', '').strip()
    if len(description) > 1000:
        return jsonify({'error': 'Description must be at most 1000 characters'}), 400

    os.makedirs(UPLOAD_FOLDER, exist_ok=True)
    stored_name = f'{uuid.uuid4().hex}.{extension}'
    path = os.path.join(UPLOAD_FOLDER, stored_name)
    file.save(path)

    file_size = os.path.getsize(path)
    if file_size == 0:
        os.remove(path)
        return jsonify({'error': 'File is empty'}), 400
    if file_size > MAX_EVIDENCE_BYTES:
        os.remove(path)
        return jsonify({'error': 'File is larger than 10 MB'}), 413
    if not content_matches(path, extension):
        os.remove(path)
        return jsonify({'error': f'File content does not match its .{extension} extension'}), 400

    try:
        text = extract_text(path, extension)
    except PdfReadError:
        os.remove(path)
        return jsonify({'error': 'File is not a valid PDF'}), 400

    uploader_id, uploader_name = activity.actor_fields()
    evidence = {
        'decision_id': oid,
        'title': request.form.get('title', '').strip()[:200] or original_name,
        'description': description,
        'type': extension,
        'source': 'Uploaded file',
        'original_filename': original_name,
        'stored_filename': stored_name,
        'file_size': file_size,
        'relevance': check_relevance(text, decision),
        'uploaded_by': uploader_id,
        'uploaded_by_name': uploader_name,
        'created_at': datetime.now(timezone.utc),
    }
    db.evidence.insert_one(evidence)
    create_link(db, oid, evidence['_id'], 'upload', (uploader_id, uploader_name))  # Feature 12: linked to this decision
    activity.log_activity(db, oid, activity.EVIDENCE_UPLOADED, f"Evidence uploaded: {evidence['title']}",
                          {'ref_id': str(evidence['_id']), 'title': evidence['title'], 'filename': original_name,
                           'type': extension})
    run_ai_reading(db, evidence, path, text, decision)
    return jsonify(serialize_doc(evidence)), 201


@evidence_bp.route('/decisions/<decision_id>/evidence', methods=['GET'])
def list_evidence(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err
    db = get_db()
    if db.decisions.find_one({'_id': oid}) is None:
        return jsonify({'error': 'Decision not found'}), 404

    docs = db.evidence.find({'decision_id': oid}).sort('created_at', -1)
    evidence = [serialize_doc(d) for d in docs]
    return jsonify({'decision_id': decision_id, 'count': len(evidence), 'evidence': evidence}), 200


@evidence_bp.route('/evidence/<evidence_id>/file', methods=['GET'])
def download_evidence(evidence_id):
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    evidence = get_db().evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404
    if not evidence.get('stored_filename'):
        return jsonify({'error': 'This evidence has no attached file'}), 404
    return send_from_directory(UPLOAD_FOLDER, evidence['stored_filename'],
                               download_name=evidence['original_filename'])


@evidence_bp.route('/evidence/<evidence_id>/ai-reading', methods=['POST'])
def retry_ai_reading(evidence_id):
    """Run AI reading again, for example after it failed. A file already read is not sent again."""
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    if not evidence_ai.enabled():
        return jsonify({'error': 'AI reading is turned off on this server'}), 503
    db = get_db()
    evidence = db.evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404
    if (evidence.get('ai_reading') or {}).get('status') == 'done':
        return jsonify(serialize_doc(evidence)), 200

    path = os.path.join(UPLOAD_FOLDER, evidence.get('stored_filename') or '')
    if not evidence.get('stored_filename') or not os.path.isfile(path):
        return jsonify({'error': 'The file for this evidence is missing'}), 404
    try:
        text = extract_text(path, evidence.get('type'))
    except PdfReadError:
        text = None
    decision = db.decisions.find_one({'_id': evidence.get('decision_id')}) or {}
    if run_ai_reading(db, evidence, path, text, decision) is None:
        return jsonify({'error': 'AI reading is only for images and scanned PDFs'}), 400
    return jsonify(serialize_doc(evidence)), 200


@evidence_bp.route('/evidence/<evidence_id>', methods=['DELETE'])
@roles_required('proposer', 'admin')  # Eshika: backend permission check
def delete_evidence(evidence_id):
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    db = get_db()
    evidence = db.evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404
    if not can_manage(db.decisions.find_one({'_id': evidence.get('decision_id')}) or {}, g.user):
        return jsonify({'error': 'Only the proposer who created this decision can delete its evidence'}), 403
    # Feature 12: a file that also supports other decisions must be unlinked from them first.
    others = db.evidence_links.distinct('decision_id', {'evidence_id': oid, 'status': 'active'})
    if any(d != evidence.get('decision_id') for d in others):
        return jsonify({'error': 'This file also supports other decisions. Unlink it from them first.'}), 409
    if evidence.get('meeting_id'):  # Feature 3: the source of a transcript is kept for audits
        return jsonify({'error': 'This is the original file of a meeting transcript, so it cannot be deleted'}), 409

    if evidence.get('stored_filename'):
        path = os.path.join(UPLOAD_FOLDER, evidence['stored_filename'])
        if os.path.exists(path):
            os.remove(path)
    db.evidence.delete_one({'_id': oid})
    actor_id, actor_name = activity.actor_fields()
    db.evidence_links.update_many({'evidence_id': oid, 'status': 'active'}, {'$set': {
        'status': 'unlinked', 'unlinked_by': actor_id, 'unlinked_by_name': actor_name,
        'unlinked_at': datetime.now(timezone.utc), 'unlink_reason': 'evidence_deleted'}})  # history stays
    if evidence.get('decision_id'):
        activity.log_activity(db, evidence['decision_id'], activity.EVIDENCE_DELETED,
                              f"Evidence deleted: {evidence.get('title', '')}",
                              {'ref_id': evidence_id, 'title': evidence.get('title')})
    return jsonify({'message': 'Evidence deleted', 'id': evidence_id}), 200


@evidence_bp.app_errorhandler(413)
def file_too_large(e):
    return jsonify({'error': 'File is too large (evidence: up to 10 MB, meeting recordings: up to 100 MB)'}), 413
