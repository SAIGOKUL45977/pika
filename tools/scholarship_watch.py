"""Public programme checks, kept separate from listing counts and application state."""
import re
from datetime import date
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

JINDAL = "https://app.sitaramjindalfoundation.org/Student/ApplyStudentScholarship/0"
IET = "https://scholarships.theietevents.com/register"
RELIANCE = "https://scholarships.reliancefoundation.org/UG_Scholarship.aspx"
PAGES = {"Sitaram Jindal Foundation": JINDAL, "IET India": IET, "Reliance Foundation UG": RELIANCE}


def classify(url, html, today):
    # Only local, fixed statements are rendered. Form data and page text are never exported.
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select("script, style, input, textarea, select, nav, footer"):
        tag.decompose()
    text = " ".join(soup.stripped_strings).casefold()
    text = " ".join(text.split())
    if url == JINDAL and re.search(r"eligible courses.{0,240}engineering", text):
        if re.search(r"apply.{0,65}only once.{0,55}course", text):
            return ("verify", "Engineering is listed. Confirm the current deadline, college fee rules "
                    "and other scholarship restrictions before using the one application per course.")
    if url == RELIANCE and "reliance foundation" in text:
        match = re.search(r"currently enrolled in the (?:1st|first) year.{0,45}?(20\d\d)[-–](\d\d)", text)
        if match and (int(match[1]) + 1) % 100 == int(match[2]):
            return "restricted", f"{match[1]}–{match[2]} fresh applications require first-year enrolment."
    if url == IET and "iet" in text:
        ended = re.search(r"applications for the (20\d\d) scholarship awards? (?:has|have) ended", text)
        if ended and int(ended[1]) <= today.year:
            return "closed", f"{ended[1]} applications ended. Check for a later cycle."
    if not text:
        return "unknown", "No readable programme text."
    return "unknown", "Expected programme terms were missing."


def _read_page(url, today):
    target = url
    for hop in range(2):
        with requests.get(target, timeout=(3, 6), allow_redirects=False, stream=True,
                          headers={"User-Agent": "Pika/1.0 (personal scholarship research)"}) as response:
            code = response.status_code
            if code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if hop or not isinstance(location, str) or not location.strip():
                    return "unavailable", "Redirect limit or missing destination."
                target = urljoin(url, location)
                parts = urlsplit(target)
                if (parts.scheme != "https" or parts.netloc != urlsplit(url).netloc
                        or parts.query or parts.fragment or target == url):
                    return "unavailable", "Redirect outside approved page scope."
                continue
            if code != 200:
                return "unavailable", f"HTTP {code}."
            if "text/html" not in response.headers.get("Content-Type", "").lower():
                return "unavailable", "Unexpected content type."
            # Jindal embeds large form state. Cap decoded bytes even for compressed responses.
            limit = 6_000_000 if url == JINDAL else 2_000_000
            data = bytearray()
            for chunk in response.iter_content(32768):
                if len(data) + len(chunk) > limit:
                    return "unavailable", "Response exceeded size limit."
                data.extend(chunk)
            return classify(url, bytes(data), today)


def check_programmes(today=None):
    today = today or date.today()
    results = {}
    for name, url in PAGES.items():
        try:
            results[name] = _read_page(url, today)
        except requests.Timeout:
            results[name] = ("unavailable", "Request timed out.")
        except requests.exceptions.SSLError:
            results[name] = ("unavailable", "TLS verification failed.")
        except requests.RequestException:
            results[name] = ("unavailable", "Network request failed.")
        except (ValueError, RecursionError, UnicodeError):
            results[name] = ("unavailable", "Page could not be parsed.")
        print(f"Programme check {name}: {results[name][0]} — {results[name][1]}")
    return results


def render(results):
    lines = ["*Official programme checks — separate from live listings*"]
    for name, (status, note) in results.items():
        lines.append(f"{name} [{status}] — {note}")
        if name == "Reliance Foundation UG" and status in ("unknown", "unavailable"):
            lines.append("Reviewed 18 Dec 2026 for 2026–27 only: first-year students required. "
                         "No fresh confirmation of current rules.")
        if status == "verify":
            lines.append(PAGES[name])
    lines.append("These checks do not establish an open application or personal eligibility.")
    return "\n".join(lines)
