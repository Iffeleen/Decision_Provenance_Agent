import os
from dotenv import load_dotenv

# Load .env file from the backend directory
load_dotenv()


class Config:
    """
    Application configuration.
    All sensitive values come from environment variables.
    See .env.example for the full list of settings.
    """

    # MongoDB connection string
    MONGO_URI = os.environ.get('MONGO_URI', 'mongodb://localhost:27017/')

    # Database name inside MongoDB
    DB_NAME = os.environ.get('DB_NAME', 'decision_provenance')

    # Server port — defaults to last 4 digits of student ID 23301455
    PORT = int(os.environ.get('PORT', 1455))

    # Debug mode (set to False in production)
    DEBUG = os.environ.get('DEBUG', 'True').lower() == 'true'

    # Flask secret key: signs the login cookie, so set a long random one in .env
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-change-this-in-production')

    # Login cookie: not readable by JavaScript, not sent from other websites' forms
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'

    # Largest request Flask accepts; bigger requests get a 413. Sized for meeting recordings
    # (100 MB, plus room for the form fields). Evidence files keep their own 10 MB limit.
    MAX_CONTENT_LENGTH = 101 * 1024 * 1024
