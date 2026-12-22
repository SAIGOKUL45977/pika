"""Local decisions only. Never serialize the private tracker or student profile."""
from dataclasses import dataclass
from datetime import date
import json
import re

STAGES = {'submitted', 'verification', 'interview', 'shortlisted', 'selected', 'awarded', 'rejected'}


def load_applications(raw):
    """Keys identify public schemes and cycles, never application references."""
    if not raw.strip():
        return {}
    try:
        records = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(records, dict) or len(records) > 100:
        return None
    for key, stage in records.items():
        if (not re.fullmatch(r'[a-z][a-z0-9-]{1,119}:20[0-9]{2}-[0-9]{2}', key)
                or not isinstance(stage, str) or stage not in STAGES):
            return None
        year, end = key.split(':')[1].split('-')
        if (int(year) + 1) % 100 != int(end):
            return None
    return records


def application_key(item):
    """Never infer a cycle from the current date or an application deadline."""
    title = item['title'].casefold()
    cycles = list(re.finditer(r'\b(20\d\d)\s*[-–/](\d{4}|\d{2})\b', title))
    if len(cycles) != 1:
        return None
    cycle = cycles[0]
    year, end = cycle.groups()
    if end not in (str(int(year) + 1), str(int(year) + 1)[-2:]):
        return None
    name = title[:cycle.start()] + ' ' + title[cycle.end():]
    scheme = item.get('canonical_id') or re.sub('[^a-z0-9]+', '-', name).strip('-')
    if re.search(r'\bparivartan\b.*\becss\b', name) and re.search(r'\b(undergraduate|ug)\b', name):
        scheme = 'hdfc-ecss-ug'
    if not re.fullmatch(r'[a-z][a-z0-9-]{1,119}', scheme):
        return None
    return f'{scheme}:{year}-{end[-2:]}'


@dataclass(frozen=True)
class Decision:
    group: str
    reason: str


def decide(item, profile, applications, today: date, review_reason):
    if item.get('application_kind') != 'Renewal only' and application_key(item) in applications:
        return Decision('tracked', '')
    if item.get('deadline') and item['deadline'] < today.isoformat():
        return Decision('excluded', 'Listed deadline passed.')
    if item['eligibility'].startswith('Not applicable'):
        return Decision('excluded', item['eligibility'])
    if item.get('application_kind') == 'Renewal only':
        return Decision('renewal', 'Existing award required.')
    if review_reason:
        return Decision('review', review_reason)
    # A title, generic portal description or deadline cannot establish a match.
    criteria = item.get('criteria', {})
    degree = re.sub(r'[^a-z0-9]', '', profile.get('degree', '').casefold())
    if not degree or degree not in criteria.get('degrees', ()):
        return Decision('unknown', 'Check the official course and entry requirements.')
    ceiling = criteria.get('income_ceiling')
    if ceiling is None or profile.get('income') is None:
        return Decision('review', 'Verify income conditions against the official criteria.')
    if profile['income'] > ceiling:
        return Decision('excluded', 'Income exceeds the listed ceiling.')
    if not item.get('deadline'):
        return Decision('review', 'Check whether applications are currently open.')
    return Decision('lead', 'Course and income checks passed. Verify marks, admission route and documents.')
