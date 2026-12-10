"""
Make (or promote) the first admin account. Run once from backend/:
    python create_admin.py "Your Name" admin@company.com yourpassword
Admins then give other people their roles from the Admin page.
"""
import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv
from pymongo import MongoClient
from werkzeug.security import generate_password_hash

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
from app.config import Config  # noqa: E402

if len(sys.argv) != 4 or len(sys.argv[3]) < 8:
    sys.exit('Usage: python create_admin.py "Name" email password   (password: 8+ characters)')

name, email, password = sys.argv[1].strip(), sys.argv[2].strip().lower(), sys.argv[3]
users = MongoClient(Config.MONGO_URI)[Config.DB_NAME].users
users.update_one(
    {'email': email},
    {'$set': {'name': name, 'password_hash': generate_password_hash(password), 'role': 'admin'},
     '$setOnInsert': {'created_at': datetime.now(timezone.utc)}},
    upsert=True,
)
print(f'Admin ready: {email}')
