"""
Ifreet — Feature 2 extra: Key Facts from PDF evidence.

Finds money amounts, dates, durations, percentages and payment terms with pattern
matching (English and Bengali). No AI call: the text comes from the PDF itself, or
from the AI reading already saved for a scanned PDF, so nothing is read twice and
text inside a document can never steer an AI.

Every fact keeps the exact words found in the file, its page number and the sentence
around it. Anything unclear is marked needs_review instead of being guessed.
"""
import re

D = '[0-9০-৯]'  # English and Bengali digits
NUM = rf'{D}{{1,3}}(?:,{D}{{2,3}})+(?:\.{D}+)?|{D}+(?:\.{D}+)?'
SCALE = r'(?:\s?(?:lakh|lac|crore|million|billion|thousand|mn|bn|k|m|লাখ|কোটি|হাজার)(?!\w))?'
CURRENCY_BEFORE = r'(?:BDT|Tk\.?|Taka|USD|US\$|EUR|GBP|INR|\$|€|£|৳|₹)'
CURRENCY_AFTER = r'(?:BDT|Taka|USD|EUR|GBP|INR|dollars?|euros?|pounds?|টাকা)'
MONTHS = (r'january|february|march|april|may|june|july|august|september|october|november|december|'
          r'jan|feb|mar|apr|jun|jul|aug|sept|sep|oct|nov|dec')
BN_MONTHS = 'জানুয়ারি|ফেব্রুয়ারি|মার্চ|এপ্রিল|মে|জুন|জুলাই|আগস্ট|সেপ্টেম্বর|অক্টোবর|নভেম্বর|ডিসেম্বর'
WORD_NUMBERS = r'one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|eighteen|twenty-four|thirty|sixty|ninety'
UNITS = r'days?|weeks?|months?|years?'

# Checked in this order; a later match that overlaps an earlier one is dropped,
# so "30% advance" is one payment term, not also a percentage.
PATTERNS = [
    ('payment_terms', rf'\bnet\s?{D}{{1,3}}\b'
                      rf'|\b(?:payable|due|paid|to be paid)\s+within\s+{D}+\s+(?:{UNITS})\b'
                      rf'|(?:{NUM})\s?%\s+(?:advance|upfront|up-front|(?:on|upon|after)\s+(?:signing|delivery|completion))'
                      rf'|\bin\s+(?:{D}+|{WORD_NUMBERS})\s+(?:equal\s+)?(?:monthly\s+|quarterly\s+)?(?:instal?lments|payments)\b'
                      r'|\b(?:monthly|quarterly|annual|yearly)\s+(?:payments?|instal?lments)\b'),
    ('money', rf'{CURRENCY_BEFORE}\s?(?:{NUM}){SCALE}|(?<![\w.])(?:{NUM}){SCALE}\s?{CURRENCY_AFTER}(?!\w)'),
    ('date', rf'\b{D}{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{MONTHS})\.?,?\s+{D}{{4}}\b'
             rf'|\b(?:{MONTHS})\.?\s+{D}{{1,2}}(?:st|nd|rd|th)?,?\s+{D}{{4}}\b'
             r'|\b\d{4}-\d{2}-\d{2}\b'
             r'|\b\d{1,2}[/.]\d{1,2}[/.](?:\d{4}|\d{2})\b'
             rf'|{D}{{1,2}}\s+(?:{BN_MONTHS})\s*,?\s+{D}{{4}}'),
    ('duration', rf'\b(?:{D}+|{WORD_NUMBERS})[\s-](?:calendar\s+|working\s+|business\s+)?(?:{UNITS})\b'
                 rf'|{D}+\s*(?:দিন|সপ্তাহ|মাস|বছর)'),
    ('percentage', rf'(?:{NUM})\s?(?:%|percent\b|per cent\b|শতাংশ)'),
]
COMPILED = [(category, re.compile(pattern, re.IGNORECASE)) for category, pattern in PATTERNS]

# The keyword nearest before a fact (in the same sentence) decides its label.
LABELS = {
    'money': [('Budget', r'budget|বাজেট'), ('Cost', r'cost|price|quotation|quote|খরচ|ব্যয়|মূল্য'),
              ('Fee', r'fee|salary|rate'), ('Payment', r'payment|pay|paid|advance|instal|পরিশোধ'),
              ('Penalty', r'penalty|fine')],
    'date': [('Start date', r'start|begin|commenc|from|effective|kick-?off|শুরু'),
             ('Deadline / end date', r'deadline|due|\bby\b|before|no later than|until|\bend|complet|deliver|expir|সময়সীমা'),
             ('Signed date', r'sign|dated'), ('Meeting date', r'meeting|সভা')],
    'duration': [('Contract duration', r'contract|agreement|চুক্তি')],
    'percentage': [('Discount', r'discount|ছাড়'), ('Tax / VAT', r'tax|vat|ভ্যাট'), ('Interest rate', r'interest|সুদ'),
                   ('Change', r'increase|decrease|reduc|growth|grow|cut|বৃদ্ধি|হ্রাস')],
}
DEFAULT_LABEL = {'money': 'Amount', 'date': 'Date', 'duration': 'Duration', 'percentage': 'Percentage',
                 'payment_terms': 'Payment terms'}
# A sentence ends at . ! ? । before a capital or a digit (but not "Tk. 500"), or at a blank
# line; single line breaks are only where the PDF wrapped the line.
SENTENCE_END = re.compile(r'(?<!\bTk)(?<!\bRs)(?<!\bNo)[.!?।](?=\s+[A-Z0-9০-৯\u0980-\u09FF"(])|\n\s*\n')
HEADING_LINE = re.compile(r'^((?:\d+\.\s*)?[^\n.!?।]{1,40})\n', re.MULTILINE)  # short line, no full stop
PAGE_MARKER = re.compile(r'-{2,}\s*Page\s+(\d+)\s*-{2,}', re.IGNORECASE)
MAX_FACTS = 60
MAX_TEXT = 300


def squash(text):
    return re.sub(r'\s+', ' ', text).strip()


def sentence_around(text, start, end):
    """The sentence holding the match, for the reviewer to check it in context."""
    left = 0
    for m in SENTENCE_END.finditer(text, max(0, start - 300), start):
        left = m.end()
    right = SENTENCE_END.search(text, end)
    sentence = squash(text[left:right.end() if right else len(text)])
    return sentence if len(sentence) <= MAX_TEXT else sentence[:MAX_TEXT - 1] + '…'


def label_for(category, before):
    best, best_pos = DEFAULT_LABEL[category], -1
    for label, pattern in LABELS.get(category, []):
        hits = [m.end() for m in re.finditer(pattern, before, re.IGNORECASE)]
        if hits and hits[-1] > best_pos:
            best, best_pos = label, hits[-1]
    return best


def review_reason(category, value):
    if category == 'date':
        numeric = re.fullmatch(r'(\d{1,2})[/.](\d{1,2})[/.](\d{2,4})', value)
        if numeric:
            a, b, year = numeric.groups()
            if len(year) == 2:
                return 'Two-digit year: check the century.'
            if int(a) <= 12 and int(b) <= 12 and a != b:
                return 'Day and month order is unclear (dd/mm or mm/dd).'
    if category == 'money' and re.match(r'\$', value):
        return '"$" alone may not mean US dollars.'
    return None


def facts_from_page(text, page, source):
    text = HEADING_LINE.sub(r'\1\n\n', text)  # keep headings out of the supporting sentence
    found, taken = [], []
    for category, pattern in COMPILED:
        for m in pattern.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            value = squash(m.group())
            before = text[max(0, m.start() - 80):m.start()]
            before = SENTENCE_END.split(before)[-1]  # only words from the same sentence
            reason = review_reason(category, value)
            found.append({'category': category, 'label': label_for(category, before), 'value': value,
                          'page': page, 'text': sentence_around(text, m.start(), m.end()), 'source': source,
                          'needs_review': bool(reason), 'review_reason': reason, '_pos': m.start()})
    return sorted(found, key=lambda f: f['_pos'])


def split_ai_pages(text):
    """AI reading marks pages as '--- Page N ---'; text before any marker is page 1."""
    parts = PAGE_MARKER.split(text)
    pages = [(1, parts[0])] if parts[0].strip() else []
    pages += [(int(parts[i]), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
    return pages


def extract(pdf_pages, ai_text=None):
    """pdf_pages: typed text of each page, in order. ai_text: saved AI reading of the file, if any.
    Returns the facts, one per distinct (label, value), in reading order."""
    pages = [(i, t, 'pdf_text') for i, t in enumerate(pdf_pages, start=1) if t and t.strip()]
    if ai_text:
        pages += [(n, t, 'ai_reading') for n, t in split_ai_pages(ai_text)]
    facts, seen = [], {}
    for page, text, source in pages:
        for fact in facts_from_page(text, page, source):
            fact.pop('_pos')
            key = (fact['label'], fact['value'].lower())
            if key in seen:  # same fact again (another page, or both typed and AI text)
                if page not in seen[key]['also_on_pages'] and page != seen[key]['page']:
                    seen[key]['also_on_pages'].append(page)
                continue
            fact['also_on_pages'] = []
            seen[key] = fact
            facts.append(fact)
    # Two different values for the same single-valued label need a human to decide.
    for label in ('Budget', 'Start date', 'Deadline / end date', 'Contract duration'):
        same = [f for f in facts if f['label'] == label]
        if len({f['value'].lower() for f in same}) > 1:
            for f in same:
                f['needs_review'] = True
                f['review_reason'] = f['review_reason'] or f'Different values were found for {label}.'
    return facts[:MAX_FACTS]
