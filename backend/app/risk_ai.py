import json
import os

from google import genai

SEVERITIES = ('low', 'medium', 'high')
MAX_SUGGESTIONS = 5

RISK_SCHEMA = {
    'type': 'object',
    'properties': {
        'risks': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'text': {'type': 'string'},
                    'severity': {'type': 'string', 'enum': list(SEVERITIES)},
                },
                'required': ['text', 'severity'],
            },
        },
    },
    'required': ['risks'],
}


class RiskSuggestionError(Exception):
    """Gemini could not give usable suggestions (no key, network, quota, bad reply)."""


def build_prompt(decision):
    return (
        'You help a business team think about what could go wrong before they approve a decision.\n'
        f'List 3 to {MAX_SUGGESTIONS} specific risks for the decision below. '
        'Write each risk as one sentence and rate it low, medium or high severity.\n\n'
        f"Title: {decision.get('title', '')}\n"
        f"Description: {decision.get('description', '')}\n"
        f"Purpose: {decision.get('purpose', '')}\n"
        f"Importance: {decision.get('importance', 'not set')}\n"
    )


def clean_suggestions(raw_text):
    try:
        risks = json.loads(raw_text).get('risks', [])
    except (json.JSONDecodeError, AttributeError) as exc:
        raise RiskSuggestionError('AI reply was not valid JSON') from exc

    notes = []
    for risk in risks if isinstance(risks, list) else []:
        if not isinstance(risk, dict):
            continue
        text = str(risk.get('text', '')).strip()[:300]
        severity = str(risk.get('severity', '')).lower()
        if len(text) >= 5 and severity in SEVERITIES:
            notes.append({'text': text, 'severity': severity, 'source': 'ai'})

    if not notes:
        raise RiskSuggestionError('AI reply had no usable risks')
    return notes[:MAX_SUGGESTIONS]


def suggest_risks(decision):
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        raise RiskSuggestionError('GEMINI_API_KEY is not set in backend/.env')

    client = genai.Client(api_key=api_key, http_options={'timeout': 20000})  # milliseconds
    try:
        response = client.models.generate_content(
            model=os.environ.get('GEMINI_MODEL', 'gemini-3.5-flash'),
            contents=build_prompt(decision),
            config={'response_mime_type': 'application/json', 'response_json_schema': RISK_SCHEMA},
        )
    except Exception as exc:  # any failure of the outside service: network, quota, bad key, bad model
        raise RiskSuggestionError(f'Gemini request failed: {exc}') from exc

    return clean_suggestions(response.text or '')