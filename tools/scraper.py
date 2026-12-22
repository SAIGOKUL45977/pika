"""Internshala collection with explicit source and role-assessment diagnostics."""

import json
import os
from pathlib import Path
import re
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import sys
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(os.path.dirname(__file__))
from http_utils import fetch_with_retry
from internship_relevance import GROQ_MODEL, assess_internship, assessment_input
from tools.groq_recovery import AssessmentBudget
from time_utils import now_ist

SESSION = requests.Session()
SOURCE_URL = "https://internshala.com/internships/machine-learning,artificial-intelligence,data-science-internship"
SAMPLE_LIMIT = 100  # Parse the listing page before selecting candidates.
ASSESSMENT_LIMIT = 10  # Bound detail requests and model cost; disclose this limit.


@dataclass
class InternshipSearchResult:
    jobs: list = field(default_factory=list)
    diagnostics: dict = field(default_factory=dict)
    assessments: list = field(default_factory=list)

    @property
    def source_ok(self):
        return self.diagnostics.get("source_status") == "ok"


def _extract_location(card):
    for selector in ("a.location_link", "span.location", "span.locations",
                     "div.location_container", "div.row-1-item", "div.locations"):
        for node in card.select(selector):
            text = " ".join(node.get_text(" ", strip=True).split())
            lower = text.lower()
            if any(token in lower for token in ("remote", "work from home", "wfh")):
                return "Remote"
            if any(token in lower for token in ("start date", "duration", "stipend", "part time")):
                continue
            if len(text) >= 3:
                return text
    return "Not listed"


def _parse_card(card):
    title = card.find("h3") or card.find("a", class_="job-title-href")
    if title is None or not title.get_text(strip=True):
        raise ValueError("Missing title")
    link = None
    for node in card.find_all("a", href=True):
        candidate = urljoin("https://internshala.com", node["href"])
        parsed = urlparse(candidate)
        if (parsed.scheme == "https" and parsed.netloc == "internshala.com"
                and parsed.path.startswith("/internship/detail/")):
            link = candidate
            break
    if link is None:
        raise ValueError("Missing detail link")
    company = card.find("p", class_="company-name") or card.find("div", class_="company-name")
    stipend = card.find("span", class_="stipend") or card.find("div", class_="stipend_container")
    return {
        "title": title.get_text(" ", strip=True),
        "company": company.get_text(" ", strip=True) if company else "Not listed",
        "stipend": stipend.get_text(" ", strip=True) if stipend else "Not listed",
        "location": _extract_location(card), "link": link,
    }


def compensation_rank(job):
    pay = (job.get("pay_headline") or job.get("stipend") or "").casefold()
    if re.search(r"\bunpaid\b|\bno stipend\b", pay):
        return 0
    if re.search(r"(?:₹|inr\b|rs\.?)\s*[1-9]", pay):
        return 2
    return 1


def career_score(job):
    title = job.get('title', '').lower()
    if re.search(r'\b(software|backend|front.end|full.stack|python|machine learning|ai engineer|ai application)\b', title):
        return 3
    if re.search(r'\b(data science|data engineer|artificial intelligence|ai)\b', title):
        return 2
    return 1 if re.search(r'\b(analytics|analysis)\b', title) else 0


def _text(node):
    return ' '.join(node.get_text(' ', strip=True).split()) if node else ''


def _positive_terms(text, patterns):
    found = []
    for label, pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            if not re.search(r'\b(?:not|no|non)[ -]+(?:an?\s+)?$', text[:match.start()], re.I):
                found.append(label)
                break
    return ' / '.join(found)


def _work_mode(text):
    return _positive_terms(text, (
        ('Hybrid', r'\bhybrid\b'),
        ('Remote', r'\b(work from home|remote|wfh)\b'),
        ('In-office', r'\b(in[ -]office|on[ -]?site|work from office)\b'),
    ))


def _commitment(text):
    return _positive_terms(text, (('Part-time', r'\bpart[ -]time\b'),
                                  ('Full-time', r'\bfull[ -]time\b')))


def _listing_terms(role, job):
    # Only the primary header immediately before this role, never related-job cards.
    header = role.find_previous_sibling()
    if header is not None and 'individual_internship' not in header.get('class', []):
        header = None
    location_node = header.select_one('#location_names') if header else None
    location = _text(location_node) or job.get('location', 'Not listed')
    eligibility = _text(role.select_one('.who_can_apply'))
    header_mode, eligibility_mode = _work_mode(location), _work_mode(eligibility)
    header_time = _commitment(_text(header))
    eligibility_time = _commitment(eligibility)
    duration = ''
    if header:
        for item in header.select('.other_detail_item'):
            if _text(item.select_one('.item_heading')).casefold() == 'duration':
                duration = _text(item.select_one('.item_body'))
                break
    if not duration:
        match = re.search(r'\bduration of\s+(\d+(?:\.\d+)?\s+(?:days?|weeks?|months?|years?))\b', eligibility, re.I)
        duration = match.group(1) if match else ''

    # Additional information is separate from "Other requirements" and company text.
    heading = role.find(class_='section_heading', string=re.compile(r'^\s*Additional information\s*$', re.I))
    information = _text(heading.find_next_sibling()) if heading else ''
    def pay_component(label):
        match = re.search(r'\b' + label + r'\s*:\s*(.+?)(?=\b(?:Fixed pay|Incentive pay|Variable pay|Job offer)\s*:|$)',
                          information, re.I)
        return match.group(1).strip()[:200] if match else ''

    note = ''
    if header_mode and eligibility_mode and header_mode != eligibility_mode:
        note = (f'Work-mode wording differs: header/location says {header_mode}; '
                f'eligibility says {eligibility_mode}. Confirm required attendance.')
    commitment = eligibility_time or header_time
    if header_time and eligibility_time and header_time != eligibility_time:
        commitment = f'{header_time} (header); {eligibility_time} (eligibility) — confirm'
    attendance_node = location_node.select_one('.office_days_popover[data-popover_content]') if location_node else None
    return {
        'pay_headline': _text(header.select_one('.stipend')) if header else '',
        'pay_fixed': pay_component('Fixed pay'),
        'pay_incentive': pay_component('Incentive pay') or pay_component('Variable pay'),
        'work_location': location,
        'work_mode': header_mode,
        'eligibility_work_mode': eligibility_mode,
        'work_mode_note': note,
        'office_attendance': attendance_node.get('data-popover_content', '').strip()[:200] if attendance_node else '',
        'commitment': commitment,
        'duration': duration,
    }


def fetch_details(job):
    """Read public role evidence. A failed page never becomes an eligibility rejection."""
    try:
        with requests.Session() as session:
            response = fetch_with_retry(session, job['link'], timeout=6, max_retries=0)
        soup = BeautifulSoup(response.text, 'html.parser')
        role = soup.select_one('.internship_details')
        if role is None:
            return {'details_checked': False}
        description = role.select_one('.text-container')
        eligibility = role.select_one('.who_can_apply')
        additional = role.select_one('.additional_detail')
        skills_heading = role.select_one('.skills_heading')
        skills_section = skills_heading.find_next_sibling('div') if skills_heading else None
        skills = list(dict.fromkeys(x.get_text(' ', strip=True) for x in skills_section.select('.round_tabs'))) if skills_section else []
        deadline = soup.select_one('.apply_by')
        return {'details_checked': True,
                'description': description.get_text(' ', strip=True)[:1200] if description else '',
                'eligibility_text': ' '.join(x.get_text(' ', strip=True) for x in (eligibility, additional) if x)[:1000],
                'skills': ', '.join(skills[:10]) or 'Not stated',
                'deadline': deadline.get_text(' ', strip=True) if deadline else 'Not stated',
                'deadline_date': parse_deadline(deadline.get_text(' ', strip=True)) if deadline else None,
                **_listing_terms(role, job)}
    except requests.RequestException:
        return {'details_checked': False}


def parse_deadline(text):
    match = re.search(r'(\d{1,2})\s+([A-Za-z]{3,9})\s*[\x27’]?\s*(\d{2,4})\b', text)
    if not match:
        return None
    day, month, year = match.groups()
    year = '20' + year if len(year) == 2 else year
    for fmt in ('%d %b %Y', '%d %B %Y'):
        try:
            return datetime.strptime(f'{day} {month} {year}', fmt).date().isoformat()
        except ValueError:
            pass
    return None


def fit_notes(job):
    notes = []
    if not job.get('details_checked'):
        notes.append('Detail page unavailable; responsibilities and eligibility need review.')
    if re.search(r'\b(analytics|analysis)\b', job.get('title', ''), re.I) and career_score(job) < 3:
        notes.append('Adjacent to your engineering goal; check how much coding the role involves.')
    text = job.get('eligibility_text', '')
    graduation = re.search(r'(?:graduat\w*|batch|pass.?out)[^.;]{0,60}\b(20\d{2})\b', text, re.I)
    if graduation:
        notes.append('Graduation condition in listing: ' + graduation.group(0)[:100] + '; compare with your graduation year.')
    else:
        notes.append('Your graduation-year eligibility is not established.')
    if text:
        notes.append('Availability/eligibility: ' + ' '.join(text.split())[:240])
    if 'unpaid' in (job.get('pay_headline') or job.get('stipend', '')).lower():
        notes.append('Unpaid: assess mentorship, duties and time commitment before applying.')
    if job.get('work_mode_note'):
        notes.append(job['work_mode_note'])
    notes.append('Employer credibility and skill match are not independently verified.')
    return notes


def _assessment_record(job, assessment):
    # Keep exclusions reviewable without storing credentials, profile or raw responses.
    return {
        'trace_version': 1,
        'checked_at': now_ist().isoformat(),
        'listing_url': job['link'],
        'input': assessment_input(job),
        'model': GROQ_MODEL,
        'decision': assessment.decision,
        'outcome': assessment.outcome,
        'reason': assessment.reason,
        'evidence_source': assessment.evidence_source,
        'reason_truncated': assessment.reason_truncated,
        'validation_issue': assessment.validation_issue,
        'finish_reason': assessment.finish_reason,
        'completion_tokens': assessment.completion_tokens,
        'request_diagnostics': assessment.request_diagnostics,
    }


def search_internshala(seen_links=()):
    diagnostics = {
        "source_status": "ok", "cards_found": 0, "cards_sampled": 0,
        "parsed": 0, "parse_errors": 0, "relevant": 0,
        "not_relevant": 0, "needs_review": 0, "model": GROQ_MODEL,
        "ai_outcomes": {}, "finish_reasons": {}, "completion_tokens": 0,
        "validation_issues": {}, "reasons_truncated": 0,
    }
    result = InternshipSearchResult(diagnostics=diagnostics)
    try:
        response = fetch_with_retry(SESSION, SOURCE_URL, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
        }, timeout=10)
    except Exception as error:
        diagnostics["source_status"] = "fetch_failed"
        print(f"⚠️ Internship collection failed ({type(error).__name__})")
        return result

    cards = BeautifulSoup(response.text, "html.parser").find_all("div", class_="individual_internship")
    diagnostics["cards_found"] = len(cards)
    diagnostics["cards_sampled"] = min(len(cards), SAMPLE_LIMIT)
    if not cards:
        # An empty/challenge/changed page is not proof that no opportunities exist.
        diagnostics["source_status"] = "no_cards"
    candidates, seen = [], set()
    for card in cards[:SAMPLE_LIMIT]:
        try:
            job = _parse_card(card)
        except (AttributeError, TypeError, ValueError):
            diagnostics["parse_errors"] += 1
            continue
        diagnostics["parsed"] += 1
        if job["link"] not in seen:
            candidates.append(job)
            seen.add(job["link"])
    seen_links = set(seen_links)
    candidates.sort(key=lambda job: (job['link'] not in seen_links, career_score(job), compensation_rank(job)), reverse=True)
    candidates = candidates[:ASSESSMENT_LIMIT]
    diagnostics.update(assessed=0, detail_ok=0, detail_failed=0, expired=0,
                       assessment_limit=ASSESSMENT_LIMIT)
    # One requests.Session per detail worker; do not concurrently mutate SESSION.
    with ThreadPoolExecutor(max_workers=4) as pool:
        details = list(pool.map(fetch_details, candidates))
    outcomes, finishes, validation_issues = Counter(), Counter(), Counter()
    budget = AssessmentBudget()
    diagnostics.update(prompt_tokens=0, total_tokens=0, api_attempts=0,
                       rate_limit_responses=0, rate_limit_recoveries=0)
    for job, detail in zip(candidates, details):
        job.update(detail)
        diagnostics["detail_ok" if detail.get("details_checked") else "detail_failed"] += 1
        if job.get('deadline_date') and job['deadline_date'] < now_ist().date().isoformat():
            diagnostics['expired'] += 1
            continue
        job["fit_notes"] = fit_notes(job)
        assessment = assess_internship(job, budget=budget)
        record = _assessment_record(job, assessment)
        result.assessments.append(record)
        # JSON keeps embedded newlines/control characters escaped in the run log.
        print('Internship assessment review: ' + json.dumps(record, sort_keys=True))
        diagnostics["assessed"] += 1
        diagnostics[assessment.decision] += 1
        outcomes[assessment.outcome] += 1
        if assessment.finish_reason:
            finishes[assessment.finish_reason] += 1
        if assessment.validation_issue:
            validation_issues[assessment.validation_issue] += 1
        diagnostics["reasons_truncated"] += int(assessment.reason_truncated)
        diagnostics["completion_tokens"] += assessment.completion_tokens
        request = assessment.request_diagnostics
        diagnostics["api_attempts"] += request.get("attempts", 0)
        for name in ("prompt_tokens", "total_tokens"):
            diagnostics[name] += request.get("usage", {}).get(name, 0)
        responses = request.get("responses", [])
        limited = sum(response["status"] == 429 for response in responses)
        diagnostics["rate_limit_responses"] += limited
        diagnostics["rate_limit_recoveries"] += int(bool(limited and responses[-1]["status"] == 200))
        if assessment.decision != "not_relevant":
            job.update(relevance=assessment.decision, relevance_reason=assessment.reason,
                       relevance_evidence_source=assessment.evidence_source)
            result.jobs.append(job)
    # Detail pages can correct card-level pay. Never promote uncertain roles above relevant ones.
    result.jobs.sort(key=lambda job: (job["relevance"] == "relevant", career_score(job),
                                      compensation_rank(job)), reverse=True)
    if cards and not diagnostics["parsed"]:
        diagnostics["source_status"] = "parse_failed"
    diagnostics["ai_outcomes"] = dict(outcomes)
    diagnostics["finish_reasons"] = dict(finishes)
    diagnostics["validation_issues"] = dict(validation_issues)
    print("📊 Internship diagnostics: " + json.dumps(diagnostics, sort_keys=True))
    return result


def format_search_summary(result):
    d = result.diagnostics
    if not result.source_ok:
        description = {
            "fetch_failed": "The Internshala page could not be fetched.",
            "no_cards": "No listing cards could be identified on the page.",
            "parse_failed": "Listing cards were found, but their details could not be read.",
        }.get(d["source_status"], "Collection could not be verified.")
        return (f"⚠️ {description}\nThis does not establish that there are no internships. "
                f"Check manually: {SOURCE_URL}")
    summary = (f"Collected {d['parsed']} of {d['cards_sampled']} sampled cards "
            f"({d['cards_found']} on the page; {d['parse_errors']} unreadable).\n"
            f"Selected {d.get('assessed', d['parsed'])} for role assessment (up to {ASSESSMENT_LIMIT}, career-prioritized).\n"
            f"Detail pages: {d.get('detail_ok', 0)} readable, {d.get('detail_failed', 0)} unverified.\n"
            f"Excluded {d.get('expired', 0)} with an explicitly passed application date.\n"
            f"Role assessment: {d['relevant']} relevant, {d['not_relevant']} excluded, "
            f"{d['needs_review']} need review. "
            "Eligibility, deadlines and listing availability are unverified.")
    invalid = d.get("ai_outcomes", {}).get("invalid_response", 0)
    limited = d.get("ai_outcomes", {}).get("rate_limited", 0)
    deferred = d.get("ai_outcomes", {}).get("budget_deferred", 0)
    recovered = d.get("rate_limit_recoveries", 0)
    if limited or deferred or recovered:
        summary += (f"\nAI availability: {recovered} recovered after waiting; "
                    f"{limited} deferred after Groq rate limiting; {deferred} deferred at the time budget. "
                    "Deferred listings remain available for manual review.")
    if invalid:
        summary += (f"\nAssessment warning: {invalid} AI responses failed validation "
                    "and were kept for manual review.")
    return summary


def format_internship_message(internships, summary=""):
    today = now_ist().strftime("%d %b %Y, %I:%M %p IST")
    msg = f"⚡ *Pika Internship Report* — {today}\n━━━━━━━━━━━━━━━━━━━━━\n"
    if summary:
        msg += summary + "\n\n"
    if not internships:
        msg += "No new candidates in this sample.\n"
    if internships:
        counts = Counter(compensation_rank(job) for job in internships)
        msg += (f"Listed INR amounts: {counts[2]} | Unpaid: {counts[0]} | "
                f"Other or unclear pay: {counts[1]}\n")
    for i, job in enumerate(internships, 1):
        label = "Needs review" if job.get("relevance") == "needs_review" else "Role relevant"
        msg += f"{i}. *{job['title']}* — {job['company']}\n"
        evidence_label = ' — listing excerpt' if job.get('relevance_evidence_source') == 'description' else ''
        msg += f"   {label}{evidence_label}: {job.get('relevance_reason', 'Review the listing details.')}\n"
        msg += f"   💰 Pay listed: {job.get('pay_headline') or job['stipend']}\n"
        if job.get('pay_fixed') or job.get('pay_incentive'):
            msg += f"   Fixed pay: {job.get('pay_fixed') or 'Not stated'}\n"
            msg += f"   Incentive/variable pay: {job.get('pay_incentive') or 'Not stated'}\n"
            if job.get('pay_incentive'):
                msg += "   Confirm incentive conditions; the headline amount is not a fixed-pay guarantee.\n"
        msg += f"   📍 Location listed: {job.get('work_location') or job['location']}\n"
        mode = job.get('work_mode')
        eligibility_mode = job.get('eligibility_work_mode')
        if mode and eligibility_mode and mode != eligibility_mode:
            mode = f'{mode} (header/location); {eligibility_mode} (eligibility)'
        msg += f"   Work mode: {mode or eligibility_mode or 'Not stated'}\n"
        msg += f"   Duration: {job.get('duration') or 'Not stated'} | Commitment: {job.get('commitment') or 'Not stated'}\n"
        if job.get('office_attendance'):
            msg += f"   Office attendance listed: {job['office_attendance']}\n"
        msg += f"   Skills listed: {job.get('skills', 'Not stated')}\n"
        msg += f"   Apply by: {job.get('deadline', 'Not stated')}\n"
        for note in job.get('fit_notes', []):
            msg += f"   • {note}\n"
        msg += "   Next: compare listed skills, confirm eligibility and availability, then apply.\n"
        msg += f"   🔗 Review listing → {job['link']}\n\n"
    msg += "━━━━━━━━━━━━━━━━━━━━━\n— Pika ⚡ ({{PLATFORM}})"
    return msg


if __name__ == "__main__":
    # A standalone invocation previews only; the main runner owns delivery.
    search = search_internshala()
    print(format_internship_message(search.jobs, format_search_summary(search)))
