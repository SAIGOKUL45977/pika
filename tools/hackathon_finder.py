# Pika — Hackathon Finder
# Monitors Devfolio, HackerEarth, Unstop daily
# Alerts you before registration closes
# Now with: shared session, retry-with-backoff,
# visible per-item error logging, and real lifecycle
# classification (OPEN / CLOSING_SOON / EXPIRED /
# DATE_UNKNOWN / RECURRING) instead of ever presenting
# a stale or unverified date as if it were current.

import re
import requests
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup
from datetime import datetime
import sys, os
sys.path.append(os.path.dirname(os.path.dirname(__file__)))
sys.path.append(os.path.dirname(__file__))
from tools.time_utils import now_ist
from tools.http_utils import fetch_with_retry
from tools.collection_health import tracked_collection

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

# Shared session — reuses TCP connections across every request
# this file makes, instead of opening a fresh connection each time.
SESSION = requests.Session()

AI_KEYWORDS = [
    "ai", "ml", "machine learning", "data science",
    "deep learning", "nlp", "computer vision",
    "artificial intelligence", "data", "analytics",
    "cloud", "aws", "python", "technology",
    "generative ai", "genai", "llm", "llms", "rag", "agentic",
    "software development", "web development", "full stack", "full-stack",
    "innovation", "smart", "intelligent", "neural"
]

JUNK_TITLES = [
    "host your own",
    "create your own",
    "organize your",
    "for companies",
    "recruit",
    "enterprise",
    "for businesses"
]

# Placeholder values scrapers fall back to when a real figure can't be
# found. These must never be shown to the user verbatim — they read like
# real data but mean "we don't actually know."
PLACEHOLDER_VALUES = {"check website", "", "n/a", "tbd", "none"}


def _clean_prize(prize):
    """Never display a literal placeholder prize value."""
    if not prize or str(prize).strip().lower() in PLACEHOLDER_VALUES:
        return "Not listed — check official page"
    return prize


def _team_size(text):
    match = re.search(r"\b(?:team size|team members)\s*[:|\-]?\s*(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\b", text, re.I)
    if not match:
        return "Not stated"
    lo, hi = match.groups()
    if not int(lo) or (hi and int(hi) < int(lo)):
        return "Not stated"
    return f"{lo}–{hi}" if hi else lo


def _card_topics(card):
    # Avoid borrowing topics from neighbouring events in a list wrapper.
    if len(card.find_all(["h2", "h3", "h4"], limit=2)) > 1:
        return ""
    return " ".join(node.get_text(" ", strip=True) for node in
                    card.select("p, [class*='tag'], [class*='theme'], [class*='track'], [class*='skill']"))[:400]


@tracked_collection('Devfolio')
def scrape_devfolio():
    print("🔍 Checking Devfolio...")
    hackathons = []

    try:
        url = "https://devfolio.co/hackathons"
        response = fetch_with_retry(SESSION, url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(response.text, "html.parser")

        cards = (
            soup.find_all("div", class_=lambda c: c and "hackathon" in c.lower()) or
            soup.find_all("div", class_=lambda c: c and "card" in c.lower()) or
            soup.find_all("article")
        )

        for card in cards[:10]:
            try:
                title_tag = card.find(["h2", "h3", "h4", "a"])
                title = title_tag.get_text(" ", strip=True) if title_tag else ""
                if not title or len(title) < 5:
                    continue

                link_tag = card.find("a", href=True)
                link = ""
                if link_tag:
                    href = link_tag["href"]
                    link = href if href.startswith("http") else "https://devfolio.co" + href
                if not link:
                    link = "https://devfolio.co/hackathons"

                desc_tag = card.find("p")
                description = desc_tag.get_text(strip=True)[:150] if desc_tag else "See link for details"

                hackathons.append({
                    "title": title[:100],
                    "topic_text": _card_topics(card),
                    "description": description,
                    "prize": "Check website",
                    "deadline": "Check website",
                    "team_size": _team_size(card.get_text(" ", strip=True)),
                    "link": link,
                    "source": "Devfolio",
                    "urgent": False
                })
            except Exception as e:
                print(f"⚠️ Skipped one Devfolio card: {e}")
                continue

    except Exception:
        raise

    return hackathons


@tracked_collection('HackerEarth')
def scrape_hackerearth():
    print("🔍 Checking HackerEarth...")
    hackathons = []

    try:
        url = "https://www.hackerearth.com/challenges/hackathon/"
        response = fetch_with_retry(SESSION, url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(response.text, "html.parser")

        cards = (
            soup.find_all("div", class_=lambda c: c and "challenge" in c.lower()) or
            soup.find_all("div", class_=lambda c: c and "card" in c.lower()) or
            soup.find_all("article")
        )

        for card in cards[:10]:
            try:
                title_tag = card.find(["h2", "h3", "h4", "a"])
                title = title_tag.get_text(" ", strip=True) if title_tag else ""
                if not title or len(title) < 5:
                    continue

                if any(junk in title.casefold() for junk in JUNK_TITLES):
                    continue
                link = ""
                for anchor in card.select("a[href]"):
                    candidate = urljoin(url, anchor["href"].strip())
                    parsed = urlsplit(candidate)
                    if (parsed.scheme == "https" and parsed.hostname in {"www.hackerearth.com", "hackerearth.com"}
                            and not parsed.username and not parsed.password
                            and parsed.path.rstrip("/") not in {"", "/challenges", "/challenges/hackathon"}):
                        link = candidate
                        break
                if not link:
                    continue

                prize_tag = card.find(string=lambda s: s and ("₹" in s or "$" in s or "prize" in s.lower()))
                prize = prize_tag.strip()[:50] if prize_tag else "Check website"

                hackathons.append({
                    "title": title[:100],
                    "topic_text": _card_topics(card),
                    "description": "HackerEarth hackathon — check link for details",
                    "prize": prize,
                    "deadline": "Check website",
                    "team_size": _team_size(card.get_text(" ", strip=True)),
                    "link": link,
                    "source": "HackerEarth",
                    "urgent": False
                })
            except Exception as e:
                print(f"⚠️ Skipped one HackerEarth card: {e}")
                continue

    except Exception:
        raise

    return hackathons


@tracked_collection('Unstop')
def scrape_unstop():
    """
    Unstop's main /hackathons page serves its listing via JS-rendered
    content that BeautifulSoup can't see, so this targeted the wrong
    HTML for a long time and silently returned nothing. The /amp page
    is server-rendered and exposes each listing as a single <a> tag
    whose text is a pipe-joinable string of title / stats / "N days
    left". That string is parsed directly instead of relying on a
    CSS class name that Unstop can rename at any time.
    """
    print("🔍 Checking Unstop...")
    hackathons = []

    try:
        url = "https://unstop.com/hackathons/amp"
        response = fetch_with_retry(SESSION, url, headers=HEADERS, timeout=15)
        soup = BeautifulSoup(response.text, "html.parser")

        seen_links = set()

        for event_link in soup.find_all("a", href=True):
            href = event_link.get("href", "").strip()

            if not href.startswith("/hackathons/"):
                continue

            link = "https://unstop.com" + href

            if link in seen_links:
                continue
            seen_links.add(link)

            try:
                text = event_link.get_text(" | ", strip=True)
                if not text:
                    continue

                parts = [p.strip() for p in text.split("|") if p.strip()]

                if parts and parts[0].lower() == "hackathons":
                    parts = parts[1:]

                days_left = None
                for i, part in enumerate(parts):
                    inline = _DAYS_LEFT_RE.fullmatch(part)
                    if inline:
                        days_left = int(inline[1])
                        break
                    if part.isdigit() and i + 1 < len(parts):
                        next_part = parts[i + 1].lower()
                        if (next_part in ("day left", "days left") or
                                (next_part in ("day", "days") and i + 2 < len(parts)
                                 and parts[i + 2].lower() == "left")):
                            days_left = int(part)
                            break

                title_parts = []
                prize = "Check website"
                for part in parts:
                    lower = part.lower()

                    if re.fullmatch(r'(?:₹|\$|INR\s*)[\d,]+(?:\.\d+)?', part, re.I):
                        prize = part
                        continue
                    if part.isdigit():
                        continue
                    if lower in {
                        "registered", "undergraduate", "postgraduate",
                        "all", "posted", "impressions", "day", "days", "left",
                    }:
                        continue
                    if "days left" in lower or "day left" in lower:
                        continue
                    if lower.startswith("+") and lower[1:].isdigit():
                        continue
                    if "ist" in lower and ("'" in part or ":" in part):
                        continue

                    title_parts.append(part)

                title = title_parts[0] if title_parts else ""

                if not title or len(title) < 5:
                    continue

                if days_left is not None:
                    deadline = f"{days_left} day{'s' if days_left != 1 else ''} left"
                    urgent = days_left <= 7
                else:
                    deadline = "Check website"
                    urgent = False

                hackathons.append({
                    "title": title[:100],
                    "topic_text": " ".join(title_parts[1:])[:400],
                    "description": "Unstop hackathon — check link for details",
                    "prize": prize[:50],
                    "deadline": deadline,
                    "team_size": _team_size(text),
                    "link": link,
                    "source": "Unstop",
                    "urgent": urgent
                })

            except Exception as e:
                print(f"⚠️ Skipped one Unstop event: {e}")
                continue

    except Exception:
        raise

    print(f"✅ Unstop: {len(hackathons)} hackathons found")
    return hackathons


def get_known_hackathons():
    """
    Saved discovery links. These records do not establish current editions,
    registration, prizes, deadlines or personal eligibility. The formatter keeps
    them separate from source listings and does not repeat saved prize claims.
    """
    leads = [
        {
            "title": "Smart India Hackathon (SIH) 2026",
            "description": "India's biggest hackathon by AICTE. Open to all UG students. Team of 6. AI/ML themes available.",
            "prize": "₹1,00,000 per winning team",
            "deadline": "Expected Aug–Sep 2026 (official date pending)",
            "team_size": "6 members",
            "link": "https://www.sih.gov.in",
            "source": "AICTE India",
            "urgent": False
        },
        {
            "title": "Google Solution Challenge 2026",
            "description": "Build solutions using Google tech for UN Sustainable Development Goals. Individual or team.",
            "prize": "Global recognition + prizes",
            "deadline": "Expected Jan 2026 submission window",
            "team_size": "1-4 members",
            "link": "https://developers.google.com/community/gdsc-solution-challenge",
            "source": "Google",
            "urgent": False
        },
        {
            "title": "Microsoft Imagine Cup 2026",
            "description": "Global student tech competition. AI/ML category perfect for AI&DS students.",
            "prize": "USD $100,000 grand prize",
            "deadline": "Expected Jan–Feb 2026 (official date pending)",
            "team_size": "1-3 members",
            "link": "https://imaginecup.microsoft.com",
            "source": "Microsoft",
            "urgent": False
        },
        {
            "title": "HackerEarth ML Challenge",
            "description": "Monthly machine learning competitions. Great for AI&DS portfolio building.",
            "prize": "₹25,000 – ₹1,00,000",
            "deadline": "Monthly in 2026 (rolling deadlines)",
            "team_size": "Solo",
            "link": "https://www.hackerearth.com/challenges/hackathon/",
            "source": "HackerEarth",
            "urgent": False
        },
        {
            "title": "Devfolio Open Source Hackathons",
            "description": "Multiple AI/Web3/Open source hackathons running year round for Indian students.",
            "prize": "Varies per hackathon",
            "deadline": "Multiple 2026 deadlines (event-specific)",
            "team_size": "2-4 members",
            "link": "https://devfolio.co/hackathons",
            "source": "Devfolio",
            "urgent": False
        },
        {
            "title": "Unstop Data Science Challenge",
            "description": "Regular data science and AI competitions open to B.Tech students across India.",
            "prize": "₹10,000 – ₹50,000",
            "deadline": "Rolling 2026 competition deadlines",
            "team_size": "Not stated",
            "link": "https://unstop.com/hackathons",
            "source": "Unstop",
            "urgent": False
        },
        {
            "title": "AWS DeepRacer Student League",
            "description": "Reinforcement learning competition using AWS. Your AWS cert gives you a head start!",
            "prize": "AWS credits + recognition",
            "deadline": "Ongoing in 2026 (season schedule by AWS)",
            "team_size": "Solo",
            "link": "https://student.deepracer.com",
            "source": "AWS",
            "urgent": False
        },
        {
            "title": "Kaggle Competitions",
            "description": "Global ML competitions. Winning or placing well = huge resume boost for AI&DS students.",
            "prize": "USD $10,000 – $100,000+",
            "deadline": "Multiple ongoing deadlines in 2026",
            "team_size": "Not stated",
            "link": "https://www.kaggle.com/competitions",
            "source": "Kaggle",
            "urgent": False
        },
        {
            "title": "NASSCOM AI Gamechangers",
            "description": "AI innovation challenge for Indian students and startups. Relevant for AI&DS branch.",
            "prize": "Recognition + mentorship",
            "deadline": "2026 cycle date not announced",
            "team_size": "Team",
            "link": "https://nasscom.in",
            "source": "NASSCOM",
            "urgent": False
        },
        {
            "title": "IIT Bombay Techfest Hackathon",
            "description": "Annual hackathon at Asia's largest science festival. Multiple AI/tech tracks.",
            "prize": "₹50,000 – ₹2,00,000",
            "deadline": "Expected Nov–Dec 2026 registration window",
            "team_size": "2-4 members",
            "link": "https://techfest.org",
            "source": "IIT Bombay",
            "urgent": False
        },
    ]
    for lead in leads:
        lead['provenance'] = 'saved_lead'
    return leads


def event_key(row):
    return ' '.join(re.sub(r'[-–—:]+', ' ', row['title'].casefold()).split())


def event_identity(row):
    link = row.get("link", "").split("#")[0].split("?")[0].rstrip("/")
    if link in {"https://devfolio.co/hackathons", "https://unstop.com/hackathons",
                "https://www.hackerearth.com/challenges/hackathon"}:
        return ""
    return link


def filter_ai_relevant(hackathons, rejected=None):
    """Keep only AI/tech relevant hackathons"""
    filtered = []
    for h in hackathons:
        combined = (h["title"] + " " + h["description"]).lower()
        is_junk = any(j in combined for j in JUNK_TITLES)
        topics = combined + " " + h.get("topic_text", "").lower()
        topics = re.sub(r"[-_–—/\s]+", " ", topics)
        is_ai = any(re.search(r'\b' + re.escape(kw) + r'\b', topics) for kw in AI_KEYWORDS)
        if is_ai and not is_junk:
            filtered.append(h)
        elif rejected is not None and h.get("provenance") != "saved_lead":
            rejected.append((h, "promotional text" if is_junk else "no topic match"))
    if rejected is not None:
        titles = {event_key(row) for row in filtered}
        links = {event_identity(row) for row in filtered} - {""}
        unique = []
        for row, reason in rejected:
            key, link = event_key(row), event_identity(row)
            if key in titles or (link and link in links):
                continue
            titles.add(key)
            links.add(link)
            unique.append((row, reason))
        rejected[:] = unique
    return filtered


def deduplicate(hackathons):
    """Prefer live listings and usable dates. Keep edition numbers and tracks."""
    best = {}
    for h in hackathons:
        key = event_key(h)
        status = classify_hackathon_status(h)
        rank = (h.get('provenance') != 'saved_lead',
                status in (STATUS_OPEN, STATUS_CLOSING_SOON),
                status == STATUS_CLOSING_SOON,
                status == STATUS_EXPIRED)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, h)
    return [row for _, row in best.values()]


# Status constants
STATUS_OPEN = "OPEN"
STATUS_CLOSING_SOON = "CLOSING_SOON"
STATUS_EXPIRED = "EXPIRED"
STATUS_DATE_UNKNOWN = "DATE_UNKNOWN"
STATUS_RECURRING = "RECURRING"

STATUS_LABEL = {
    STATUS_OPEN: "🟢 STATUS: OPEN",
    STATUS_CLOSING_SOON: "🟠 STATUS: CLOSING_SOON",
    STATUS_EXPIRED: "🔴 STATUS: EXPIRED",
    STATUS_DATE_UNKNOWN: "⚪ STATUS: DATE_UNKNOWN",
    STATUS_RECURRING: "🔁 STATUS: RECURRING",
}

_RECURRING_KEYWORDS = [
    "rolling",
    "ongoing",
    "recurring",
    "monthly",
    "multiple ongoing",
    "multiple 2026 deadlines",
]

# Phrases that contain something that looks like a date but explicitly
# say it is only expected/unverified. These must never be parsed as a
# real deadline, and must never default to OPEN just because no keyword
# screamed "unknown" loudly enough.
_UNKNOWN_KEYWORDS = [
    "check website",
    "expected",
    "official date pending",
    "not officially announced",
    "date not announced",
    "dates pending",
    "timeline should be verified",
    "verify when announced",
    "to be verified",
]

_DAYS_LEFT_RE = re.compile(r"(\d+)\s*days?\s*left", re.IGNORECASE)

_DATE_FORMATS = [
    "%d %b %Y",
    "%d %B %Y",
    "%d %b %y",
    "%d %B %y",
]


def classify_hackathon_status(hackathon):
    """
    Classify a hackathon based on its deadline text.

    Statuses:
      OPEN          - a real deadline more than 7 days away
      CLOSING_SOON  - a real deadline within the next 7 days
      EXPIRED       - a real deadline that has already passed
      DATE_UNKNOWN  - no reliable date is available (prose like
                      "Expected ..." counts as unreliable, never
                      as a real date)
      RECURRING     - a rolling/ongoing opportunity with no single
                      deadline to measure against

    This never guesses: anything it can't parse confidently into a
    real date becomes DATE_UNKNOWN, never OPEN.
    """
    deadline = str(hackathon.get("deadline", "")).strip()

    if not deadline:
        return STATUS_DATE_UNKNOWN

    lower = deadline.lower()

    if any(keyword in lower for keyword in _RECURRING_KEYWORDS):
        return STATUS_RECURRING

    if any(keyword in lower for keyword in _UNKNOWN_KEYWORDS):
        return STATUS_DATE_UNKNOWN

    # Relative form used by the Unstop /amp scraper, e.g. "5 days left"
    days_match = _DAYS_LEFT_RE.search(lower)
    if days_match:
        days_remaining = int(days_match.group(1))
        return STATUS_CLOSING_SOON if days_remaining <= 7 else STATUS_OPEN

    deadline_date = None
    for date_format in _DATE_FORMATS:
        try:
            deadline_date = datetime.strptime(deadline, date_format).date()
            break
        except ValueError:
            continue

    if deadline_date is None:
        return STATUS_DATE_UNKNOWN

    today = now_ist().date()
    days_remaining = (deadline_date - today).days

    if days_remaining < 0:
        return STATUS_EXPIRED
    if days_remaining <= 7:
        return STATUS_CLOSING_SOON
    return STATUS_OPEN


def _display_deadline(hackathon, status):
    """
    Never show a raw placeholder/prose deadline that classify_hackathon_status
    has already determined isn't a real, current date.
    """
    if status == STATUS_DATE_UNKNOWN:
        return "Not confirmed yet — verify on official page"
    return hackathon.get("deadline", "Not listed")


def format_hackathon_message(hackathons, collected=None, rejected=()):
    today = now_ist().strftime("%d %b %Y, %I:%M %p IST")
    live = [h for h in hackathons if h.get('provenance') != 'saved_lead']
    saved = [h for h in hackathons if h.get('provenance') == 'saved_lead']
    order = {STATUS_CLOSING_SOON: 0, STATUS_OPEN: 1, STATUS_DATE_UNKNOWN: 2,
             STATUS_RECURRING: 3, STATUS_EXPIRED: 4}
    live.sort(key=lambda h: order[classify_hackathon_status(h)])
    shown, leads = live[:8], saved[:3]
    lines = [f"⚡ *Pika Hackathon Report* — {today}",
             f"{len(shown)} source listings + {len(leads)} saved discovery leads shown.",
             "Listing status is inferred from source deadline text; eligibility and organizer details need review."]
    if collected is not None:
        lines.append(f"Source funnel: {collected} collected, {len(live)} unique matches after expiry checks.")
    if not hackathons and not collected:
        lines.append('No listings collected; this does not establish that no events exist.')
    if collected and not live:
        lines.append("No source matches survived filtering. Saved leads are unverified.")
    for i, h in enumerate(shown, 1):
        status = classify_hackathon_status(h)
        lines.extend(['', f"{i}. *{h['title']}*", '   ' + STATUS_LABEL[status],
                      '   Source deadline: ' + _display_deadline(h, status),
                      '   ' + h.get('description', '')[:120],
                      '   Prize: ' + _clean_prize(h.get('prize')),
                      '   Team: ' + h.get('team_size', 'Not stated'),
                      '   Next: confirm registration, student/location rules and team requirements.',
                      '   ' + h['link'], '   Source: ' + h.get('source', 'Not stated')])
    if leads:
        lines.extend(['', '*Saved discovery leads — current event availability unverified*'])
        for h in leads:
            title = re.sub(r'\s*\b20\d{2}\b', '', h['title']).strip()
            lines.extend([title + ' — check current edition', h['link']])
    if len(live) > len(shown) or len(saved) > len(leads):
        lines.append(f"Matched {len(live)} source listings and {len(saved)} saved leads; report capped for review.")
    if rejected:
        lines.extend(["", "Preview only — rejected samples, not recommendations"])
        counts = {}
        for row, reason in rejected:
            source = row.get("source", "Unknown")
            if counts.get(source, 0) >= 2:
                continue
            counts[source] = counts.get(source, 0) + 1
            title = " ".join(row["title"].split())[:90]
            lines.append(f"{source} ({reason}) — {title}")
    return '\n'.join(lines) + '\n— Pika ⚡ ({{PLATFORM}})'


if __name__ == "__main__":
    from tools.slack_alert import send_to_slack

    print("⚡ Pika Hackathon Finder starting...")

    all_hackathons = []
    all_hackathons.extend(scrape_devfolio())
    all_hackathons.extend(scrape_hackerearth())
    all_hackathons.extend(scrape_unstop())
    all_hackathons.extend(get_known_hackathons())

    relevant = deduplicate(filter_ai_relevant(all_hackathons))

    # Never present an opportunity whose deadline has genuinely passed.
    before_expiry_filter = len(relevant)
    relevant = [h for h in relevant if classify_hackathon_status(h) != STATUS_EXPIRED]
    if before_expiry_filter != len(relevant):
        print(f"🗑️ Dropped {before_expiry_filter - len(relevant)} expired hackathon(s)")

    print(f"✅ Found {len(relevant)} relevant hackathons")

    message = format_hackathon_message(relevant)
    print(message)
    print("\nSending to Slack...")
    send_to_slack("#pika-hackathons", message)
    print("✅ Hackathon report sent!")
