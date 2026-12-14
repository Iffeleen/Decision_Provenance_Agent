"""
Ifreet — Auto Risk: market risk for a decision from live exchange rates.

Rates come from the European Central Bank via the free Frankfurter API.
Volatility = standard deviation of daily % changes; every assessment is saved
in `risk_assessments` with chart-ready data for the frontend.
"""
from datetime import datetime, timedelta, timezone
from statistics import pstdev

import requests
from flask import Blueprint, jsonify, request

from .. import activity
from ..db import get_db
from .graph_routes import parse_object_id, serialize_doc

risk_bp = Blueprint('risk', __name__, url_prefix='/api')

MARKET_API_URL = 'https://api.frankfurter.dev/v1'
SUPPORTED_CURRENCIES = {'USD', 'EUR', 'GBP', 'JPY', 'INR', 'CNY', 'AUD', 'CAD', 'CHF'}


def fetch_rates(base, quote, days):
    start = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
    response = requests.get(f'{MARKET_API_URL}/{start}..',
                            params={'base': base, 'symbols': quote}, timeout=10)
    response.raise_for_status()
    rates = response.json().get('rates', {})
    return [(day, values[quote]) for day, values in sorted(rates.items()) if quote in values]


def assess_risk(points):
    values = [value for _, value in points]
    daily_changes = [(values[i] - values[i - 1]) / values[i - 1] * 100
                     for i in range(1, len(values))]
    volatility = round(pstdev(daily_changes), 3)
    change = round((values[-1] - values[0]) / values[0] * 100, 2)
    level = 'low' if volatility < 0.3 else 'medium' if volatility < 0.6 else 'high'
    return volatility, change, level


@risk_bp.route('/decisions/<decision_id>/risk', methods=['POST'])
def run_risk_assessment(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err
    db = get_db()
    if db.decisions.find_one({'_id': oid}) is None:
        return jsonify({'error': 'Decision not found'}), 404

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({'error': 'Request body must be a JSON object'}), 400

    base = str(data.get('base', 'USD')).upper()
    quote = str(data.get('quote', 'EUR')).upper()
    days = data.get('days', 30)

    errors = {}
    supported = ', '.join(sorted(SUPPORTED_CURRENCIES))
    if base not in SUPPORTED_CURRENCIES:
        errors['base'] = f'Supported currencies: {supported}'
    if quote not in SUPPORTED_CURRENCIES:
        errors['quote'] = f'Supported currencies: {supported}'
    if base == quote:
        errors['quote'] = 'Quote currency must differ from base currency'
    if not isinstance(days, int) or isinstance(days, bool) or not 7 <= days <= 90:
        errors['days'] = 'Days must be a whole number from 7 to 90'
    if errors:
        return jsonify({'errors': errors}), 400

    try:
        points = fetch_rates(base, quote, days)
    except requests.RequestException:
        return jsonify({'error': 'Market data source is unavailable. Try again later'}), 502
    if len(points) < 3:
        return jsonify({'error': 'Not enough market data for this period'}), 502

    volatility, change, level = assess_risk(points)
    assessment = {
        'decision_id': oid,
        'base': base,
        'quote': quote,
        'days': days,
        'risk_level': level,
        'volatility_percent': volatility,
        'change_percent': change,
        'chart': {'labels': [day for day, _ in points], 'values': [v for _, v in points]},
        'source': 'European Central Bank rates via Frankfurter API',
        'created_at': datetime.now(timezone.utc),
    }
    db.risk_assessments.insert_one(assessment)
    activity.log_activity(db, oid, activity.RISK_ASSESSED,
                          f"Market risk assessed ({base}/{quote}, {days} days): {level} risk",
                          {'ref_id': str(assessment['_id']), 'risk_level': level,
                           'volatility_percent': volatility, 'pair': f'{base}/{quote}'})
    return jsonify(serialize_doc(assessment)), 201


@risk_bp.route('/decisions/<decision_id>/risk', methods=['GET'])
def list_risk_assessments(decision_id):
    oid, err = parse_object_id(decision_id)
    if err:
        return err
    db = get_db()
    if db.decisions.find_one({'_id': oid}) is None:
        return jsonify({'error': 'Decision not found'}), 404

    docs = db.risk_assessments.find({'decision_id': oid}).sort('created_at', -1)
    return jsonify({'decision_id': decision_id,
                    'assessments': [serialize_doc(d) for d in docs]}), 200
