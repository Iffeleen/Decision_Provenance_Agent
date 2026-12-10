"""
Eshika — Module 2 extra: Role-Based Access.
Register, log in, log out, "who am I", and admin role management.
"""
import re
from datetime import datetime, timezone

from flask import Blueprint, g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from ..auth import ROLES, login_required, roles_required
from ..db import get_db
from .graph_routes import parse_object_id

auth_bp = Blueprint('auth', __name__, url_prefix='/api')

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def public_user(user):
    """Only the safe fields; the password hash never leaves the server."""
    return {'_id': str(user['_id']), 'name': user['name'], 'email': user['email'], 'role': user['role']}


@auth_bp.route('/auth/register', methods=['POST'])
def register():
    data = request.get_json(silent=True) or {}
    name = (data.get('name') or '').strip()
    email = (data.get('email') or '').strip().lower()
    password = data.get('password') or ''

    if not 2 <= len(name) <= 100:
        return jsonify({'error': 'Name must be 2 to 100 characters'}), 400
    if not EMAIL_RE.match(email):
        return jsonify({'error': 'Enter a valid email'}), 400
    if len(password) < 8:
        return jsonify({'error': 'Password must be at least 8 characters'}), 400

    db = get_db()
    if db.users.find_one({'email': email}):
        return jsonify({'error': 'An account with this email already exists'}), 409

    # Everyone starts as a proposer; only an admin can give another role.
    user = {'name': name, 'email': email, 'password_hash': generate_password_hash(password),
            'role': 'proposer', 'created_at': datetime.now(timezone.utc)}
    db.users.insert_one(user)
    session.clear()
    session['user_id'] = str(user['_id'])
    return jsonify(public_user(user)), 201


@auth_bp.route('/auth/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    email = (data.get('email') or '').strip().lower()
    user = get_db().users.find_one({'email': email})
    # Same message for a wrong email and a wrong password, so nobody can guess which emails exist.
    if user is None or not check_password_hash(user['password_hash'], data.get('password') or ''):
        return jsonify({'error': 'Wrong email or password'}), 401
    session.clear()
    session['user_id'] = str(user['_id'])
    return jsonify(public_user(user)), 200


@auth_bp.route('/auth/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'message': 'Logged out'}), 200


@auth_bp.route('/auth/me', methods=['GET'])
@login_required
def me():
    return jsonify(public_user(g.user)), 200


@auth_bp.route('/users/approvers', methods=['GET'])
@login_required
def list_approvers():
    """Names of everyone with the approver role, for the 'assign approvers' list."""
    docs = get_db().users.find({'role': 'approver'}, {'name': 1}).sort('name', 1)
    return jsonify({'approvers': [{'_id': str(u['_id']), 'name': u['name']} for u in docs]}), 200


@auth_bp.route('/users', methods=['GET'])
@roles_required('admin')
def list_users():
    users = [public_user(u) for u in get_db().users.find({}, {'password_hash': 0}).sort('name', 1)]
    return jsonify({'users': users}), 200


@auth_bp.route('/users/<user_id>/role', methods=['PATCH'])
@roles_required('admin')
def change_role(user_id):
    oid, error = parse_object_id(user_id)
    if error:
        return error
    role = (request.get_json(silent=True) or {}).get('role')
    if role not in ROLES:
        return jsonify({'error': f'role must be one of: {", ".join(ROLES)}'}), 400
    if oid == g.user['_id']:
        return jsonify({'error': 'You cannot change your own role'}), 400  # stops the last admin locking everyone out

    db = get_db()
    result = db.users.update_one({'_id': oid}, {'$set': {'role': role}})
    if result.matched_count == 0:
        return jsonify({'error': 'User not found'}), 404
    return jsonify(public_user(db.users.find_one({'_id': oid}))), 200
