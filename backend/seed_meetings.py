"""
Seed sample meeting transcripts for Full Text Search (Module 2).
Links each meeting to a seeded decision by title via `decision_id`.

Usage (from backend/):
    python seed_meetings.py          # insert if none seeded yet
    python seed_meetings.py --force  # replace previously seeded meetings
Only touches documents flagged `_seeded_meeting`; never changes other data.
"""
import os
import sys
from datetime import datetime, timezone

from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

MONGO_URI = os.environ.get('MONGO_URI', 'mongodb://localhost:27017/')
DB_NAME = os.environ.get('DB_NAME', 'decision_provenance')
FORCE = '--force' in sys.argv or '-f' in sys.argv

MEETINGS = [
    ('Adopt Cloud-Based Inventory System', 'Inventory Platform Review Meeting',
     datetime(2026, 10, 10, tzinfo=timezone.utc), ['Operations Manager', 'IT Lead', 'Finance Director'],
     "Operations Manager: The outage numbers are hard to ignore, we lost about four hours a month. "
     "Finance Director: The vendor quote cuts the maintenance contract by roughly two thirds. "
     "IT Lead: My concern is bandwidth at the smaller branches, we should run a pilot before full rollout. "
     "Operations Manager: Agreed. We will pilot CloudStock for two weeks and then decide on vendor lock-in terms."),
    ('Migrate Customer Database to PostgreSQL', 'Database Migration Planning Call',
     datetime(2026, 9, 22, tzinfo=timezone.utc), ['CTO', 'Database Engineer', 'Support Lead'],
     "CTO: MySQL 5.7 reaches end of life on October 31, so the deadline is fixed. "
     "Database Engineer: The benchmark shows PostgreSQL handling concurrent writes noticeably better. "
     "Support Lead: We need a rollback plan and a maintenance window outside business hours. "
     "CTO: Zero data loss is the priority; schema validation and a full backup precede cutover."),
    ('Implement Two-Factor Authentication for All Staff', 'Security Steering Committee',
     datetime(2026, 8, 5, tzinfo=timezone.utc), ['Security Officer', 'HR Manager', 'IT Lead'],
     "Security Officer: Phishing incidents are up this year and two-factor authentication would have blocked most. "
     "HR Manager: Some staff do not have a company smartphone, so we need hardware tokens as an alternative. "
     "IT Lead: Authenticator app rollout can start with the finance team. "
     "Security Officer: ISO 27001 auditors will expect MFA on every account by year end."),
]


def run():
    client = MongoClient(MONGO_URI)
    db = client[DB_NAME]
    existing = db.meetings.count_documents({'_seeded_meeting': True})
    if existing and not FORCE:
        print(f'{existing} seeded meetings already exist. Use --force to replace.')
        return
    if existing:
        db.meetings.delete_many({'_seeded_meeting': True})
    now = datetime.now(timezone.utc)
    added = 0
    for dec_title, title, when, attendees, transcript in MEETINGS:
        d = db.decisions.find_one({'title': dec_title})
        if d is None:
            print(f'Skipped "{title}": decision "{dec_title}" not found (run seed.py first).')
            continue
        db.meetings.insert_one({'decision_id': d['_id'], 'title': title, 'meeting_date': when,
                                'attendees': attendees, 'transcript': transcript,
                                'created_at': now, '_seeded_meeting': True})
        added += 1
    print(f'Inserted {added} meeting transcripts.')
    client.close()


if __name__ == '__main__':
    run()
