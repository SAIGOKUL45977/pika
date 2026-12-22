"""Bounded public-source requests and a profile-free, scheduled-only snapshot."""
from datetime import date
import json
import os
from pathlib import Path
import socket
import time
from urllib.parse import urlsplit

import requests
from tools.state_store import atomic_write_json
from tools.time_utils import now_ist

GUIDES = {
    'engineering': 'scholarships-for-engineering-students-in-india',
    'ews': 'scholarships-for-ews-students',
    'merit': 'merit-scholarships-in-india',
}
SOURCES = ('NSP', 'Parivartan ECSS', *('Buddy4Study/' + k for k in GUIDES))
RETRY = {'timeout', 'connection', 'dns', 'http_408', 'http_500', 'http_502', 'http_503', 'http_504'}


def failure_kind(exc):
    if isinstance(exc, requests.exceptions.SSLError):
        return 'tls'
    if isinstance(exc, requests.Timeout):
        return 'timeout'
    if isinstance(exc, requests.ConnectionError):
        seen = set()
        while exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            if isinstance(exc, socket.gaierror):
                return 'dns'
            exc = getattr(exc, 'reason', None) or exc.__cause__ or exc.__context__
        return 'connection'
    return 'request_error'


def collect(session, name, url, headers, parser, attempts, *, alternate=False):
    """Log allowlisted metadata only. A permanent failure ends this request."""
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        rows, status, size, code = [], 'request_error', 0, None
        try:
            response = session.get(url, headers=headers, timeout=(4, 9))
            code = response.status_code
            if code != 200:
                status = f'http_{code}'
            elif (urlsplit(response.url).netloc != urlsplit(url).netloc
                  or urlsplit(response.url).scheme != 'https'):
                status = 'unexpected_redirect'
            else:
                size = len(response.content)
                if not size:
                    status = 'empty_body'
                elif size > 5_000_000:
                    status = 'oversize'
                elif 'html' not in response.headers.get('Content-Type', 'text/html').lower():
                    status = 'non_html'
                else:
                    try:
                        rows, status = parser(response.text)
                    except Exception:
                        status = 'parse_error'
        except requests.RequestException as exc:
            status = failure_kind(exc)
        print('Scholarship source ' + json.dumps({
            'source': name, 'alternate': alternate, 'attempt': attempt, 'http': code,
            'result': status, 'bytes': size, 'items': len(rows),
            'elapsed_ms': int(1000 * (time.monotonic() - started)),
        }, sort_keys=True))
        if status not in RETRY or attempt == attempts:
            return rows, status
        time.sleep(2 ** (attempt - 1))


def can_try_alternate(status):
    return status in RETRY or status in {
        'http_404', 'http_410', 'empty_body', 'no_cards', 'no_valid_links', 'app_markup_no_listings',
        'no_readable_listings', 'no_student_dates', 'parse_error'
    }


def coverage(sources):
    good = sum(value == 'ok' for value in sources.values())
    label = 'Healthy' if good and good == len(sources) else 'Degraded' if good else 'Failed'
    return f'{label} — {good}/{len(sources)} live scholarship checks succeeded'


def write_summary(sources):
    if not sources:
        return
    headline = coverage(sources)
    print('Scholarship coverage: ' + headline)
    if any(value != 'ok' for value in sources.values()):
        print('::warning::Scholarship collection incomplete. ' + headline)
    path = os.getenv('GITHUB_STEP_SUMMARY')
    if path and os.getenv('GITHUB_EVENT_NAME') in ('schedule', 'workflow_dispatch'):
        try:
            with open(path, 'a', encoding='utf-8') as stream:
                stream.write('### Scholarship coverage\n\n' + headline + '\n\n')
                for key in SOURCES:
                    if key in sources:
                        stream.write(f'- {key} — {sources[key]}\n')
        except OSError:
            print('Scholarship step summary unavailable')


def _public_rows(items, today):
    """Keep public titles and dates only. Never persist links, profiles or decisions."""
    rows = []
    for item in items:
        if item.get("application_kind") == "Renewal only":
            continue
        title, deadline = item.get('title'), item.get('deadline')
        if not isinstance(title, str) or not isinstance(deadline, str):
            continue
        try:
            if date.fromisoformat(deadline) < today:
                continue
        except ValueError:
            continue
        if (not 5 <= len(title) <= 200 or not title.isprintable()
                or any(c in title for c in '<>@/\\') or '://' in title):
            continue
        rows.append({'title': title, 'deadline': deadline})
    return rows[:60]


def snapshot(batches, *, scheduled):
    """Return stale references separately. GitHub restores this cache before startup."""
    location = os.getenv('PIKA_SCHOLARSHIP_CACHE')
    if not location:
        return []
    path = Path(location)
    today = now_ist().date()
    previous = {}
    try:
        if path.is_file() and path.stat().st_size < 300000:
            previous = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(previous, dict):
                previous = {}
    except (OSError, ValueError, RecursionError):
        print('Ignoring unreadable public scholarship snapshot')
    current, stale = {}, []
    for batch in batches:
        for key, status in getattr(batch, 'diagnostics', {}).items():
            if key not in SOURCES:
                continue
            if status == 'ok':
                rows = _public_rows([s for s in batch if s.get('origin') == key], today)
                if rows:
                    current[key] = {'day': today.isoformat(), 'rows': rows}
                continue
            try:
                entry = previous[key]
                stamp = date.fromisoformat(entry['day'])
                if not 0 <= (today - stamp).days <= 14:
                    continue
                rows = _public_rows(entry['rows'], today)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if rows:
                current[key] = {'day': stamp.isoformat(), 'rows': rows}
                stale.extend(dict(row, source=key, day=stamp.isoformat()) for row in rows)
    if scheduled and os.getenv('GITHUB_EVENT_NAME') == 'schedule':
        try:
            atomic_write_json(path, current)
        except OSError:
            print('::warning::Public scholarship snapshot could not be saved')
    return stale
