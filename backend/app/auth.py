"""
Eshika — Module 2 extra: Role-Based Access.
Who is logged in, and which roles may use a route.
The logged-in user's id lives in Flask's signed session cookie, so the
browser cannot fake it (it is signed with SECRET_KEY from .env).
"""
from functools import wraps

from bson import ObjectId
from flask import g, jsonify, session

from .db import get_db

ROLES = ('proposer', 'approver', 'auditor', 'admin')


def current_user():
    """The logged-in user from the database (without the password), or None."""
    user_id = session.get('user_id')
    if not user_id:
        return None
    return get_db().users.find_one({'_id': ObjectId(user_id)}, {'password_hash': 0})


def roles_required(*roles):
    """Route decorator: must be logged in, and (if roles are given) have one of them."""
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            g.user = current_user()
            if g.user is None:
                return jsonify({'error': 'Please log in first'}), 401
            if roles and g.user['role'] not in roles:
                return jsonify({'error': f"Your role ({g.user['role']}) is not allowed to do this"}), 403
            return view(*args, **kwargs)
        return wrapper
    return decorator


login_required = roles_required()  # any role, just logged in
