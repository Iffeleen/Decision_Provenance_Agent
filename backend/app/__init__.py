import os

from flask import Flask, jsonify, redirect, request, send_from_directory
from flask_cors import CORS

from .config import Config
from .routes.risk_notes_routes import risk_notes_bp


def create_app():
    """
    Application factory.
    Creates and configures the Flask app, registers blueprints,
    and wires up the database teardown.
    """
    app = Flask(__name__)
    app.config.from_object(Config)

    # Allow the frontend (file:// or different port) to call the API
    CORS(app)

    # Close MongoDB connection after each request
    from .db import close_db
    app.teardown_appcontext(close_db)

    # Register graph API blueprint (all routes prefixed with /api)
    from .routes.graph_routes import graph_bp
    app.register_blueprint(graph_bp)

    # Ifreet: decision intake, evidence attachments, auto risk
    from .routes.decision_routes import decision_bp
    from .routes.evidence_routes import evidence_bp
    from .routes.risk_routes import risk_bp
    app.register_blueprint(decision_bp)
    app.register_blueprint(evidence_bp)
    app.register_blueprint(risk_bp)
    app.register_blueprint(risk_notes_bp)
    
    # Eshika: assumption capture
    from .routes.assumption_routes import assumption_bp
    app.register_blueprint(assumption_bp)

    # Sifat: task management
    from .routes.task_routes import task_bp
    app.register_blueprint(task_bp)

    # Eshika: role-based access (login, roles) and approval chain
    from .routes.auth_routes import auth_bp
    from .routes.approval_routes import approval_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(approval_bp)

    # Pritam: full text search
    from .routes.search_routes import search_bp
    app.register_blueprint(search_bp)

    # Pritam: "Why Did We Do This?" query and decision history timeline
    from .routes.provenance_routes import provenance_bp
    app.register_blueprint(provenance_bp)

    # Pritam: outcome tracking (results of implemented decisions vs expectations)
    from .routes.outcome_routes import outcome_bp
    app.register_blueprint(outcome_bp)

    # Ifreet: meeting transcripts (audio with Whisper, or written)
    from .routes.meeting_routes import meeting_bp
    app.register_blueprint(meeting_bp)

    # Ifreet: evidence-grounded AI risk notes and pre-mortem
    from .routes.risk_analysis_routes import risk_analysis_bp
    app.register_blueprint(risk_analysis_bp)
    # Sifat: decision review, alerts, follow-up activity log
    from .routes.review_routes import review_bp
    from .routes.alert_routes import alert_bp
    from .routes.followup_routes import followup_bp
    app.register_blueprint(review_bp)
    app.register_blueprint(alert_bp)
    app.register_blueprint(followup_bp)
    from .alerts import start_scheduler
    start_scheduler(app)

    from .auth import current_user
    open_paths = ('/login', '/api/health', '/api/auth/login', '/api/auth/register', '/api/auth/logout')

    @app.before_request
    def require_login():
        """Eshika RBAC: every page and API call needs a login, and auditors can only read."""
        if request.path in open_paths or request.path.startswith('/assets/') or request.method == 'OPTIONS':
            return None
        user = current_user()
        if user is None:
            if request.path.startswith('/api'):
                return jsonify({'error': 'Please log in first'}), 401
            return redirect('/login')
        if user['role'] == 'auditor' and request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            return jsonify({'error': 'Auditors can only view records'}), 403
        return None

    # Serve the frontend from the root URL so http://127.0.0.1:1455/ shows the UI
    frontend_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), '..', '..', 'frontend')
    )

    @app.route('/')
    def serve_homepage():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'API is running. Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'index.html')

    @app.route('/graph')
    def serve_graph():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'graph.html')

    @app.route('/intake')
    def serve_intake():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'intake.html')

    @app.route('/login')
    def serve_login():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'login.html')
    @app.route('/assumptions')
    def serve_assumptions():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'assumptions.html')

    @app.route('/tasks')
    def serve_tasks():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'tasks.html')

    @app.route('/approvals')
    def serve_approvals():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'approvals.html')

    @app.route('/search')
    def serve_search():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'search.html')

    @app.route('/why')
    def serve_why():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'why.html')

    @app.route('/timeline')
    def serve_timeline():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'timeline.html')

    @app.route('/outcome')
    def serve_outcome():
        if not os.path.isdir(frontend_dir):
            return jsonify({'message': 'Frontend directory not found.'}), 200
        return send_from_directory(frontend_dir, 'outcome.html')

    @app.route('/meetings')
    def serve_meetings():
        return send_from_directory(frontend_dir, 'meetings.html')

    # Shared design system (CSS, JS, font) used by every page, including the login page
    @app.route('/assets/<path:filename>')
    def serve_assets(filename):
        return send_from_directory(os.path.join(frontend_dir, 'assets'), filename)

    # Sifat: pages for review and monitoring, alerts, follow-up log
    # UI redesign: all decisions as cards, and one decision with everything about it
    for path, page in (('/review', 'review.html'), ('/alerts', 'alerts.html'),
                       ('/followup', 'followup.html'),
                       ('/decisions', 'decisions.html'), ('/decision', 'decision.html')):
        app.add_url_rule(path, f'serve_{page.split(".")[0].replace("-", "_")}',
                         lambda page=page: send_from_directory(frontend_dir, page))

    @app.route('/admin')
    def serve_admin():
        if current_user()['role'] != 'admin':  # require_login already made sure someone is logged in
            return redirect('/')
        return send_from_directory(frontend_dir, 'admin.html')

    return app
