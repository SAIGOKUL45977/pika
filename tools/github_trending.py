# Pika — GitHub Trending AI Projects
# Finds top trending AI/ML repos daily
# Now with: shared session, retry-with-backoff, and
# descriptions that truncate on a word boundary instead of
# a hard character cut — confirmed against a real production
# message that cut off mid-word ("...single Ema").

import sys, os
sys.path.append(os.path.dirname(os.path.dirname(__file__)))
sys.path.append(os.path.dirname(__file__))

import requests
import base64
import re
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from tools.time_utils import now_ist
from tools.http_utils import fetch_with_retry
from tools.collection_health import CollectionItems

# Shared session — reuses TCP connections across every request
# this file makes, instead of opening a fresh connection each time.
SESSION = requests.Session()


def sanitize_for_telegram(text):
    """
    Strip characters that Telegram's Markdown parser treats as
    formatting entities (*, _, `, [, ]). Scraped text from GitHub
    can contain an unmatched one of these, which makes Telegram
    reject the entire message with a 'can't find end of the
    entity' error. Since this is repo names/descriptions, not
    content where we actually want bold/italic, stripping is
    safer than trying to escape and re-balance them.
    """
    if not text:
        return text
    for ch in ("*", "_", "`", "[", "]"):
        text = text.replace(ch, "")
    return text.strip()


def truncate_at_word(text, max_len=120):
    """
    A hard text[:max_len] slice can land mid-word — confirmed in a
    real Slack message that ended "...just from a single Ema" because
    the 121st character fell inside "Email". This instead cuts back
    to the last whitespace before the limit and marks the cut with
    an ellipsis, so it's also visually obvious the text was shortened.
    """
    if not text or len(text) <= max_len:
        return text
    cut = text[:max_len]
    last_space = cut.rfind(" ")
    if last_space > 0:
        cut = cut[:last_space]
    return cut.rstrip(" ,.;:-") + "…"


def fetch_github_trending():
    print("🔥 Pika fetching GitHub Trending AI projects...")

    urls = [
        "https://github.com/trending/python?since=daily",
        "https://github.com/trending?since=daily&spoken_language_code=en",
    ]

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }

    AI_KEYWORDS = [
        "ai", "ml", "machine learning", "deep learning", "llm",
        "gpt", "neural", "transformer", "diffusion", "agent",
        "langchain", "ollama", "stable diffusion", "computer vision",
        "nlp", "data science", "pytorch", "tensorflow", "hugging"
    ]

    projects = []
    diagnostics = {}

    for url in urls:
        try:
            response = fetch_with_retry(SESSION, url, headers=headers, timeout=15)
            soup = BeautifulSoup(response.text, "html.parser")

            repo_cards = soup.find_all("article", class_="Box-row")
            diagnostics[url] = "ok" if repo_cards else "no_readable_listings"

            for card in repo_cards:
                try:
                    name_tag = card.find("h2")
                    if not name_tag:
                        continue
                    full_name = name_tag.get_text(separator="/", strip=True)
                    full_name = " / ".join([p.strip() for p in full_name.split("/") if p.strip()])

                    desc_tag = card.find("p")
                    description = desc_tag.text.strip() if desc_tag else "No description"

                    stars_today = "N/A"
                    for span in card.find_all("span"):
                        if "stars today" in span.text.lower():
                            stars_today = span.text.strip()
                            break

                    star_tag = card.find("a", href=lambda h: h and "stargazers" in str(h))
                    total_stars = star_tag.text.strip() if star_tag else "N/A"

                    lang_tag = card.find("span", itemprop="programmingLanguage")
                    language = lang_tag.text.strip() if lang_tag else "Unknown"

                    link_tag = name_tag.find("a")
                    link = "https://github.com" + link_tag["href"] if link_tag else "https://github.com/trending"

                    combined = (full_name + " " + description).lower()
                    is_ai = any(re.search(r'\b' + re.escape(kw) + r'\b', combined) for kw in AI_KEYWORDS)

                    if is_ai:
                        projects.append({
                            "name": sanitize_for_telegram(full_name),
                            "description": truncate_at_word(sanitize_for_telegram(description), 120),
                            "stars_today": stars_today,
                            "total_stars": total_stars,
                            "language": language,
                            "link": link
                        })

                except Exception as e:
                    print(f"⚠️ Skipped one repo card: {e}")
                    continue

        except Exception:
            diagnostics[url] = 'unavailable'
            print('⚠️ GitHub source unavailable')
            continue

    # Deduplicate by name
    seen = set()
    unique = []
    for p in projects:
        if p["name"] not in seen:
            seen.add(p["name"])
            unique.append(p)

    return CollectionItems([enrich_repository(p) for p in unique[:5]], diagnostics)


def enrich_repository(project):
    """Read public GitHub metadata/README; never install or execute repository code."""
    project = dict(project)
    path = urlparse(project['link']).path.strip('/')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', path):
        return project
    readme = ''
    project.update(readme_status='unavailable', license='Not verified', updated='Not verified')
    try:
        meta = fetch_with_retry(SESSION, 'https://api.github.com/repos/' + path,
                                timeout=8, max_retries=1).json()
        if not isinstance(meta, dict):
            raise ValueError('Unexpected metadata response')
        license_info = meta.get('license')
        project['license'] = (license_info.get('spdx_id') if isinstance(license_info, dict) else None) or 'Not specified'
        project['updated'] = str(meta.get('pushed_at') or 'Not verified')[:10]
        if meta.get('archived'):
            project['maintenance_note'] = 'Archived: expect limited maintenance.'
    except (requests.RequestException, ValueError, TypeError):
        pass
    try:
        payload = fetch_with_retry(SESSION, 'https://api.github.com/repos/' + path + '/readme',
                                   timeout=8, max_retries=1).json()
        if not isinstance(payload, dict):
            raise ValueError('Unexpected README response')
        if payload.get('encoding') == 'base64':
            readme = base64.b64decode(payload.get('content', ''), validate=False).decode('utf-8')[:50000]
            project['readme_status'] = 'read' if readme.strip() else 'unavailable'
    except (requests.RequestException, ValueError, TypeError, UnicodeError):
        pass
    text = (project.get('description', '') + ' ' + readme).lower()
    if re.search(r'\b(rag|retrieval|embedding)\b', text):
        angle = 'Study document retrieval for a small question-answering app.'
    elif any(x in text for x in ('agent', 'tool calling', 'tool-calling')):
        angle = 'Trace one tool call and compare its control flow with Pika.'
    elif any(x in text for x in ('train', 'finetun', 'fine-tun', 'inference')):
        angle = 'Explore the model-running workflow before trying training.'
    else:
        angle = 'Identify one feature you could explain or adapt in a small project.'
    project['learning_angle'] = angle
    requirements = []
    for pattern, label in ((r'\bpython\b', 'Python'), (r'\b(node|npm|pnpm)\b', 'Node.js'),
                           (r'\bdocker\b', 'Docker'), (r'\b(cuda|gpu|vram)\b', 'GPU requirements to check')):
        if re.search(pattern, text):
            requirements.append(label)
    project['prerequisites'] = ', '.join(requirements) or 'Not established from the retrieved README'
    project['cost_note'] = ('API credentials/provider charges may apply; check README and provider pricing.'
                            if re.search(r'api.?key|openai|anthropic|gemini', text)
                            else 'Running costs and hardware needs are not verified.')
    return project


def format_github_message(projects):
    today = now_ist().strftime("%d %b %Y, %I:%M %p IST")

    if not projects:
        return (
            f"⚡ *Pika GitHub Trending* — {today}\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "No AI/ML trending repos found today.\n"
            "━━━━━━━━━━━━━━━━━━━━━\n"
            "— Pika ⚡ ({{PLATFORM}})"
        )

    msg = f"⚡ *Pika GitHub Trending AI* — {today}\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━\n"
    msg += f"🔥 Top {len(projects)} Trending AI/ML Projects Today:\n\n"

    for i, p in enumerate(projects, 1):
        msg += f"{i}. *{p['name']}*\n"
        msg += f"   📝 {p['description']}\n"
        msg += f"   ⭐ {p['total_stars']} total | 📈 {p['stars_today']}\n"
        msg += f"   💻 {p['language']}\n"
        msg += f"   Learning angle (suggested): {p.get('learning_angle', 'Read the README and trace one feature.')}\n"
        msg += f"   Prerequisites mentioned: {p.get('prerequisites', 'Not verified')}\n"
        msg += f"   {p.get('cost_note', 'Costs and limitations need review.')}\n"
        msg += f"   License: {p.get('license', 'Not verified')} | Last push: {p.get('updated', 'Not verified')}\n"
        msg += f"   README: {p.get('readme_status', 'unavailable')}; code and safety not audited.\n"
        if p.get('maintenance_note'):
            msg += f"   {p['maintenance_note']}\n"
        msg += "   Next: read setup and one example; check requirements before running it.\n"
        msg += f"   🔗 {p['link']}\n\n"

    msg += "━━━━━━━━━━━━━━━━━━━━━\n"
    msg += "— Pika ⚡ ({{PLATFORM}})"
    return msg


# Standalone reads are previews. Production delivery belongs to main.py.
if __name__ == "__main__":
    print(format_github_message(fetch_github_trending()))
