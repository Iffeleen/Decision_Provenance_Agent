"""
Ifreet — Feature 2: Evidence Attachments.

Files are saved in backend/uploads/ under a random name; MongoDB stores the
details plus `decision_id`, which is the link the graph view follows.
Evidence documents keep Pritam's fields (title, description, type, source)
so uploaded files appear as evidence nodes in the graph.

Images and scanned PDFs are also read by AI after upload (see evidence_ai.py);
the result is saved on the evidence as the optional `ai_reading` field.

Tamper-proof evidence: every new file gets `original_sha256` at upload, before any
other processing. It is written once and never changed; verification recalculates the
stored file's fingerprint and compares (integrity_status, last_verified_at). PDFs also
get Key Facts (see key_facts.py), tied to the fingerprint they were read from.
"""
import hashlib
import hmac
import os
import re
import uuid
from datetime import datetime, timezone

from flask import Blueprint, current_app, g, jsonify, request, send_from_directory
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from werkzeug.utils import secure_filename

from .. import activity, evidence_ai, key_facts
from ..auth import roles_required
from ..db import get_db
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
EVIDENCE_INTEGRITY_CHECKED = 'evidence_integrity_checked'  # activity log type (timeline default icon)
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


def can_manage(decision, user):
    """The proposer who created the decision, or an admin (Eshika's permission rule)."""
    return user['role'] == 'admin' or (user['role'] == 'proposer' and decision.get('created_by') == user['_id'])


def fingerprint_fields(path):
    """Fingerprint of a just-saved upload: the original, plus a first 'verified' check."""
    now = datetime.now(timezone.utc)
    sha256 = file_sha256(path)
    return {'original_sha256': sha256, 'integrity_status': 'verified', 'last_verified_at': now,
            'last_seen_sha256': sha256}


def verify_integrity(db, evidence):
    """Recalculate the stored file's SHA-256 and compare it with the original.
    Saves the result (never touching original_sha256) and returns it."""
    now = datetime.now(timezone.utc)
    original = evidence.get('original_sha256')
    path = os.path.join(UPLOAD_FOLDER, evidence.get('stored_filename') or '')
    current = None
    if not original:
        status = 'unverified'   # uploaded before fingerprinting: there is nothing trustworthy to compare with
    elif not evidence.get('stored_filename') or not os.path.isfile(path):
        status = 'failed'
    else:
        try:
            current = file_sha256(path)
            status = 'verified' if hmac.compare_digest(current, original) else 'changed'
        except OSError:
            status = 'failed'
    changes = {'integrity_status': status, 'last_verified_at': now, 'last_seen_sha256': current}
    if status == 'changed' and evidence.get('extraction_status') in ('done', 'no_facts'):
        changes['extraction_status'] = 'outdated'  # facts came from the original file, not this one
    db.evidence.update_one({'_id': evidence['_id']}, {'$set': changes})
    evidence.update(changes)
    return changes


def integrity_json(evidence):
    return {'evidence_id': str(evidence['_id']), 'integrity_status': evidence.get('integrity_status') or 'unverified',
            'last_verified_at': evidence['last_verified_at'].isoformat() if evidence.get('last_verified_at') else None,
            'original_sha256': evidence.get('original_sha256'), 'current_sha256': evidence.get('last_seen_sha256'),
            'algorithm': 'SHA-256', 'extraction_status': evidence.get('extraction_status')}


def log_integrity(db, evidence, how):
    activity.log_activity(db, evidence.get('decision_id'), EVIDENCE_INTEGRITY_CHECKED,
                          f"Integrity check ({how}): {evidence.get('title', '')} — {evidence['integrity_status']}",
                          {'ref_id': str(evidence['_id']), 'status': evidence['integrity_status'], 'how': how})


def pdf_pages(path):
    return [page.extract_text() or '' for page in PdfReader(path).pages]


def run_key_facts(db, evidence, path):
    """Key Facts for a PDF, saved on the evidence. Never raises: the upload must not fail
    because of it. A file read before (same fingerprint) is reused, not read again."""
    if evidence.get('type') != 'pdf':
        return None
    now = datetime.now(timezone.utc)
    try:
        sha256 = evidence.get('original_sha256') or file_sha256(path)
        cached = db.evidence.find_one({'extracted_from_sha256': sha256, 'extraction_status': {'$in': ['done', 'no_facts']},
                                       '_id': {'$ne': evidence['_id']}},
                                      {'key_facts': 1, 'extraction_status': 1})
        if cached:
            facts, status = cached.get('key_facts') or [], cached['extraction_status']
        else:
            reading = evidence.get('ai_reading') or {}
            ai_text = reading.get('text') if reading.get('status') == 'done' else None
            pages = pdf_pages(path)
            facts = key_facts.extract(pages, ai_text)
            has_text = any(p.strip() for p in pages) or bool(ai_text)
            status = 'done' if facts else ('no_facts' if has_text else 'no_text')
        changes = {'key_facts': facts, 'extraction_status': status, 'extracted_from_sha256': sha256,
                   'key_facts_extracted_at': now}
    except Exception as exc:  # odd PDF structure: record the failure, keep the evidence
        current_app.logger.warning('Key facts failed for evidence %s: %s', evidence['_id'], type(exc).__name__)
        changes = {'key_facts': [], 'extraction_status': 'failed', 'key_facts_extracted_at': now}
    db.evidence.update_one({'_id': evidence['_id']}, {'$set': changes})
    evidence.update(changes)
    return changes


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

    fingerprint = fingerprint_fields(path)  # from the original bytes, before any reading or AI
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
        **fingerprint,
    }
    db.evidence.insert_one(evidence)
    activity.log_activity(db, oid, activity.EVIDENCE_UPLOADED, f"Evidence uploaded: {evidence['title']}",
                          {'ref_id': str(evidence['_id']), 'title': evidence['title'], 'filename': original_name,
                           'type': extension})
    run_ai_reading(db, evidence, path, text, decision)
    run_key_facts(db, evidence, path)  # after AI reading, so a scanned PDF reuses its text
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
    integrity = {}
    # Check before a download; an audio player's follow-up range requests are not re-hashed.
    if request.headers.get('Range', 'bytes=0-').startswith('bytes=0-'):
        db = get_db()
        integrity = verify_integrity(db, evidence)
        if integrity['integrity_status'] in ('changed', 'failed'):
            log_integrity(db, evidence, 'download')
    response = send_from_directory(UPLOAD_FOLDER, evidence['stored_filename'],
                                   download_name=evidence['original_filename'])
    if integrity:
        response.headers['X-Evidence-Integrity'] = integrity['integrity_status']
    return response


@evidence_bp.route('/evidence/<evidence_id>/integrity', methods=['GET'])
def check_integrity(evidence_id):
    """Recalculate the file's fingerprint now and compare it with the original.
    A GET, so auditors (read-only) can verify too; each check is kept in the activity log."""
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    db = get_db()
    evidence = db.evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404
    verify_integrity(db, evidence)
    log_integrity(db, evidence, 'manual')
    return jsonify(integrity_json(evidence)), 200


@evidence_bp.route('/evidence/<evidence_id>/key-facts', methods=['POST'])
def extract_key_facts(evidence_id):
    """Extract Key Facts for a PDF that has none yet (for example, uploaded before this feature)."""
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    db = get_db()
    evidence = db.evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404
    if evidence.get('type') != 'pdf':
        return jsonify({'error': 'Key Facts are only extracted from PDF files'}), 400
    if evidence.get('extraction_status') in ('done', 'no_facts'):
        return jsonify({'key_facts': evidence.get('key_facts') or [], 'extraction_status': evidence['extraction_status']}), 200
    path = os.path.join(UPLOAD_FOLDER, evidence.get('stored_filename') or '')
    if not evidence.get('stored_filename') or not os.path.isfile(path):
        return jsonify({'error': 'The file for this evidence is missing'}), 404
    if evidence.get('original_sha256') and verify_integrity(db, evidence)['integrity_status'] != 'verified':
        log_integrity(db, evidence, 'key facts')
        return jsonify({'error': 'This file has changed since it was uploaded, so its facts cannot be trusted'}), 409
    run_key_facts(db, evidence, path)
    return jsonify({'key_facts': evidence['key_facts'], 'extraction_status': evidence['extraction_status']}), 200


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
    if evidence.get('meeting_id'):  # Feature 3: the source of a transcript is kept for audits
        return jsonify({'error': 'This is the original file of a meeting transcript, so it cannot be deleted'}), 409

    if evidence.get('stored_filename'):
        path = os.path.join(UPLOAD_FOLDER, evidence['stored_filename'])
        if os.path.exists(path):
            os.remove(path)
    db.evidence.delete_one({'_id': oid})
    if evidence.get('decision_id'):
        activity.log_activity(db, evidence['decision_id'], activity.EVIDENCE_DELETED,
                              f"Evidence deleted: {evidence.get('title', '')}",
                              {'ref_id': evidence_id, 'title': evidence.get('title')})
    return jsonify({'message': 'Evidence deleted', 'id': evidence_id}), 200


@evidence_bp.app_errorhandler(413)
def file_too_large(e):
    return jsonify({'error': 'File is too large (evidence: up to 10 MB, meeting recordings: up to 100 MB)'}), 413
