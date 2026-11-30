"""
Entry point for the Decision Provenance Agent backend.

Run from the backend/ directory:
    python run.py
"""
import os

from dotenv import load_dotenv

# Load .env from the same directory as this file (backend/)
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

from app import create_app
from app.config import Config

app = create_app()

if __name__ == '__main__':
    print("=" * 55)
    print("  Decision Provenance Agent — Backend API")
    print("=" * 55)
    print(f"  Frontend UI : http://127.0.0.1:{Config.PORT}/")
    print(f"  API root    : http://127.0.0.1:{Config.PORT}/api")
    print(f"  Health      : http://127.0.0.1:{Config.PORT}/api/health")
    print(f"  Debug mode  : {Config.DEBUG}")
    print("=" * 55)
    app.run(
        host='127.0.0.1',
        port=Config.PORT,
        debug=Config.DEBUG
    )
