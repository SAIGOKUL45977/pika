"""Scholarship discovery with explicit provenance, dates and conservative eligibility."""
import sys
import json
from pathlib import Path
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import re
from datetime import date, datetime, timedelta
from urllib.parse import unquote, urljoin, urlsplit
import requests
from bs4 import BeautifulSoup
from tools import scholarship_sources as sources
from tools.time_utils import now_ist
from tools.profile_loader import load_profile
from tools.scholarship_decisions import application_key, decide, load_applications
import os

PROFILE = load_profile()
SESSION = requests.Session()
HEADERS = {'User-Agent': 'Pika/1.0 (personal scholarship research)'}
NSP_URL = 'https://scholarships.gov.in/All-Scholarships'
ECSS_URL = 'https://www.parivartanecss.com/'

class Scholarships(list):
    def __init__(self, items=(), diagnostics=None, discovery=()):
        self.discovery = discovery
        super().__init__(items)
        self.diagnostics = diagnostics or {}

def _text(node):
    return ' '.join(node.get_text(' ', strip=True).split()) if node else ''

def _deadline(text):
    text = re.sub(r'(\d+)(st|nd|rd|th)\b', r'\1', text, flags=re.I).strip()
    for fmt in ('%d-%m-%Y', '%d %B %Y', '%d %b %Y'):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None

def check_eligibility(text, profile=None):
    """Only explicit contradictions exclude. Missing criteria never imply qualification."""
    profile = PROFILE if profile is None else profile
    lower = text.lower()
    gender = profile.get('gender', '').casefold()
    if re.search(r'girls? only|female only|women only|for girl students', lower) and gender in ('male', 'm', 'man'):
        return 'Not applicable: the stated rule requires female applicants.'
    first_year = re.search(r'\b(?:first|1st)[ -]year (?:undergraduate|ug|students)', lower)
    other_years = re.search(r'\b(?:second|third|fourth|final|[2-5](?:nd|rd|th))[ -]year\b|\ball years\b', lower)
    if first_year and not other_years and profile.get('year', 0) > 1:
        return 'Not applicable for a fresh application: first-year students only.'
    category = profile.get('category', '').upper()
    if re.search(r'scheduled? tribe|schedule tribe|\bst students\b', lower) and category and category != 'ST':
        return 'Not applicable: the stated scheme is for ST students.'
    if re.search(r'scheduled? caste|schedule caste|\bsc students\b', lower) and category and category != 'SC':
        return 'Not applicable: the stated scheme is for SC students.'
    degree = re.sub(r'\W+', '', profile.get('degree', '').lower())
    includes_ug = re.search(r'\b(?:under[ -]?graduate|u[. ]?g|b[. ]?tech|bachelor)s?\b', lower)
    if (degree in ('btech', 'bacheloroftechnology', 'be') and not includes_ug
            and re.search(r'\b(?:education in schools|for school students|school students only)\b', lower)
            and not re.search(r'\b(?:college|university|higher education)\b', lower)):
        return 'Not applicable: this listing is for school education.'
    if not includes_ug and degree in ('btech', 'bacheloroftechnology', 'be'):
        if re.search(r'\b(?:post[ -]?graduates?|nts[ -]pg|pg only|for pg students)\b', lower):
            return 'Not applicable: this listing is for postgraduate study.'
        if re.search(r'\b(?:ph[. ]?d[. ]? only|for doctoral students|doctoral students only)\b', lower):
            return 'Not applicable: this listing requires doctoral study.'
        if re.search(r'\b(?:diploma students only|diploma only|technical diploma)\b', lower):
            return 'Not applicable: this listing is for diploma study.'
    return 'Needs verification: full eligibility, documents and admission conditions are not established.'

def classify_tier(eligibility):
    return 'not_applicable' if eligibility.startswith('Not applicable') else 'check'

def _item(title, link, source, *, provenance='source_listing', **extra):
    item = {'title': title, 'link': link, 'source': source, 'provenance': provenance,
            'amount': 'Not verified', 'description': '', 'deadline': None,
            'eligibility': check_eligibility(title), 'checked_at': now_ist().isoformat()}
    item.update(extra)
    return item

def listing_url(base, href):
    """Validate a source-provided destination without making a network request."""
    raw = (href or '').strip()
    if not raw or raw.startswith(('#', '?')) or '\\' in raw:
        return None
    try:
        target = urlsplit(urljoin(base, raw))
    except ValueError:
        return None
    if target.scheme != 'https' or target.netloc != urlsplit(base).netloc:
        return None
    path = unquote(target.path).strip('/ ').casefold()
    if not path or path == urlsplit(base).path.strip('/').casefold():
        return None
    if any(part.strip() in {'null', 'none', 'undefined', 'n/a', 'nil', '..'} for part in path.split('/')):
        return None
    if path == 'n/a' or any(c in unquote(raw) for c in ('\r', '\n', '\t', '\\')):
        return None
    return target.geturl().replace(' ', '%20')


def _programme_url(base, href):
    link = listing_url(base, href)
    if not link:
        return None
    path = urlsplit(link).path.rstrip('/')
    if not re.fullmatch(r'/(?:scholarship|page)/[a-zA-Z0-9_-]+', path):
        return None
    return urlsplit(link)._replace(path=path, query='', fragment='').geturl()


def _programme_title(title):
    return (10 <= len(title) <= 180 and not re.search(r'[<>|@]', title)
            and re.search(r'\b(?:scholarships?|fellowships?|stipend|ecss)\b', title, re.I))


def _structured_programmes(soup, base):
    """Inspect only public listing collections. Never execute page scripts or follow links."""
    script = soup.find('script', id='__NEXT_DATA__', type='application/json')
    if script and script.string and len(script.string) <= 500_000:
        try:
            state = json.loads(script.string)
        except (ValueError, RecursionError):
            state = None
        props = state.get('props') if isinstance(state, dict) else None
        page = props.get('pageProps') if isinstance(props, dict) else None
        if isinstance(page, dict):
            for key in ('scholarships', 'scholarshipList', 'scholarshipData'):
                items = page.get(key)
                if isinstance(items, dict):
                    items = items.get('content') or items.get('items')
                if not isinstance(items, list):
                    continue
                for item in items[:50]:
                    if not isinstance(item, dict):
                        continue
                    title = item.get('scholarshipName') or item.get('title') or item.get('name')
                    href = item.get('scholarshipUrl') or item.get('url')
                    if not isinstance(title, str) or not isinstance(href, str):
                        continue
                    title = ' '.join(title.split())
                    link = _programme_url(base, href)
                    if (link and title.isprintable() and _programme_title(title)
                            and not re.search(r'[*~`]|https?://', title, re.I)):
                        yield title, link
    for script in soup.select('script[type="application/ld+json"]')[:12]:
        raw = script.string
        if not raw or len(raw) > 250_000:
            continue
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        nodes = data if isinstance(data, list) else [data]
        if isinstance(data, dict) and isinstance(data.get('@graph'), list):
            nodes = nodes + data['@graph']
        for node in nodes[:50]:
            if not isinstance(node, dict) or node.get('@type') != 'ItemList':
                continue
            entries = node.get('itemListElement')
            if not isinstance(entries, list):
                continue
            for entry in entries[:50]:
                if not isinstance(entry, dict):
                    continue
                item = entry.get('item', entry)
                title = item.get('name') if isinstance(item, dict) else None
                href = item.get('url') if isinstance(item, dict) else item
                title = title or entry.get('name')
                if not isinstance(title, str) or not isinstance(href, str):
                    continue
                title = ' '.join(title.split())
                link = _programme_url(base, href)
                if link and _programme_title(title) and not re.search(r'[*~`]|https?://', title, re.I):
                    yield title, link


def parse_buddy(html, url):
    soup = BeautifulSoup(html, 'html.parser')
    rows = {}
    cards = soup.select('.scholarshipCard, .scholarship-card, article')
    for anchor in soup.select('a[href]'):
        if anchor.find_parent(['nav', 'footer', 'header', 'aside']):
            continue
        link = _programme_url(url, anchor['href'])
        if not link:
            continue
        card = anchor.find_parent(class_=['scholarshipCard', 'scholarship-card'])
        card = card or anchor.find_parent('article')
        title = _text(anchor)
        if card and len(title) < 10:
            title = _text(card.find(['h2', 'h3', 'h4', 'h5']))
        if '/page/' in link and (not card or not _programme_title(title)):
            continue
        if len(title) < 10 or (not card and not _programme_title(title)):
            continue
        description = _text(card.find('p'))[:200] if card else ''
        rows.setdefault(link, _item(title, link, 'Buddy4Study', description=description,
                                    eligibility=check_eligibility(title + ' ' + description)))
        if len(rows) == 12:
            break
    if not rows:
        for title, link in _structured_programmes(soup, url):
            rows.setdefault(link, _item(title, link, 'Buddy4Study',
                                        eligibility=check_eligibility(title)))
            if len(rows) == 12:
                break
    if rows:
        return list(rows.values()), 'ok'
    if cards:
        return [], 'no_valid_links'
    if soup.select_one('#__next, #root, #app, script#__NEXT_DATA__'):
        return [], 'app_markup_no_listings'
    return [], 'no_cards'


def parse_guide(html, section, url):
    soup = BeautifulSoup(html, 'html.parser')
    heading = _text(soup.find('h1')).lower()
    if (not re.search(r'\b' + section + r'\b', heading) or 'scholarship' not in heading
            or len(_text(soup)) < 300):
        return [], 'no_readable_guide'
    # Article tables sometimes retain direct programme links when listing HTML
    # has no cards. Never count a guide link as live, open or personally eligible.
    links = [(section.upper() if section == 'ews' else section.title(), url)]
    seen = set()
    for anchor in soup.select('table a[href]'):
        if anchor.find_parent(['aside', 'nav', 'header', 'footer']):
            continue
        target = _programme_url(url, anchor['href'])
        title = _text(anchor)
        if target and target not in seen and _programme_title(title):
            links.append((title, target))
            seen.add(target)
        if len(seen) >= 20:
            break
    return links, 'guide_only'


def scrape_buddy4study():
    results, diagnostics, discovery = [], {}, []
    for section, slug in sources.GUIDES.items():
        name = 'Buddy4Study/' + section
        url = f'https://www.buddy4study.com/scholarships/{section}-scholarships'
        items, status = sources.collect(SESSION, name, url, HEADERS,
                                        lambda html: parse_buddy(html, url), 2)
        diagnostics[name] = status
        results.extend(dict(item, origin=name) for item in items)
        if sources.can_try_alternate(status):
            guide = 'https://www.buddy4study.com/article/' + slug
            links, _ = sources.collect(SESSION, name, guide, HEADERS,
                                       lambda html: parse_guide(html, section, guide), 1, alternate=True)
            discovery.extend(links)
    return Scholarships(results, diagnostics, discovery)


def parse_nsp(html, base=NSP_URL):
    soup = BeautifulSoup(html, 'html.parser')
    results = []
    for heading in soup.select('h6'):
        container = heading.parent
        text = _text(container)
        match = re.search(r'Student Application\s+Open till\s*(\(for Renewal\))?\s*:\s*(\d{2}-\d{2}-\d{4})', text, re.I)
        if not match:
            continue
        title = _text(heading)
        specs = container.find('a', string=re.compile('Specifications', re.I))
        guide = listing_url(base, specs.get('href') if specs else None)
        renewal = bool(match.group(1))
        results.append(_item(title, guide or base, 'NSP official scheme listing',
                             missing_guide=not guide,
                             description='Read scheme specifications; listing dates alone do not establish personal eligibility.',
                             deadline=_deadline(match.group(2)),
                             application_kind='Renewal only' if renewal else 'Check fresh/renewal conditions',
                             eligibility=('Needs verification: renewal requires an existing award; this is not a fresh application.'
                                          if renewal else check_eligibility(title))))
    return results

def scrape_nsp():
    def read(html):
        items = [item for item in parse_nsp(html, url) if item['deadline']]
        if url != NSP_URL and not any(item['deadline'] >= now_ist().date().isoformat() for item in items):
            return [], 'no_current_dates'
        return items, 'ok' if items else 'no_student_dates'

    url = NSP_URL
    items, status = sources.collect(SESSION, 'NSP', url, HEADERS, read, 3)
    if sources.can_try_alternate(status):
        url = 'https://scholarships.gov.in/fresh1819/All-Scholarships'
        items, fallback = sources.collect(SESSION, 'NSP', url, HEADERS, read, 1, alternate=True)
        if items:
            status = fallback
    return Scholarships([dict(item, origin='NSP') for item in items], {'NSP': status})


def parse_ecss(html):
    soup = BeautifulSoup(html, 'html.parser')
    for section in soup.select('.accordion-item'):
        heading = section.find(['h2', 'h3'])
        title = _text(heading)
        if not re.search(r'\bUndergraduate\b', title, re.I):
            continue
        title = re.sub(r'\s*Apply Now\s*', '', title)
        def field(label):
            h = section.find('h3', string=re.compile('^' + label, re.I))
            return _text(h.find_next_sibling()) if h else ''
        eligibility, benefits, deadline = field('Eligibility'), field('Benefits'), field('Deadline')
        note = check_eligibility(eligibility)
        # Matching one income criterion is not proof that all criteria are satisfied.
        income = re.search(r'income[^.;]{0,70}?(?:less than or equal to|up to|not exceed|below|less than|maximum of)'
                           r'\s*(?:INR|Rs\.?|₹)\s*(\d+(?:\.\d+)?)\s*Lakh', eligibility, re.I)
        criteria = {}
        if (re.search(r'\bb\.?\s*tech\b', eligibility, re.I)
                and not re.search(r'\b(?:except|excluding|excluded|ineligible|not eligible)\b', eligibility, re.I)):
            criteria['degrees'] = ('btech', 'bacheloroftechnology')
        if income:
            limit = int(float(income.group(1)) * 100000)
            strict = re.search(r'(?:below|less than)\s*(?:INR|Rs\.?|₹)', income.group(), re.I)
            criteria['income_ceiling'] = limit - int(bool(strict))
        if income and PROFILE.get('income', 0) > criteria['income_ceiling']:
            note = 'Not applicable: income exceeds the stated maximum.'
        description = 'Eligibility criteria: ' + eligibility if eligibility else 'Check the current programme criteria.'
        return [_item(title, ECSS_URL, 'Parivartan ECSS programme site', canonical_id='hdfc-ecss-ug',
                      description=description, criteria=criteria, amount=benefits or 'Not stated', deadline=_deadline(deadline),
                      eligibility=note, application_kind='Undergraduate; check current programme conditions')]
    return []

def scrape_ecss():
    def read(html):
        items = parse_ecss(html)
        return items, 'ok' if items else 'no_readable_listings'

    name = 'Parivartan ECSS'
    items, status = sources.collect(SESSION, name, ECSS_URL, HEADERS, read, 2)
    return Scholarships([dict(item, origin=name) for item in items], {name: status})


def get_known_scholarships():
    """Saved discovery links, never represented as newly fetched or verified matches."""
    leads = [
        ('NSP Central Sector Scheme', 'https://scholarships.gov.in', None),
        ('AICTE schemes — check the applicable scheme', 'https://www.aicte-india.org/', None),
        ('Vidyasaarathi scholarship platform', 'https://www.vidyasaarathi.co.in', None),
        ('Kotak Kanya Scholarship', 'https://www.buddy4study.com/scholarship/kotak-kanya-scholarship', None),
        ('Sitaram Jindal Foundation Scholarship', 'https://sitaramjindalfoundation.org', None),
        ('LIC Golden Jubilee Scholarship', 'https://licindia.in/golden-jubilee-foundation', None),
        ('ONGC Scholarships', 'https://www.ongcscholar.org', None),
        ('Reliance Foundation Undergraduate Scholarship', 'https://scholarships.reliancefoundation.org/UG_Scholarship.aspx', None),
        ('Google scholarship programmes', 'https://buildyourfuture.withgoogle.com/scholarships', None),
        ('INSPIRE Scholarship', 'https://online-inspire.gov.in', None),
        ('AP scholarship portal — check study-level and domicile rules', 'https://apepass.apcfss.in', None),
        ('HDFC Bank Parivartan ECSS undergraduate programme', ECSS_URL, 'hdfc-ecss-ug'),
    ]
    results = []
    for title, link, canonical_id in leads:
        item = _item(title, link, 'Saved discovery link', provenance='saved_lead', checked_at=None,
                     canonical_id=canonical_id)
        if title.startswith('Reliance'):
            # Reviewed against official UG rules on this date, not fetched each run.
            reviewed = date(2026, 12, 18)
            item['rule_source'] = link
            item['rule_reviewed_at'] = reviewed.isoformat()
            if timedelta(0) <= now_ist().date() - reviewed <= timedelta(days=31):
                item['eligibility'] = check_eligibility('first-year undergraduate students')
                item['description'] = 'Official first-year-only rule reviewed 2026-12-18; current application window unverified.'
        results.append(item)
    return results

def programme_key(title):
    """Report identity only. Keep tracker keys unchanged and distinct cycles apart."""
    name = title.casefold()
    suffix = ''
    cycles = list(re.finditer(r'\b(20\d\d)\s*[-–/](20\d\d|\d\d)\b', name))
    if len(cycles) > 1:
        return name
    if cycles:
        cycle = cycles[0]
        year, end = cycle.groups()
        if (int(year) + 1) % 100 != int(end[-2:]):
            return name
        suffix = f':{year}-{end[-2:]}'
        name = name[:cycle.start()] + ' ' + name[cycle.end():]
    words = ' '.join(re.sub(r'[^a-z0-9]+', ' ', name).split())
    if (re.search(r'\bparivartan\b.*\becss\b', words)
            and re.search(r'\b(?:undergraduate|ug)\b', words)
            and not re.search(r'\b(?:postgraduate|pg|school)\b', words)):
        return 'hdfc-ecss-ug' + suffix
    if ('central sector scheme of scholarship for college and university students' in words
            or words in ('nsp central sector scheme', 'csss', 'pm usp csss')):
        return 'central-sector-college' + suffix
    if re.search(r'\bnec merit scholarship\b', words):
        return 'nec-merit' + suffix
    return re.sub(r'\W+', '', name) + suffix


def deduplicate(scholarships):
    # Current source listings beat saved copies of the same programme.
    ordered = sorted(scholarships, key=lambda s: (
        s.get('provenance') == 'saved_lead', s.get('source') == 'Buddy4Study'))
    seen, results = set(), []
    for item in ordered:
        key = application_key(item) if item.get('canonical_id') else None
        if item.get('canonical_id') and not re.search(r'\b20[0-9]{2}\b', item['title']):
            key = item['canonical_id']
        key = (key or programme_key(item['title']), item.get('application_kind') == 'Renewal only')
        if key not in seen:
            seen.add(key)
            results.append(item)
    return results

# Region hints affect review priority only. A state field cannot establish domicile.
NORTH_EAST = {'arunachal pradesh', 'assam', 'manipur', 'meghalaya', 'mizoram',
              'nagaland', 'sikkim', 'tripura'}


def separate_review_reason(title, profile):
    text = ' '.join(re.sub(r'[^a-z0-9]+', ' ', title.casefold()).split())
    state = ' '.join(profile.get('state', '').casefold().replace('&', ' and ').split())
    region = None
    if re.search(r'\b(?:ner|north east(?:ern)? region|ishan uday)\b', text):
        region = NORTH_EAST
    elif re.search(r'\b(?:jammu (?:and )?kashmir|ladakh|j k)\b', text):
        region = {'jammu and kashmir', 'jammu kashmir', 'ladakh'}
    elif re.search(r'\bnec merit scholarship\b', text):
        region = NORTH_EAST
    else:
        for name in NORTH_EAST:
            if re.search(r'\b' + name + r' state (?:merit )?scholarship\b', text):
                region = {name}
                break
    if region and state not in region:
        return 'Verify regional domicile and study-location rules before considering this scheme.'
    if re.search(r'\b(?:central armed police forces|assam rifles|capf|wards of)\b', text):
        return 'Verify the required family or service connection.'
    if re.search(r'\b(?:for girl students|girls? only|women only|specially abled|swanath|saksham)\b', text):
        return 'Check the applicant group and supporting documents.'
    if re.search(r'\b(?:for girls|for women|girls only|female students|kotak kanya)\b', text):
        return 'Verify the stated applicant group before applying.'
    if re.search(r'\b(?:obc|ebc|dnt)\b', text):
        return 'Check the scheme’s category definitions and required certificate.'
    return None


# Manual checks of the linked NSP guidelines, 14 December 2026.
# These are review prompts, never a positive eligibility decision.
def scheme_review_reason(item, profile):
    if item.get('missing_guide'):
        return 'No usable specification link. Search the NSP directory by scheme name.'
    title = item['title'].casefold()
    document = urlsplit(item['link']).path.rsplit('/', 1)[-1].casefold()
    college = ' '.join(profile.get('college', '').casefold().split())
    branch = profile.get('branch', '').casefold()

    if profile.get('year', 0) > 1 and re.search(r'\b(?:first|1st)[ -]year only\b', title):
        return 'Verify whether later-year students can apply.'
    if re.search(r'\b(?:jrf|srf|research fellowships?)\b', title):
        return 'Check the required research degree and admission stage.'
    if re.search(r'\b(?:disabilities|disability|pwd)\b', title):
        return 'Check the stated disability and documentation requirements.'
    if 'free coaching' in title:
        return 'Coaching support. Check the beneficiary group and course rules.'
    if 'indian statistical institute' in title or document == 'stipend_statical_guidllines.pdf':
        if 'indian statistical institute' not in college and not re.search(r'\bisi\b', college):
            return 'Verify enrolment at the Indian Statistical Institute for this stipend.'
    if (document == 'guidelinesforicar_nts_scholarship_3103_3104.pdf'
            or ('icar' in title and ('national talent' in title or 'nts' in title))):
        if not re.search(r'agricultur|horticultur|forestry|fisheries|veterinary|dairy', branch):
            return 'Confirm an eligible agricultural or allied course and ICAR admission route under current rules.'
        return 'Check agricultural university, admission route and domicile conditions under current ICAR rules.'
    if document == 'csss_guidlines_07022024_updated.pdf' or re.search(r'\bcsss\b', title):
        if profile.get('year', 0) > 1:
            return 'Check whether fresh applications are open beyond first year. Renewal requires a prior award.'
        return 'Check Class XII board percentile, regular study and restrictions on other financial support.'
    if (not re.search(r'\b(?:under[ -]?graduates?|u[. ]?g|bachelor|b[. ]?tech)\b', title)
            and re.search(r'\b(?:p[. ]?g|ph[. ]?d|diploma|doctoral)\b', title)):
        return 'Check the required study level before applying.'
    return separate_review_reason(item['title'], profile)


def deadline_label(item, today):
    deadline = item.get('deadline')
    if not deadline:
        return 'Deadline unknown'
    days = (date.fromisoformat(deadline) - today).days
    if days == 0:
        return 'URGENT — due today (' + deadline + ')'
    if days == 1:
        return 'URGENT — due tomorrow (' + deadline + ')'
    if 2 <= days <= 7:
        return f'Due in {days} days ({deadline})'
    return deadline


def guide_candidates(discovery, live, tracker, today):
    """Rank engineering guides first. Never mix article leads into match counts."""
    titles = {programme_key(item['title']) for item in live}
    urls = {item['link'].rstrip('/') for item in live}
    candidates = []
    for title, url in discovery:
        url = _programme_url('https://www.buddy4study.com/', url)
        if not url or not _programme_title(title):
            continue
        if programme_key(title) in titles or url in urls or application_key({'title': title}) in tracker:
            continue
        cycle = re.search(r'\b(20\d\d)[–/-](\d{2}|\d{4})\b', title)
        if cycle and int(cycle[1]) + 1 < today.year:
            continue
        if re.search(r'\b(ecss|parivartan)\b', title, re.I):
            scheme = {'title': title, 'canonical_id': 'hdfc-ecss-ug'}
            if application_key(scheme) in tracker or (not cycle and (
                    any(item.get('canonical_id') == 'hdfc-ecss-ug' for item in live)
                    or any(k.startswith('hdfc-ecss-ug:') for k in tracker))):
                continue
        if (classify_tier(check_eligibility(title)) == 'not_applicable'
                or scheme_review_reason({'title': title, 'link': url}, PROFILE)
                or re.search(r'\b(?:disabilities|disability|pwd|for women|for girls)\b', title, re.I)):
            continue
        urls.add(url)
        titles.add(programme_key(title))
        candidates.append((title, url))
    candidates.sort(key=lambda pair: not re.search(r'engineer|b\.?\s?tech|undergraduate', pair[0], re.I))
    return candidates[:4]


def format_scholarship_message(scholarships, diagnostics=None, *, discovery=(), stale=(), programme_note=""):
    live = [s for s in scholarships if s.get('provenance') != 'saved_lead']
    saved = [s for s in scholarships if s.get('provenance') == 'saved_lead']
    now = now_ist()
    today = now.date()

    tracker = load_applications(os.getenv('PIKA_SCHOLARSHIP_APPLICATIONS', ''))
    groups = {key: [] for key in ('lead', 'review', 'unknown', 'renewal', 'excluded', 'tracked')}
    for item in live:
        decision = decide(item, PROFILE, tracker or {}, today, scheme_review_reason(item, PROFILE))
        groups[decision.group].append((item, decision.reason))
    actionable = [dict(item, eligibility=reason) for item, reason in groups['lead']]
    restricted = groups['review']
    renewals = [item for item, _ in groups['renewal']]
    excluded = groups['excluded']

    def priority(item):
        return (item.get('deadline') or '9999-12-31',
                item.get('canonical_id') != 'hdfc-ecss-ug',
                not re.search(r'technical degree|college|university|undergraduate', item['title'], re.I))

    actionable.sort(key=priority)
    renewals.sort(key=priority)
    restricted.sort(key=lambda pair: priority(pair[0]))
    leads = [s for s in saved if classify_tier(s['eligibility']) != 'not_applicable'
             and not separate_review_reason(s['title'], PROFILE)
             and (not s.get('deadline') or s['deadline'] >= today.isoformat())
             and not any(key.split(':')[0] == s.get('canonical_id') for key in (tracker or {}))] if not live else []
    lines = [f"⚡ *Pika Scholarship Report* — {now.strftime('%d %b %Y, %I:%M %p IST')}",
             f"{len(live)} source listings collected; {len(saved)} saved links. These are leads, not confirmed eligible matches.",
             'Eligibility requires private verification. No certificate possession is assumed.']
    # Keep raw profile values out of Actions logs and downloadable reports.
    if (not os.getenv('GITHUB_ACTIONS') and not os.getenv('GITHUB_EVENT_NAME')
            and os.getenv('PIKA_INCLUDE_PROFILE_DETAILS', '').casefold() == 'true'):
        lines.extend([f"CGPA: {PROFILE['cgpa']} | Category: {PROFILE['category']}",
                      f"Income: ₹{PROFILE['income']:,}/year | 12th: {PROFILE['marks_12th']}%"])

    warnings = [name + ': ' + status.replace('_', ' ') for name, status in (diagnostics or {}).items() if status != 'ok']
    missing = [key for key in ('degree', 'year', 'state', 'gender', 'branch') if not PROFILE.get(key)]
    if missing:
        lines.append('Incomplete matching profile. Missing fields — ' + ', '.join(missing) + '.')
    if tracker is None:
        lines.append('Application tracker configuration invalid. Reminders may repeat.')
    if diagnostics:
        lines.append(sources.coverage(diagnostics))
        providers = {}
        for route, status in diagnostics.items():
            providers.setdefault(route.split('/')[0], []).append(status)
        readable = sum('ok' in values for values in providers.values())
        lines.append(f'{readable}/{len(providers)} providers returned listings. '
                     'Guide links and cached references are separate.')
    expired = sum(reason == 'Listed deadline passed.' for _, reason in excluded)
    lines.append(f"General leads: {len(actionable)} | Special conditions: {len(restricted)} | "
                 f"Missing course evidence: {len(groups['unknown'])} | Renewals: {len(renewals)}")
    lines.append(f"Expired: {expired} | Other exclusions: {len(excluded) - expired} | "
                 f"Already tracked: {len(groups['tracked'])}")
    if warnings:
        lines.append('⚠️ Source coverage: ' + '; '.join(warnings))
        if any(w.startswith('Buddy4Study/') for w in warnings):
            lines.append('Check Buddy4Study manually for missed programmes. A guide is not an open application.')
    if programme_note:
        lines.extend(["", programme_note])
    lines.append(f'\n*Source listings needing eligibility review ({min(6, len(actionable))} shown)*')
    if not actionable:
        lines.append('Search incomplete. Unavailable sources may contain additional opportunities.'
                     if warnings else 'No general leads to review. Check any separate conditions below.')
    for s in actionable[:6]:
        description = s.get('description', '')
        if len(description) > 900:
            description = description[:850].rsplit(' ', 1)[0] + '… See source for full criteria.'
        lines.extend(['', deadline_label(s, today) + ' — ' + s['title'],
                      '   Award listed: ' + s.get('amount', 'Not verified'),
                      '   ' + s['eligibility'], '   ' + description,
                      '   ' + s.get('application_kind', 'Check fresh/renewal conditions'),
                      '   Source checked: ' + (s.get('checked_at') or 'Not checked')[:10],
                      '   ' + s['link']])
    if groups['unknown']:
        count = len(groups['unknown'])
        label = 'listing lacks' if count == 1 else 'listings lack'
        lines.append(f'\n{count} {label} course evidence. Check the official source before applying.')
        if any(item['source'] == 'NSP official scheme listing' for item, _ in groups['unknown']):
            lines.append(NSP_URL)
        unverified = [item for item, _ in groups['unknown'] if item['source'] == 'Buddy4Study']
        for item in unverified[:3]:
            lines.extend([item['title'], '   Check eligible courses and application cycle.', '   ' + item['link']])
    if restricted:
        lines.append('\n*Specific conditions to verify separately*')
        for item, reason in restricted[:6]:
            lines.extend([deadline_label(item, today) + ' — ' + item['title'], '   ' + reason, '   ' + item['link']])
    if renewals:
        lines.append('\n*Renewal only — existing award required*')
        for item in renewals[:3]:
            label = 'NSP directory (specification unavailable) — ' if item.get('missing_guide') else ''
            lines.extend([deadline_label(item, today) + ' — ' + item['title'], '   ' + label + item['link']])
    seen = {programme_key(item['title']) for item in live + leads[:4]}
    if discovery:
        lines.append('\n*Buddy4Study guides — discovery only, openings unverified*')
        for topic, link in discovery:
            if '/article/' in link:
                lines.append(topic + ' — ' + link)
        candidates = guide_candidates(discovery, live + leads[:4], tracker or {}, today)
        if candidates:
            lines.append('\n*Programmes mentioned in guides — verify current cycle and eligibility*')
            for title, link in candidates:
                seen.add(programme_key(title))
                lines.extend([title, '   ' + link])
            lines.append('Check year of study, admission route, income ceiling and deadline on each programme page.')
    references = []
    for row in stale:
        title = programme_key(row['title'])
        if title not in seen and application_key(row) not in (tracker or {}):
            references.append(f"{row['title']} (last seen {row['day']})")
            seen.add(title)
    if references:
        lines.append('\n*Stale references — verify availability and dates before relying on these*')
        lines.extend(references[:4])
    if leads:
        lines.append(f'\n*Saved discovery links ({min(4, len(leads))} shown) — current status unverified*')
        for s in leads[:4]:
            lines.extend([s['title'], '   ' + s['eligibility'], '   ' + s['link']])
    if excluded:
        lines.append('\n*Closed / stated eligibility conflicts*')
        for item, reason in excluded[:4]:
            lines.append(item['title'] + ' — ' + reason)
    lines.extend(['', 'Next: read official conditions, confirm the correct application cycle and required documents, then decide whether to apply.',
                  'Award amounts, selection and full personal eligibility are not guaranteed.', '— Pika ⚡ ({{PLATFORM}})'])
    return '\n'.join(lines)

if __name__ == '__main__':
    batches = [scrape_buddy4study(), scrape_nsp(), scrape_ecss()]
    diagnostics = {k: v for batch in batches for k, v in batch.diagnostics.items()}
    items = deduplicate([s for batch in batches for s in batch] + get_known_scholarships())
    print(format_scholarship_message(items, diagnostics, discovery=batches[0].discovery))
