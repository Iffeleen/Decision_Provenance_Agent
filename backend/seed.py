"""
Seed script — Decision Provenance Agent
Inserts realistic sample decisions, evidence, and assumptions into MongoDB.

Usage:
    python seed.py          # Insert if not already seeded
    python seed.py --force  # Clear previous seed data and re-insert
"""
import os
import sys
from datetime import datetime, timezone

from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))

MONGO_URI = os.environ.get('MONGO_URI', 'mongodb://localhost:27017/')
DB_NAME   = os.environ.get('DB_NAME', 'decision_provenance')

FORCE = '--force' in sys.argv or '-f' in sys.argv


def run_seed():
    print(f"Connecting to MongoDB ...")
    client = MongoClient(MONGO_URI)
    db = client[DB_NAME]

    # --- Duplicate guard ---
    existing = db.decisions.count_documents({'_seeded': True})
    if existing > 0 and not FORCE:
        print(f"Seed data already exists ({existing} seeded decisions).")
        print("Run with --force to clear and re-seed:  python seed.py --force")
        client.close()
        return

    if FORCE and existing > 0:
        db.decisions.delete_many({'_seeded': True})
        db.evidence.delete_many({'_seeded': True})
        db.assumptions.delete_many({'_seeded': True})
        print("Cleared previous seed data.")

    now = datetime.now(timezone.utc)

    # ==================================================================
    # Decision 1 — Adopt Cloud-Based Inventory System
    # ==================================================================
    d1_id = ObjectId()
    d1 = {
        '_id': d1_id,
        'title': 'Adopt Cloud-Based Inventory System',
        'description': (
            'Replace the current on-premise inventory management system '
            'with a cloud-hosted SaaS solution to improve scalability, '
            'reduce maintenance overhead, and enable remote branch access.'
        ),
        'purpose': (
            'The existing system suffers from frequent outages (avg 4 h/month) '
            'and a $3,500/month maintenance contract. A cloud migration cuts '
            'costs by over 65% and provides automatic updates.'
        ),
        'proposed_by': 'Operations Manager',
        'decision_date': datetime(2026, 10, 15, tzinfo=timezone.utc),
        'status': 'approved',
        'created_at': now,
        'updated_at': now,
        '_seeded': True,
    }

    ev1 = [
        {
            '_id': ObjectId(),
            'decision_id': d1_id,
            'title': 'Inventory Error Report Q3 2026',
            'description': (
                'Quarterly audit revealed 234 inventory discrepancies, causing '
                '$45,000 in direct losses and 12 formal customer complaints.'
            ),
            'type': 'report',
            'source': 'Internal Audit Department',
            'created_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d1_id,
            'title': 'Cloud Service Cost Comparison 2026',
            'description': (
                'Side-by-side comparison of three vendors: CloudStock ($1,200/mo), '
                'InventoryPro ($1,800/mo), StockMaster ($2,100/mo). '
                'CloudStock has the best price-to-feature ratio vs current $3,500/mo.'
            ),
            'type': 'analysis',
            'source': 'IT Department',
            'created_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d1_id,
            'title': 'Staff Pilot Test Results — CloudStock (2 weeks)',
            'description': (
                '10 warehouse staff trialled CloudStock for two weeks. '
                '8 of 10 rated it easier than the current system; '
                'average task time dropped by 22%.'
            ),
            'type': 'pilot_study',
            'source': 'HR Department',
            'created_at': now,
            '_seeded': True,
        },
    ]

    as1 = [
        {
            '_id': ObjectId(),
            'decision_id': d1_id,
            'title': 'Internet Connectivity Will Remain Reliable at All Sites',
            'description': (
                'All warehouse locations must maintain stable broadband with '
                'at least 99.5% uptime. The cloud system is unusable without it.'
            ),
            'status': 'active',
            'review_date': datetime(2027, 1, 15, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d1_id,
            'title': 'Staff Can Become Productive Within a 2-Week Onboarding',
            'description': (
                'Based on the pilot results, we expect all warehouse staff '
                'to reach full productivity on the new system within two weeks '
                'of classroom and on-the-job training.'
            ),
            'status': 'active',
            'review_date': datetime(2026, 12, 15, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d1_id,
            'title': 'CloudStock Will Honor Its 99.9% Uptime SLA',
            'description': (
                'The contract includes financial penalties for SLA breaches. '
                'We assume these incentives are sufficient to guarantee service reliability.'
            ),
            'status': 'active',
            'review_date': datetime(2027, 4, 1, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
    ]

    # ==================================================================
    # Decision 2 — Migrate Customer Database to PostgreSQL
    # ==================================================================
    d2_id = ObjectId()
    d2 = {
        '_id': d2_id,
        'title': 'Migrate Customer Database to PostgreSQL',
        'description': (
            'Move the customer records database from the legacy MySQL 5.7 '
            'instance to a managed PostgreSQL 15 database on AWS RDS.'
        ),
        'purpose': (
            'MySQL 5.7 reaches end-of-life October 2026 with no further '
            'security patches. PostgreSQL also offers better JSON support '
            'needed for the upcoming analytics module.'
        ),
        'proposed_by': 'CTO',
        'decision_date': datetime(2026, 9, 1, tzinfo=timezone.utc),
        'status': 'in_progress',
        'created_at': now,
        'updated_at': now,
        '_seeded': True,
    }

    ev2 = [
        {
            '_id': ObjectId(),
            'decision_id': d2_id,
            'title': 'MySQL 5.7 End-of-Life Official Notice',
            'description': (
                'Oracle announced that MySQL 5.7 extended support ends '
                'October 31, 2026. No security patches will be issued after '
                'that date, creating a critical compliance risk.'
            ),
            'type': 'official_notice',
            'source': 'Oracle Corporation',
            'created_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d2_id,
            'title': 'PostgreSQL vs MySQL Internal Benchmark',
            'description': (
                'Engineering ran standard TPC-H workloads. PostgreSQL 15 '
                'executed our complex reporting queries 40% faster than '
                'MySQL 5.7 on equivalent AWS RDS instance types.'
            ),
            'type': 'benchmark',
            'source': 'Engineering Team',
            'created_at': now,
            '_seeded': True,
        },
    ]

    as2 = [
        {
            '_id': ObjectId(),
            'decision_id': d2_id,
            'title': 'Full Migration Will Complete Before MySQL EOL (Oct 31, 2026)',
            'description': (
                'The migration plan includes schema conversion, data transfer, '
                'integration testing, and production cutover — all within 8 weeks.'
            ),
            'status': 'active',
            'review_date': datetime(2026, 10, 1, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d2_id,
            'title': 'Zero Customer Data Loss During Migration',
            'description': (
                'AWS DMS will replicate data with change-data-capture enabled. '
                'A full checksum comparison will run before cutover to verify '
                'data integrity across both databases.'
            ),
            'status': 'active',
            'review_date': datetime(2026, 9, 15, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
    ]

    # ==================================================================
    # Decision 3 — Implement Two-Factor Authentication for All Staff
    # ==================================================================
    d3_id = ObjectId()
    d3 = {
        '_id': d3_id,
        'title': 'Implement Two-Factor Authentication for All Staff',
        'description': (
            'Require all employees to use two-factor authentication (2FA) '
            'for every company system login, using an authenticator app '
            '(Google Authenticator or Microsoft Authenticator).'
        ),
        'purpose': (
            'Three phishing-related account compromises in 2026 caused '
            '$28,000 in remediation costs. 2FA would have blocked all three. '
            'It is also mandatory for the upcoming ISO 27001 certification.'
        ),
        'proposed_by': 'Information Security Officer',
        'decision_date': datetime(2026, 8, 20, tzinfo=timezone.utc),
        'status': 'approved',
        'created_at': now,
        'updated_at': now,
        '_seeded': True,
    }

    ev3 = [
        {
            '_id': ObjectId(),
            'decision_id': d3_id,
            'title': 'Security Incident Report Jan–Jul 2026',
            'description': (
                'Three phishing attacks between January and July 2026 gave '
                'attackers access to HR and Finance systems. Remediation cost: $28,000. '
                'All three incidents involved stolen single-factor passwords.'
            ),
            'type': 'incident_report',
            'source': 'Information Security Team',
            'created_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d3_id,
            'title': 'ISO 27001:2022 — MFA Requirement',
            'description': (
                'Control A.8.5 of ISO 27001:2022 explicitly requires '
                'multi-factor authentication for all privileged and remote '
                'access, which applies to our planned certification scope.'
            ),
            'type': 'compliance_requirement',
            'source': 'ISO 27001:2022 Standard',
            'created_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d3_id,
            'title': 'CISA: 2FA Reduces Account Takeovers by 99.9%',
            'description': (
                'CISA published research showing organizations that enforce '
                'mandatory MFA experience 99.9% fewer credential-based '
                'account takeover incidents.'
            ),
            'type': 'research',
            'source': 'Cybersecurity & Infrastructure Security Agency (CISA)',
            'created_at': now,
            '_seeded': True,
        },
    ]

    as3 = [
        {
            '_id': ObjectId(),
            'decision_id': d3_id,
            'title': 'All Staff Have Access to a Compatible Smartphone',
            'description': (
                'We assume all employees can install an authenticator app. '
                'Staff without smartphones will receive a hardware TOTP token '
                'as an alternative at company expense.'
            ),
            'status': 'active',
            'review_date': datetime(2026, 10, 1, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
        {
            '_id': ObjectId(),
            'decision_id': d3_id,
            'title': 'Authentication Provider Will Maintain 99.9% Uptime',
            'description': (
                'The chosen 2FA provider must maintain high availability. '
                'Single-use backup codes stored in a password manager will '
                'be the fallback if the provider is unreachable.'
            ),
            'status': 'active',
            'review_date': datetime(2027, 1, 1, tzinfo=timezone.utc),
            'created_at': now,
            'updated_at': now,
            '_seeded': True,
        },
    ]

    # --- Insert all documents ---
    all_decisions  = [d1, d2, d3]
    all_evidence   = ev1 + ev2 + ev3
    all_assumptions = as1 + as2 + as3

    db.decisions.insert_many(all_decisions)
    print(f"Inserted {len(all_decisions)} decisions.")

    db.evidence.insert_many(all_evidence)
    print(f"Inserted {len(all_evidence)} evidence items.")

    db.assumptions.insert_many(all_assumptions)
    print(f"Inserted {len(all_assumptions)} assumptions.")

    # --- Create indexes so graph queries stay fast as data grows ---
    db.evidence.create_index('decision_id')
    db.assumptions.create_index('decision_id')
    print("Indexes ensured on evidence.decision_id and assumptions.decision_id.")

    # --- Print summary and IDs for use in Postman / testing ---
    print("\n" + "=" * 55)
    print("  Seed complete! Database summary:")
    print("=" * 55)
    print(f"  Decisions:   {db.decisions.count_documents({})}")
    print(f"  Evidence:    {db.evidence.count_documents({})}")
    print(f"  Assumptions: {db.assumptions.count_documents({})}")
    print("\n  Decision IDs for API testing:")
    for d in db.decisions.find({}, {'title': 1}):
        print(f"    {d['_id']}  →  {d['title']}")
    print("=" * 55)

    client.close()


if __name__ == '__main__':
    run_seed()
