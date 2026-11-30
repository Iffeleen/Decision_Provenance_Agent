import os

from flask import Flask, jsonify, send_from_directory
from flask_cors import CORS

from .config import Config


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

    return app
