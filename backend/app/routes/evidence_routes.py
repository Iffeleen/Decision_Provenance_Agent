"""
Ifreet — Feature 2: Evidence Attachments and Feature 12: Evidence -> Decision linking.

Files are saved in backend/uploads/ under a random name; MongoDB stores the
details plus `decision_id`, which is the link the graph view follows.
Evidence documents keep Pritam's fields (title, description, type, source)
so uploaded files appear as evidence nodes in the graph.
"""
import os
import re
import uuid
from datetime import datetime, timezone

from flask import Blueprint, jsonify, request, send_from_directory
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from werkzeug.utils import secure_filename

from .. import activity
from ..db import get_db
from .graph_routes import parse_object_id, serialize_doc

evidence_bp = Blueprint('evidence', __name__, url_prefix='/api')

UPLOAD_FOLDER = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'uploads'))
ALLOWED_EXTENSIONS = {'pdf', 'txt', 'png', 'jpg', 'jpeg', 'xlsx', 'csv'}
STOP_WORDS = {'that', 'this', 'with', 'from', 'have', 'will', 'their', 'they',
              'them', 'into', 'which', 'been', 'were', 'also', 'than', 'then',
              'these', 'those', 'such', 'more', 'most', 'about', 'over'}
RELEVANCE_THRESHOLD = 0.3


def get_extension(filename):
    return filename.rsplit('.', 1)[1].lower() if '.' in filename else ''


def extract_text(path, extension):
    if extension == 'txt':
        with open(path, encoding='utf-8', errors='ignore') as f:
            return f.read()
    if extension == 'pdf':
        return ' '.join(page.extract_text() or '' for page in PdfReader(path).pages)
    return None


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


@evidence_bp.route('/decisions/<decision_id>/evidence', methods=['POST'])
def upload_evidence(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err
    db = get_db()
    decision = db.decisions.find_one({'_id': oid})
    if decision is None:
        return jsonify({'error': 'Decision not found'}), 404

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

    try:
        text = extract_text(path, extension)
    except PdfReadError:
        os.remove(path)
        return jsonify({'error': 'File is not a valid PDF'}), 400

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
        'created_at': datetime.now(timezone.utc),
    }
    db.evidence.insert_one(evidence)
    activity.log_activity(db, oid, activity.EVIDENCE_UPLOADED, f"Evidence uploaded: {evidence['title']}",
                          {'ref_id': str(evidence['_id']), 'title': evidence['title'], 'filename': original_name,
                           'type': extension})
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


@evidence_bp.route('/evidence/<evidence_id>', methods=['DELETE'])
def delete_evidence(evidence_id):
    oid, err = parse_object_id(evidence_id)
    if err:
        return err
    db = get_db()
    evidence = db.evidence.find_one({'_id': oid})
    if evidence is None:
        return jsonify({'error': 'Evidence not found'}), 404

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
    return jsonify({'error': 'File is larger than 10 MB'}), 413
