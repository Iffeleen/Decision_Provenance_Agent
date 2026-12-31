from datetime import datetime

from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, jsonify

from ..db import get_db

graph_bp = Blueprint('graph', __name__, url_prefix='/api')


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def ids_to_str(value):
    """ObjectIds inside lists and sub-documents, e.g. approval_steps[].approver_id, are not JSON either."""
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, list):
        return [ids_to_str(v) for v in value]
    if isinstance(value, dict):
        return {k: ids_to_str(v) for k, v in value.items()}
    return value


def serialize_doc(doc):
    """
    Convert a MongoDB document to a plain dict that Flask can serialize
    to JSON. Converts ObjectId → str and datetime → ISO-8601 string.
    """
    if doc is None:
        return None
    result = {}
    for key, value in doc.items():
        if key == '_seeded':          # hide internal seed flag
            continue
        if isinstance(value, datetime):
            result[key] = value.isoformat()
        else:
            result[key] = ids_to_str(value)
    return result


def parse_object_id(raw_id):
    """
    Try to convert a string to a MongoDB ObjectId.
    Returns (oid, error_response) — one of them will be None.
    """
    try:
        return ObjectId(raw_id), None
    except (InvalidId, TypeError):
        return None, (
            jsonify({'error': 'Invalid ID format. Expected a 24-character hex string.'}),
            400
        )


# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

@graph_bp.route('/health', methods=['GET'])
def health_check():
    """
    GET /api/health
    Returns API status and verifies the MongoDB connection is alive.
    """
    try:
        db = get_db()
        db.command('ping')           # lightweight connectivity check
        return jsonify({
            'status': 'ok',
            'message': 'Decision Provenance Agent API is running',
            'database': 'connected'
        }), 200
    except Exception:
        return jsonify({
            'status': 'error',
            'message': 'API is running but cannot reach the database',
            'database': 'disconnected'
        }), 500


@graph_bp.route('/decisions', methods=['GET'])
def list_decisions():
    """
    GET /api/decisions
    Returns a summary list of all decisions (no evidence/assumptions).
    Used by the frontend sidebar to populate the decision picker.
    """
    try:
        db = get_db()
        cursor = db.decisions.find(
            {},
            {
                'title': 1, 'description': 1, 'status': 1,
                'decision_date': 1, 'proposed_by': 1, 'created_at': 1
            }
        ).sort('created_at', -1)

        decisions = [serialize_doc(d) for d in cursor]
        return jsonify({'count': len(decisions), 'decisions': decisions}), 200

    except Exception:
        return jsonify({'error': 'Failed to retrieve decisions'}), 500


@graph_bp.route('/decisions/<decision_id>', methods=['GET'])
def get_decision(decision_id):
    """
    GET /api/decisions/<decision_id>
    Returns the full record of a single decision.
    """
    oid, err = parse_object_id(decision_id)
    if err:
        return err

    try:
        db = get_db()
        decision = db.decisions.find_one({'_id': oid})
        if decision is None:
            return jsonify({'error': 'Decision not found'}), 404
        return jsonify(serialize_doc(decision)), 200

    except Exception:
        return jsonify({'error': 'Failed to retrieve decision'}), 500


@graph_bp.route('/decisions/<decision_id>/graph', methods=['GET'])
def get_decision_graph(decision_id):
    """
    GET /api/decisions/<decision_id>/graph

    Builds a graph representation of a decision with all connected
    evidence and assumptions.

    Response shape:
    {
      "decision": { ...full decision fields... },
      "nodes": [
        { "id": "...", "type": "decision"|"evidence"|"assumption",
          "label": "...", "data": { ...full fields... } }
      ],
      "edges": [
        { "source": "decision-id", "target": "evidence-id",
          "relationship": "supported_by"|"depends_on" }
      ]
    }
    """
    oid, err = parse_object_id(decision_id)
    if err:
        return err

    try:
        db = get_db()

        # 1. Fetch the decision itself
        decision = db.decisions.find_one({'_id': oid})
        if decision is None:
            return jsonify({'error': 'Decision not found'}), 404

        # 2. Fetch all evidence linked to this decision
        evidence_items = list(db.evidence.find({'decision_id': oid}))

        # 3. Fetch all assumptions linked to this decision
        assumption_items = list(db.assumptions.find({'decision_id': oid}))

        # 4. Build node list
        decision_node_id = str(decision['_id'])
        nodes = []
        edges = []

        # Central decision node
        nodes.append({
            'id': decision_node_id,
            'type': 'decision',
            'label': decision['title'],
            'data': serialize_doc(decision)
        })

        # Evidence nodes + edges from decision → evidence
        for ev in evidence_items:
            ev_id = str(ev['_id'])
            nodes.append({
                'id': ev_id,
                'type': 'evidence',
                'label': ev['title'],
                'data': serialize_doc(ev)
            })
            edges.append({
                'source': decision_node_id,
                'target': ev_id,
                'relationship': 'supported_by'
            })

        # Assumption nodes + edges from decision → assumption
        for assumption in assumption_items:
            assump_id = str(assumption['_id'])
            nodes.append({
                'id': assump_id,
                'type': 'assumption',
                'label': assumption['title'],
                'data': serialize_doc(assumption)
            })
            edges.append({
                'source': decision_node_id,
                'target': assump_id,
                'relationship': 'depends_on'
            })

        return jsonify({
            'decision': serialize_doc(decision),
            'nodes': nodes,
            'edges': edges
        }), 200

    except Exception:
        return jsonify({'error': 'Failed to build decision graph'}), 500


# ---------------------------------------------------------------------------
# Generic error handlers
# ---------------------------------------------------------------------------

@graph_bp.app_errorhandler(404)
def not_found(e):
    return jsonify({'error': 'Endpoint not found'}), 404


@graph_bp.app_errorhandler(405)
def method_not_allowed(e):
    return jsonify({'error': 'Method not allowed'}), 405
