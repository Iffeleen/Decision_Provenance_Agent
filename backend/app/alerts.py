"""
Sifat — Module 3: Deadline and Stakeholder Alerts.

scan(db) looks at
    tasks        not completed, deadline within ALERT_DAYS_AHEAD days or already passed
    assumptions  still being monitored, review date within the window or passed
    risks        still open, review date within the window or passed
and creates one notification per person per item per level (due soon / overdue).
The same alert is never created twice: each one has a dedupe_key.

Who is notified:
    the assigned person of a task, and a risk's owner, when the name or email
    matches a user account; and the decision's proposer (its stakeholder).

Notifications show in the dashboard. If ALERT_EMAILS=on, each person also gets
one email listing their new alerts (SMTP settings in .env).
The check runs on a schedule (APScheduler, ALERT_SCHEDULER=on), when someone
opens their notifications and the last check is older than RECHECK_MINUTES,
and when a user clicks "Check now".
"""
import logging
import os
import smtplib
from datetime import datetime, time, timedelta, timezone
from email.message import EmailMessage

logger = logging.getLogger(__name__)

RECHECK_MINUTES = 10
ASSUMPTION_MONITORED = ('active', 'validated')
_scheduler = None


def days_ahead():
    try:
        return max(0, int(os.environ.get('ALERT_DAYS_AHEAD', 3)))
    except ValueError:
        return 3


def emails_on():
    return os.environ.get('ALERT_EMAILS', 'off').lower() == 'on'


def as_utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def level_for(due, today):
    """'overdue', 'due_today' or 'due_soon' for a due date inside the window."""
    if due < today:
        return 'overdue'
    return 'due_today' if due == today else 'due_soon'


def find_user(db, who):
    """A user whose email or name matches the free-text name, or None."""
    who = (who or '').strip()
    if not who:
        return None
    if '@' in who:
        return db.users.find_one({'email': who.lower()})
    for user in db.users.find({}, {'name': 1, 'email': 1}):
        if (user.get('name') or '').strip().lower() == who.lower():
            return user
    return None


def recipients(db, decision, person=None):
    """Assigned person / owner (if they have an account) plus the decision's proposer."""
    people = []
    user = find_user(db, person)
    if user:
        people.append((user, 'assigned' if person else 'stakeholder'))
    owner_id = decision.get('created_by')
    if owner_id and not any(u['_id'] == owner_id for u, _ in people):
        owner = db.users.find_one({'_id': owner_id}, {'name': 1, 'email': 1})
        if owner:
            people.append((owner, 'stakeholder'))
    return people


def due_items(db, today, until):
    """(kind, item, decision, person, due date) for everything due by `until`."""
    end = datetime.combine(until, time.max).replace(tzinfo=timezone.utc)
    decisions = {}

    def decision_of(item):
        key = item.get('decision_id')
        if key not in decisions:
            decisions[key] = db.decisions.find_one({'_id': key}) or {}
        return decisions[key]

    for task in db.tasks.find({'status': {'$ne': 'completed'}, 'deadline': {'$lte': end}}):
        yield 'task_deadline', task, decision_of(task), task.get('assigned_to'), as_utc(task['deadline']).date()
    for item in db.assumptions.find({'status': {'$in': list(ASSUMPTION_MONITORED)}, 'review_date': {'$lte': end}}):
        yield 'assumption_review', item, decision_of(item), None, as_utc(item['review_date']).date()
    for risk in db.risks.find({'status': 'open', 'review_date': {'$lte': end}}):
        yield 'risk_review', risk, decision_of(risk), risk.get('owner'), as_utc(risk['review_date']).date()


def message_for(kind, item, decision, level, due, today):
    title = item.get('title', '')
    what = {'task_deadline': f'Task "{title}"',
            'assumption_review': f'Review of assumption "{title}"',
            'risk_review': f'Review of risk "{title}"'}[kind]
    if level == 'overdue':
        days = (today - due).days
        when = f"is overdue by {days} day{'s' if days != 1 else ''} (was due {due.isoformat()})"
    elif level == 'due_today':
        when = 'is due today'
    else:
        days = (due - today).days
        when = f"is due in {days} day{'s' if days != 1 else ''} ({due.isoformat()})"
    if kind == 'task_deadline' and item.get('assigned_to'):
        when += f", assigned to {item['assigned_to']}"
    return f"{what} {when}. Decision: {decision.get('title', 'unknown')}."


def scan(db, today=None, send_email=None):
    """Create new notifications (and send emails). Returns a short report."""
    today = today or datetime.now(timezone.utc).date()
    send_email = emails_on() if send_email is None else send_email
    now = datetime.now(timezone.utc)
    created = []

    for kind, item, decision, person, due in due_items(db, today, today + timedelta(days=days_ahead())):
        level = level_for(due, today)
        message = message_for(kind, item, decision, level, due, today)
        for user, role in recipients(db, decision, person):
            key = f"{kind}:{item['_id']}:{level}:{due.isoformat()}:{user['_id']}"
            if db.notifications.find_one({'dedupe_key': key}, {'_id': 1}):
                continue
            note = {
                'user_id': user['_id'],
                'recipient_name': user.get('name'),
                'recipient_email': user.get('email'),
                'recipient_role': role,
                'decision_id': item.get('decision_id'),
                'decision_title': decision.get('title', ''),
                'kind': kind,
                'item_id': item['_id'],
                'item_title': item.get('title', ''),
                'level': level,
                'due_date': datetime.combine(due, time()).replace(tzinfo=timezone.utc),
                'message': message,
                'dedupe_key': key,
                'read': False,
                'email': {'status': 'pending' if send_email else 'off'},
                'created_at': now,
            }
            db.notifications.insert_one(note)
            created.append(note)

    emailed = failed = 0
    if send_email and created:
        emailed, failed = send_digests(db, created)

    db.alert_runs.update_one({'_id': 'last'}, {'$set': {'at': now, 'created': len(created),
                                                        'emailed': emailed, 'email_failed': failed}}, upsert=True)
    return {'created': len(created), 'emailed': emailed, 'email_failed': failed,
            'checked_at': now.isoformat(), 'days_ahead': days_ahead()}


def send_digests(db, notes):
    """One email per person listing their new alerts. Returns (sent, failed)."""
    by_person = {}
    for note in notes:
        if note.get('recipient_email'):
            by_person.setdefault(note['recipient_email'], []).append(note)
    sent = failed = 0
    for email, items in by_person.items():
        status = {'status': 'sent', 'at': datetime.now(timezone.utc)}
        try:
            send_email(email, items)
            sent += 1
        except Exception as exc:
            logger.warning('Alert email to %s failed: %s', email, exc)
            status = {'status': 'failed', 'error': str(exc)[:200], 'at': datetime.now(timezone.utc)}
            failed += 1
        db.notifications.update_many({'_id': {'$in': [n['_id'] for n in items]}}, {'$set': {'email': status}})
    return sent, failed


def send_email(to, notes):
    host = os.environ.get('SMTP_HOST')
    if not host:
        raise RuntimeError('SMTP_HOST is not set in backend/.env')
    msg = EmailMessage()
    msg['Subject'] = f'Decision Provenance Agent: {len(notes)} deadline alert{"s" if len(notes) != 1 else ""}'
    msg['From'] = os.environ.get('MAIL_FROM') or os.environ.get('SMTP_USER', '')
    msg['To'] = to
    lines = [f"Hello {notes[0].get('recipient_name') or ''},", '', 'These items need your attention:', '']
    lines += [f"- {n['message']}" for n in notes]
    lines += ['', 'Open the Decision Provenance Agent to see the details.']
    msg.set_content('\n'.join(lines))
    with smtplib.SMTP(host, int(os.environ.get('SMTP_PORT', 587)), timeout=15) as smtp:
        smtp.starttls()
        if os.environ.get('SMTP_USER'):
            smtp.login(os.environ['SMTP_USER'], os.environ.get('SMTP_PASSWORD', ''))
        smtp.send_message(msg)


def last_run(db):
    doc = db.alert_runs.find_one({'_id': 'last'})
    return doc and as_utc(doc['at'])


def scan_if_stale(db):
    """Run a check if none ran in the last RECHECK_MINUTES (keeps alerts fresh without a scheduler)."""
    last = last_run(db)
    if last is None or datetime.now(timezone.utc) - last > timedelta(minutes=RECHECK_MINUTES):
        try:
            scan(db)
        except Exception:
            logger.exception('Alert check failed')


def scheduler_running():
    return _scheduler is not None and _scheduler.running


def start_scheduler(app):
    """Check every ALERT_CHECK_MINUTES in the background, if ALERT_SCHEDULER=on."""
    global _scheduler
    if os.environ.get('ALERT_SCHEDULER', 'off').lower() != 'on' or scheduler_running():
        return
    if app.debug and os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        return  # Flask's debug reloader starts the app twice; run the scheduler in the real one only
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except ImportError:
        logger.warning('APScheduler is not installed; alerts run only on page load and "Check now"')
        return

    from pymongo import MongoClient

    def job():
        client = MongoClient(app.config['MONGO_URI'])
        try:
            report = scan(client[app.config['DB_NAME']])
            logger.info('Scheduled alert check: %s', report)
        except Exception:
            logger.exception('Scheduled alert check failed')
        finally:
            client.close()

    minutes = max(1, int(os.environ.get('ALERT_CHECK_MINUTES', 60)))
    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.add_job(job, 'interval', minutes=minutes, next_run_time=datetime.now())
    _scheduler.start()
