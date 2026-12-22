"""Dated, source-balanced AI news from publisher RSS feeds; no model calls."""
import sys
from pathlib import Path
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET
import requests
from bs4 import BeautifulSoup
from tools.http_utils import fetch_with_retry
from tools.time_utils import now_ist

SESSION = requests.Session()
# VentureBeat is excluded: both HTML and RSS returned HTTP 429 from GitHub
# runners. Local RSS success did not establish access from production's network.
FEEDS = (
    ('Hugging Face', 'https://huggingface.co/blog/feed.xml', 'huggingface.co'),
    ('MIT News', 'https://news.mit.edu/rss/topic/artificial-intelligence2', 'news.mit.edu'),
    ('OpenAI News', 'https://openai.com/news/rss.xml', 'openai.com'),
)
MAX_AGE_DAYS = 14
MAX_ITEMS = 5
HEADERS = {'User-Agent': 'Pika/1.0 (personal weekly news reader)'}

class NewsItems(list):
    def __init__(self, items=(), diagnostics=None):
        super().__init__(items)
        self.diagnostics = diagnostics or {}

def _plain(text, limit=180):
    text = ' '.join(BeautifulSoup(text or '', 'html.parser').get_text(' ', strip=True).split())
    text = re.sub(r'[<>*_`]', '', text)
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0] + '…'

def _date(text):
    try:
        value = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        try:
            value = datetime.fromisoformat((text or '').replace('Z', '+00:00'))
        except (TypeError, ValueError):
            return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value

def _angle(title):
    title = title.lower()
    if re.search(r'\b(retriev\w*|rag|embed\w*|search)\b', title):
        return 'Explore how retrieval supports AI applications.'
    if re.search(r'\b(security|securing|safety|evaluat\w*|testing)\b', title):
        return 'Learn how teams evaluate or protect AI systems.'
    if re.search(r'\b(deploy\w*|storage|inference|train\w*|infrastructure)\b', title):
        return 'Explore the engineering behind running AI systems.'
    return 'Read the source and identify one concept relevant to your projects.'


def _engineering_score(item):
    text = item['title'].lower()
    return len(re.findall(r'\b(agent\w*|coding|code|software|train\w*|inference|deploy\w*|api|models?|datasets?|'
                          r'benchmark\w*|evaluat\w*|security|storage|database|python|tools?|retriev\w*|rag|embed\w*)\b', text))

def parse_feed(xml, source, host, *, now):
    root = ET.fromstring(xml)
    atom = '{http://www.w3.org/2005/Atom}'
    entries = root.findall('./channel/item') or root.findall(atom + 'entry')
    if root.tag not in ('rss', atom + 'feed') or not entries:
        raise ValueError('Feed has no recognizable entries')
    items = []
    for entry in entries[:100]:
        def value(name):
            return entry.findtext(name) or entry.findtext(atom + name) or ''
        link = value('link')
        if not link:
            node = entry.find(atom + 'link')
            link = node.get('href', '') if node is not None else ''
        try:
            parsed = urlsplit(link)
        except ValueError:
            continue
        if parsed.scheme != 'https' or parsed.netloc != host or not parsed.path.strip('/'):
            continue
        published = _date(value('pubDate') or value('published') or value('updated'))
        if published is None or not now - timedelta(days=MAX_AGE_DAYS) <= published <= now:
            continue
        title = _plain(value('title'))
        if len(title) < 10:
            continue
        items.append({'title': title, 'source': source,
                      'link': urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', '')),
                      'published_at': published.isoformat(),
                      'summary': _plain(value('description') or value('summary')),
                      'learning_angle': _angle(title)})
    return items

def select_news(items, limit=MAX_ITEMS):
    """Round-robin sources; engineering score then date; dedup title AND URL."""
    buckets, seen_titles, seen_links = {}, set(), set()
    for item in sorted(items, key=lambda x: x['published_at'], reverse=True):
        key = re.sub(r'\W+', ' ', item['title'].casefold()).strip()
        if key in seen_titles or item['link'] in seen_links:
            continue
        seen_titles.add(key)
        seen_links.add(item['link'])
        buckets.setdefault(item['source'], []).append(item)
    for bucket in buckets.values():
        bucket.sort(key=lambda item: (_engineering_score(item), item['published_at']), reverse=True)
    selected = []
    while len(selected) < limit and any(buckets.values()):
        for bucket in buckets.values():
            if bucket and len(selected) < limit:
                selected.append(bucket.pop(0))
    return selected

def fetch_ai_news():
    items, sources = [], {}
    now = now_ist()
    for source, url, host in FEEDS:
        try:
            response = fetch_with_retry(SESSION, url, headers=HEADERS, timeout=10, max_retries=1)
            parsed = parse_feed(response.content, source, host, now=now)
            items.extend(parsed)
            sources[source] = {'status': 'ok' if parsed else 'no_recent_dated_items', 'recent': len(parsed)}
        except (requests.RequestException, ET.ParseError, ValueError):
            sources[source] = {'status': 'unavailable', 'recent': 0}
    diagnostics = {'sources': sources, 'checked_at': now.isoformat(), 'max_age_days': MAX_AGE_DAYS}
    print('News source diagnostics: ' + json.dumps(diagnostics, sort_keys=True))
    if all(s['status'] == 'unavailable' for s in sources.values()):
        raise RuntimeError('All AI-news feeds unavailable; collection could not be verified')
    return NewsItems(select_news(items), diagnostics)

def format_news_message(news_items):
    today = now_ist().strftime('%d %b %Y, %I:%M %p IST')
    lines = [f'⚡ *Pika AI News* — {today}',
             f'Up to {MAX_ITEMS} dated articles from the last {MAX_AGE_DAYS} days; balanced by source.',
             'Within each source, engineering-topic keywords guide selection, then publication date.',
             'Publisher summaries; learning angles are Pika suggestions.']
    sources = getattr(news_items, 'diagnostics', {}).get('sources', {})
    warnings = [f"{name}: {data['status'].replace('_', ' ')}" for name, data in sources.items()
                if data['status'] != 'ok']
    if warnings:
        lines.append('⚠️ Coverage: ' + '; '.join(warnings))
    if not news_items:
        lines.append('No recent dated articles available from the checked feeds.')
    for i, item in enumerate(news_items, 1):
        lines.extend(['', f"{i}. *{item['title']}*", f"   {item['source']} | Published {item['published_at'][:10]}"])
        if item.get('summary'):
            lines.append('   Publisher summary: ' + item['summary'])
        lines.extend(['   Learning angle: ' + item['learning_angle'], '   ' + item['link']])
    return '\n'.join(lines) + '\n— Pika ⚡ ({{PLATFORM}})'

if __name__ == '__main__':
    print(format_news_message(fetch_ai_news()))
