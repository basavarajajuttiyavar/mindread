"""Questions come from PDFs. This module reads them.

- The original PDFs live in question-pdfs/<category_id>.pdf in the repo.
- read_layout() reads PDFs written in the standard layout (numbered questions
  under "Part N: ..." headings, optional "Indicator:" lines and
  [Positive question] / [Urgent alert] tags) directly, without AI.
  It returns None for any other layout, so callers can fall back to AI.
- kannada_for() looks up saved Kannada translations by the English text, so
  unchanged questions keep their translation without an AI call.
"""
import io
import json
import re
from pathlib import Path

BUNDLED_DIR = Path(__file__).parent.parent / 'question-pdfs'

CATEGORY_NAMES = {
    'student':          'Children and Students',
    'young-adult':      'Youngsters and Gen Z',
    'married':          'Adult and Couples',
    'divorced':         'Working Professionals',
    'older':            'Senior Citizens',
    'single-mother':    'Single Parents',
    'counselling-10th': 'Counselling for 10th',
    'counselling-12th': 'Counselling for 12th',
}

_HEADING   = re.compile(r'^Part\s*\d+\s*[:.\-–]\s*\S')
_QUESTION  = re.compile(r'^(\d{1,3})\s*[.)]\s+(.+)')
_INDICATOR = re.compile(r'^(?:Indicator|Note)\s*[:\-–]\s*(.*)', re.I)
_FOOTER    = re.compile(r'^(?:Page\s+\d+|MindCheck\s*·.*)$')
_TAG       = re.compile(r'\s*\[\s*(positive question|urgent alert)\s*\]', re.I)


def bundled_pdf(category: str):
    path = BUNDLED_DIR / f'{category}.pdf'
    return path.read_bytes() if path.exists() else None


def friendly_filename(category: str) -> str:
    return f"{CATEGORY_NAMES.get(category, category)} - Questions.pdf"


def _clean(text: str) -> str:
    return re.sub(r'\s+', ' ', text).strip()


def read_layout(pdf_bytes: bytes):
    """Questions from a standard-layout PDF, or None if the PDF isn't in that layout."""
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        lines = [l.strip() for page in reader.pages for l in (page.extract_text() or '').splitlines()]
    except Exception:
        return None

    questions, part, current, field = [], None, None, None
    for line in lines:
        if not line or _FOOTER.match(line):
            continue
        if _HEADING.match(line):
            part, current, field = _clean(line), None, None
            continue
        m = _QUESTION.match(line)
        if m and part:
            current = {'num': int(m.group(1)), 'part': part, 'text': m.group(2), 'indicator': ''}
            questions.append(current)
            field = 'text'
            continue
        m = _INDICATOR.match(line)
        if m and current:
            current['indicator'] = m.group(1)
            field = 'indicator'
            continue
        if current and field:                      # wrapped line continues the field above
            current[field] += ' ' + line
        # text before the first heading (title, instructions) is ignored

    if not questions or [q['num'] for q in questions] != list(range(1, len(questions) + 1)):
        return None                                # not our layout — let the AI read it

    out = []
    for q in questions:
        text = _clean(q['text'])
        tags = {t.lower() for t in _TAG.findall(text)}
        out.append({
            'part':            q['part'][:150],
            'text':            _clean(_TAG.sub('', text)),
            'indicator':       _clean(q['indicator']),
            'reversed':        'positive question' in tags,
            'safety_question': 'urgent alert' in tags,
        })
    return out


_memory = None

def kannada_for(english: str):
    global _memory
    if _memory is None:
        path = Path(__file__).parent / 'kannada_memory.json'
        _memory = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    return _memory.get(_clean(english or '')) or None
