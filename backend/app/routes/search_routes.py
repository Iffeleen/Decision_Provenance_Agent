"""
Pritam — Module 2: Full Text Search.

GET /api/search?q=<text>
Searches decision records (title, description, purpose, proposed_by, status)
and meeting transcripts (collection `meetings`, linked by `decision_id`).
Results are merged per decision, so a decision that matches in several fields
or whose transcript matches appears once.

Matching is case-insensitive and partial (substring). A multi-word query matches
a record when every word appears somewhere in it; records containing the exact
phrase rank first.
"""
import re

from flask import Blueprint, jsonify, request

from ..db import get_db
from .graph_routes import serialize_doc

search_bp = Blueprint('search', __name__, url_prefix='/api')

MIN_QUERY = 2
MAX_QUERY = 100
MAX_TERMS = 8
MAX_RESULTS = 50
EXCERPT_RADIUS = 80

DECISION_FIELDS = ('title', 'description', 'purpose', 'proposed_by', 'status')
FIELD_LABELS = {'title': 'Title', 'description': 'Description', 'purpose': 'Purpose',
                'proposed_by': 'Proposed by', 'status': 'Status'}


def parse_query(raw):
    """Return (clean_query, terms, error). Collapses whitespace, caps length and word count."""
    q = ' '.join((raw or '').split())
    if not q:
        return '', [], 'Enter a keyword or phrase to search.'
    if len(q) < MIN_QUERY:
        return q, [], f'Search text must be at least {MIN_QUERY} characters.'
    if len(q) > MAX_QUERY:
        return q, [], f'Search text must be at most {MAX_QUERY} characters.'
    terms = []
    for word in q.split(' '):
        if word.lower() not in [t.lower() for t in terms]:
            terms.append(word)
    return q, terms[:MAX_TERMS], None


def build_filter(terms, fields):
    """Every term must appear (case-insensitive substring) in at least one field."""
    return {'$and': [
        {'$or': [{f: {'$regex': re.escape(t), '$options': 'i'}} for f in fields]}
        for t in terms
    ]}


def excerpt(text, query, terms):
    """Short snippet around the first hit of the phrase (or of any single word)."""
    if not isinstance(text, str) or not text:
        return None
    for needle in [query] + terms:
        m = re.search(re.escape(needle), text, re.IGNORECASE)
        if m:
            start = max(0, m.start() - EXCERPT_RADIUS)
            end = min(len(text), m.end() + EXCERPT_RADIUS)
            snippet = text[start:end].strip()
            return ('…' if start > 0 else '') + snippet + ('…' if end < len(text) else '')
    return None


def search_decisions(db, query, terms):
    docs = db.decisions.find(build_filter(terms, DECISION_FIELDS)).limit(MAX_RESULTS * 2)
    results = {}
    for d in docs:
        matches = []
        for field in DECISION_FIELDS:
            snippet = excerpt(d.get(field), query, terms)
            if snippet:
                matches.append({'field': FIELD_LABELS[field], 'excerpt': snippet})
        results[d['_id']] = {
            'decision_id': str(d['_id']),
            'title': d.get('title', '(untitled)'),
            'status': d.get('status'),
            'proposed_by': d.get('proposed_by'),
            'decision_date': serialize_doc(d).get('decision_date'),
            'matches': matches,
            'meetings': [],
            '_phrase': any(query.lower() in str(d.get(f, '')).lower() for f in DECISION_FIELDS),
        }
    return results


def search_meetings(db, query, terms, results):
    """Attach matching transcripts to their decision; return meetings with no decision."""
    orphans = []
    docs = db.meetings.find(build_filter(terms, ('title', 'transcript'))).limit(MAX_RESULTS * 2)
    for m in docs:
        item = {
            'meeting_id': str(m['_id']),
            'title': m.get('title', 'Meeting'),
            'meeting_date': serialize_doc(m).get('meeting_date'),
            'attendees': m.get('attendees', []),
            'excerpt': excerpt(m.get('transcript'), query, terms) or excerpt(m.get('title'), query, terms),
        }
        phrase = query.lower() in (str(m.get('transcript', '')) + ' ' + str(m.get('title', ''))).lower()
        did = m.get('decision_id')
        if did is not None and did not in results:
            d = db.decisions.find_one({'_id': did})
            if d is not None:
                results[did] = {
                    'decision_id': str(did), 'title': d.get('title', '(untitled)'),
                    'status': d.get('status'), 'proposed_by': d.get('proposed_by'),
                    'decision_date': serialize_doc(d).get('decision_date'),
                    'matches': [], 'meetings': [], '_phrase': False,
                }
        if did is not None and did in results:
            results[did]['meetings'].append(item)
            results[did]['_phrase'] = results[did]['_phrase'] or phrase
        else:
            item['_phrase'] = phrase
            orphans.append(item)
    return orphans


@search_bp.route('/search', methods=['GET'])
def search():
    query, terms, error = parse_query(request.args.get('q', ''))
    if error:
        return jsonify({'error': error, 'query': query}), 400

    try:
        db = get_db()
        results = search_decisions(db, query, terms)
        orphans = search_meetings(db, query, terms, results)
    except Exception:
        return jsonify({'error': 'Search failed. Please try again.'}), 500

    ranked = sorted(results.values(), key=lambda r: (not r.pop('_phrase'), r['title'].lower()))
    orphans.sort(key=lambda o: (not o.pop('_phrase'), o['title'].lower()))
    ranked = ranked[:MAX_RESULTS]
    return jsonify({
        'query': query,
        'terms': terms,
        'count': len(ranked) + len(orphans),
        'results': ranked,
        'unlinked_meetings': orphans[:MAX_RESULTS],
    }), 200
