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

    # Flask secret key (not critical for this API, but good practice)
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-change-this-in-production')

    # Largest upload Flask accepts (evidence files); bigger requests get a 413
    MAX_CONTENT_LENGTH = 10 * 1024 * 1024
