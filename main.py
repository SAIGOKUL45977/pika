# Pika — Main Runner v3.3
# Scheduled reports try Slack first and use Telegram on failure.

from dotenv import load_dotenv
import os
import sys
import io
import re
import threading
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

load_dotenv()


def _setup_local_logging():
    """
    Only for local runs — GitHub Actions already keeps a full log of
    every run in its own UI, so this would be redundant there (and
    GitHub Actions sets GITHUB_ACTIONS=true automatically, a reliable
    way to detect "not local" without guessing).

    Writes every print() to a timestamped file, one per run, in a
    folder OUTSIDE this git repo entirely — a sibling of D:\\Pika,
    not inside it — so a test log can never accidentally end up
    staged or pushed to GitHub. Writing the file directly in Python
    with encoding="utf-8" also sidesteps a real problem: piping
    output through PowerShell's Tee-Object re-encodes it using
    PowerShell's own default encoding (often not UTF-8 on Windows),
    which corrupts emoji/unicode characters on the way to disk. This
    way Python controls the encoding directly, so it's correct no
    matter what shell or terminal is being used.
    """
    if os.getenv("GITHUB_ACTIONS"):
        return

    repo_dir = os.path.dirname(os.path.abspath(__file__))
    logs_dir = os.path.join(os.path.dirname(repo_dir), "pika_logs")
    os.makedirs(logs_dir, exist_ok=True)

    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    log_path = os.path.join(logs_dir, f"pika_run_{timestamp}.txt")
    log_file = open(log_path, "w", encoding="utf-8")

    class _Tee(io.TextIOBase):
        def __init__(self, *streams):
            self.streams = streams

        def write(self, data):
            for s in self.streams:
                s.write(data)
            return len(data)

        def flush(self):
            for s in self.streams:
                s.flush()

    sys.stdout = _Tee(sys.__stdout__, log_file)
    sys.stderr = _Tee(sys.__stderr__, log_file)
    print(f"📝 This run's full output is also being saved to: {log_path}")


if __name__ == "__main__":
    _setup_local_logging()
    print("⚡ Pika waking up...")

# Tracks state-persistence failures (writing seen_internships.json or
# project_history.json) SEPARATELY from feature failures. A report can
# be delivered successfully and then fail to save afterward — that's
# not "the feature failed," the user already got their real message,
# but it needs to be visible somewhere, not just a buried log line
# that nobody reads. run_pika() checks this list at the end and exits
# non-zero if it's non-empty, so GitHub Actions shows a red X even
# though every actual report went out fine. Lock guards against two
# features hitting this at the same moment (features run concurrently).
_persistence_failures = []
_persistence_lock = threading.Lock()


def record_persistence_failure(what, error):
    with _persistence_lock:
        _persistence_failures.append(f"{what}: {error}")
    print(f"🚨 PERSISTENCE FAILURE — {what}: {error}")
    print("   (the report itself was still delivered successfully — "
          "only saving progress failed)")

# Per-run activity summary for every feature — this is what the
# Streamlit dashboard reads to show history. Unlike seen_internships.json
# (just a flat link list) or the total absence of any history at all
# for hackathons/scholarships/news/trending, this gives every single
# feature a consistent per-run record: items found, delivered or not,
# which channel. Collected here in memory during the run (features run
# concurrently, hence the lock) and written to disk once at the end of
# run_pika(), only for real runs — see save_activity_run() below.
_activity = {}
_activity_lock = threading.Lock()
_feature_attempt_context = threading.local()


def record_activity(feature_name, found=None, new=None, delivered=False, channel=None,
                    diagnostics=None):
    if found is None:
        status = "failed"
    elif IS_TESTING:
        status = "previewed"
    elif delivered:
        status = "delivered"
    else:
        status = "failed"
    with _activity_lock:
        _activity[feature_name] = {
            "found": found,
            "new": new,
            "delivered": delivered,
            "channel": channel,
            "status": status,
        }
        if diagnostics is not None:
            _activity[feature_name]["diagnostics"] = diagnostics


def _channel_of(result):
    if result.get("slack"):
        return "slack"
    if result.get("telegram"):
        return "telegram"
    return None

# TESTING MODE — auto-detected, no flag needed in the normal case.
#
# GitHub Actions sets GITHUB_EVENT_NAME automatically for every run:
# "schedule" for the real Sunday cron, "workflow_dispatch" for a
# manual "Run workflow" click. That variable simply doesn't exist
# outside GitHub Actions at all — so a local `python main.py` run
# has no GITHUB_EVENT_NAME either, which we also treat as testing.
#
# Net effect: the ONLY way a run is ever treated as real production
# is the actual Sunday scheduled trigger. Every other way of running
# this — locally, or a manual click on GitHub — is automatically
# testing, with zero configuration needed.
#
# In testing mode, send_alert() sends NO real messages at all — it
# prints exactly what would have gone to Slack/Telegram to the log
# instead. Since nothing is sent, "overall" delivery is naturally
# False, which means the existing delivery-gated persistence logic
# (see run_internship_finder / run_project_generator) already skips
# saving any state — no separate testing-mode check needed there.
IS_TESTING = os.getenv("GITHUB_EVENT_NAME", "") != "schedule"
if IS_TESTING:
    print("🧪 TESTING MODE — no real messages will be sent; "
          "everything prints to this log instead. Nothing will be "
          "persisted to memory/ either.")

sys.path.append(
    os.path.join(os.path.dirname(__file__), 'tools')
)

from time_utils import now_ist
from tools.state_store import read_collection, atomic_write_json, StateStoreError
from project_brief import ProjectValidationError
from tools.collection_health import summarize_sources, coverage_notice
from slack_alert import send_to_slack, send_document_to_slack
from telegram_alert import send_to_telegram, send_document_to_telegram
from activity_logger import save_activity_run
from scraper import (
    search_internshala,
    format_internship_message,
    format_search_summary,
)
from news import fetch_ai_news, format_news_message
from github_trending import (
    fetch_github_trending,
    format_github_message
)
# Scheduled runs always execute the full briefing. Other previews do not
# need a scholarship profile unless that feature was selected.
PREVIEW_TASK = os.getenv("PIKA_TASK", "All") if IS_TESTING else "All"
if PREVIEW_TASK in ("All", "Scholarship Finder"):
    from tools import scholarship_sources
    from scholarship_finder import (
        scrape_buddy4study, scrape_nsp, scrape_ecss,
        get_known_scholarships,
        deduplicate as deduplicate_scholarships,
        format_scholarship_message
    )
from hackathon_finder import (
    scrape_devfolio,
    scrape_hackerearth,
    scrape_unstop,
    get_known_hackathons,
    deduplicate as deduplicate_hackathons,
    filter_ai_relevant,
    classify_hackathon_status,
    STATUS_EXPIRED,
    format_hackathon_message
)
from project_generator import (
    StopGeneration,
    generate_project_guide,
    get_domain as get_project_domain,
    record_success as record_project_success,
    set_retry_feedback as set_project_retry_feedback,
    clear_retry_feedback as clear_project_retry_feedback,
)
from project_document import write_project_document, project_document_filename, project_introduction

PROJECT_GUIDE_DIR = Path(__file__).resolve().parent / 'artifacts' / 'project-guides'

# ════════════════════════════════════════
# DEDUPLICATION HELPERS
# ════════════════════════════════════════
SEEN_FILE = os.path.join(
    os.path.dirname(__file__),
    "memory", "seen_internships.json"
)

def load_seen():
    # Returns an ORDERED list, not a set — oldest first. This matters
    # because save_seen()'s "keep the last 200" logic only means
    # anything if order is preserved; Python sets do not guarantee
    # insertion order, so a set-based version of this was silently
    # keeping an arbitrary 200 links, not the 200 most recent.
    return read_collection(SEEN_FILE, 'links', item_type=str)

def save_seen(links_ordered):
    # Defensive check — the caller (run_internship_finder) already
    # only calls this when send_alert() confirms real delivery,
    # which is never True during testing (no real sends happen), so
    # this branch shouldn't normally even be reachable. Kept anyway
    # as cheap insurance against a future refactor calling this
    # directly.
    if IS_TESTING:
        print("🧪 Testing — skipping seen_internships.json write")
        return True
    try:
        Path(SEEN_FILE).parent.mkdir(
            parents=True, exist_ok=True
        )
        # links_ordered is oldest-first, so this slice genuinely is
        # the 200 most recent — it wasn't when this was a set.
        links_list = list(links_ordered)[-200:]
        atomic_write_json(SEEN_FILE, {
            'links': links_list,
            'last_updated': now_ist().strftime('%Y-%m-%d %H:%M'),
        })
        return True
    except Exception as e:
        print(f"⚠️ Could not save seen list: {safe_error_message(e)}")
        return False

def compute_new(internships):
    """
    Figures out which internships are new, WITHOUT persisting anything.
    Returns (new_ones, updated_seen_ordered) — the caller is
    responsible for calling save_seen(updated_seen_ordered) only
    after confirming the report was actually delivered.

    seen_set is used purely for fast membership checks and is
    updated as we go through the loop — this matters: the original
    version checked every link against the same unchanging snapshot
    of "seen," so if the scraper ever produced the same link twice
    in one run (a real possibility with pagination glitches), BOTH
    copies would pass the "not seen" check and both get sent as
    if new.
    """
    seen_list = load_seen()
    seen_set = set(seen_list)
    new_ones = []
    newly_added = []
    for job in internships:
        link = job.get("link", "")
        if link and link not in seen_set:
            new_ones.append(job)
            # Review-only delivery must not suppress a later successful assessment.
            if job.get("relevance") != "needs_review":
                newly_added.append(link)
            seen_set.add(link)  # prevents a duplicate within this same scrape too
    updated_seen_ordered = seen_list + newly_added  # oldest-first, new appended at the end
    print(f"📊 Candidates retained: {len(internships)}")
    print(f"✅ New this week: {len(new_ones)}")
    print(f"♻️ Already seen or duplicate: "
          f"{len(internships) - len(new_ones)}")
    return new_ones, updated_seen_ordered

# ════════════════════════════════════════
# DUAL ALERT — SLACK + TELEGRAM
# ════════════════════════════════════════
def send_alert(slack_channel, message):
    """
    PRODUCTION (real Sunday scheduled run only): Slack is primary,
    Telegram is only attempted as a fallback if Slack fails. In the
    normal case you get exactly one message, in the app with your
    organized channels — Telegram only shows up when it actually
    means something ("Slack didn't work"), not as a second copy of
    everything you learn to tune out.

    TESTING (anything else — local runs, a manual GitHub Actions
    trigger): no real message is sent to either platform at all.
    The full content prints to this log instead, clearly labeled.
    See IS_TESTING above for exactly how a run is classified.

    Every message template ends with a "— Pika ⚡ ({{PLATFORM}})"
    placeholder, swapped here for whichever platform actually sends
    it — the message body itself is only ever built once (one
    Gemini API call for Feature 6, not two, regardless of platform).

    Returns a dict: {"slack": bool, "telegram": bool, "overall": bool}.
    "overall" is True only on confirmed real delivery. In testing
    mode it's always False, which means the existing delivery-gated
    persistence logic (see run_internship_finder / run_project_generator)
    automatically skips saving state — no separate testing-mode check
    needed there.
    """
    slack_message = message.replace("{{PLATFORM}}", "Slack")
    telegram_message = message.replace("{{PLATFORM}}", "Telegram")

    if IS_TESTING:
        print("\n🧪 ── TESTING: message NOT sent, preview only ──")
        print(f"    (would go to Slack channel: {slack_channel})")
        if (os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"
                and os.getenv("PIKA_EXPORT_PREVIEWS") == "true"
                and slack_channel in FEATURE_FAILURE_CHANNELS.values()):
            directory = PROJECT_GUIDE_DIR.parent / "reports"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / (slack_channel[1:] + ".txt")).write_text(slack_message, encoding="utf-8")
        else:
            print(slack_message)
            print("\n    (Telegram version — only actually sent if Slack fails)")
            print(telegram_message)
        print("🧪 ── end of preview ──\n")
        return {"slack": False, "telegram": False, "overall": False}

    slack_ok = send_to_slack(slack_channel, slack_message)

    telegram_ok = False
    if slack_ok:
        print("✅ Slack succeeded — Telegram fallback not needed")
    else:
        telegram_ok = send_to_telegram(telegram_message)
        if telegram_ok:
            print("⚠️ Slack failed — delivered via Telegram fallback instead")

    return {
        "slack": slack_ok,
        "telegram": telegram_ok,
        "overall": slack_ok or telegram_ok,
    }

# ════════════════════════════════════════
# FAILURE ALERT HELPER
# ════════════════════════════════════════
def safe_error_message(error):
    # Only locally constructed diagnostics are allowed into logs or alerts.
    # Third-party exception strings can contain URLs, request data or secrets.
    if isinstance(error, (ProjectValidationError, StateStoreError)):
        return str(error)
    text = str(error)
    safe_runtime = (
        r'Weekly project temporarily unavailable: Gemini HTTP [0-9]{3} after [1-3] attempts?\. Try again later\.',
        r'Gemini request failed \(HTTP [0-9]{3}\)\. Check API credentials, model access and request configuration\.',
        r'Gemini returned no usable project text',
        r'All AI-news feeds unavailable; collection could not be verified',
    )
    if isinstance(error, RuntimeError) and any(re.fullmatch(pattern, text) for pattern in safe_runtime):
        return text
    return type(error).__name__


def _safe_failure_reason(error):
    message = str(error)
    if message.startswith("Project guide validation failed:"):
        return "Generated project did not pass static validation."
    match = re.search(r"Gemini (?:HTTP |request failed \(HTTP )(\d{3})", message)
    if match:
        return f"Gemini request failed (HTTP {match.group(1)})."
    if message == "GEMINI_API_KEY not set":
        return "Gemini API key is not configured."
    if message == "No confirmed successful collection and delivery.":
        return "Collection health or report delivery was not confirmed."
    return f"{type(error).__name__}; check the Actions logs for details."


def alert_failure(feature_name, channel, error, attempts=1):
    context = getattr(_feature_attempt_context, "current", None)
    if context and context.get("defer_alerts"):
        context["error"] = error
        context["channel"] = channel
        return

    today = now_ist().strftime(
        "%d %b %Y %H:%M"
    )
    retry_note = f" after {attempts} attempts" if attempts > 1 else ""
    msg = (
        f"🚨 *Pika Alert* — {today}\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        f"❌ *{feature_name}* failed{retry_note}!\n\n"
        f"Reason: {_safe_failure_reason(error)}\n\n"
        "What to do:\n"
        "→ Check GitHub Actions logs\n"
        "→ See the workflow summary for all feature outcomes\n"
        "━━━━━━━━━━━━━━━━━━━━━\n"
        "— Pika ⚡ ({{PLATFORM}})"
    )
    try:
        send_alert(channel, msg)
    except Exception:
        pass

# ════════════════════════════════════════
# FEATURE 1 — INTERNSHIP FINDER
# ════════════════════════════════════════
def run_internship_finder():
    try:
        print("🎯 Running Internship Finder...")
        search = search_internshala(seen_links=load_seen())
        all_jobs = search.jobs
        summary = format_search_summary(search)

        if not search.source_ok:
            result = send_alert(
                "#pika-internships",
                "⚠️ *Pika Internship Collection*\n" + summary
                + "\n— Pika ⚡ ({{PLATFORM}})"
            )
            record_activity("Internship Finder", found=None, new=None,
                             delivered=result["overall"], channel=_channel_of(result),
                             diagnostics=search.diagnostics)
            return

        if not all_jobs:
            result = send_alert("#pika-internships", format_internship_message([], summary))
            record_activity("Internship Finder", found=0, new=0,
                             delivered=result["overall"], channel=_channel_of(result),
                             diagnostics=search.diagnostics)
            return

        new_jobs, updated_seen = compute_new(all_jobs)

        if not new_jobs:
            today = now_ist().strftime(
                "%d %b %Y"
            )
            result = send_alert(
                "#pika-internships",
                f"⚡ *Pika Internship Report*"
                f" — {today}\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                f"{summary}\n\n"
                f"♻️ All {len(all_jobs)} internships"
                " already sent before.\n"
                "No new ones this week!\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "— Pika ⚡ ({{PLATFORM}})"
            )
            record_activity("Internship Finder", found=len(all_jobs), new=0,
                             delivered=result["overall"], channel=_channel_of(result),
                             diagnostics=search.diagnostics)
            print("♻️ No new internships this week")
            return

        msg = format_internship_message(new_jobs, summary)
        if any(job.get("relevance") == "needs_review" for job in new_jobs):
            msg += "\nReview-only listings may appear again until assessed successfully."
        result = send_alert("#pika-internships", msg)
        record_activity("Internship Finder", found=len(all_jobs), new=len(new_jobs),
                         delivered=result["overall"], channel=_channel_of(result),
                         diagnostics=search.diagnostics)

        if IS_TESTING:
            print(f"🧪 Internship report preview generated ({len(new_jobs)} new)")
        elif result["overall"]:
            # Only after delivery do successfully assessed links enter seen history.
            # Review-only links stay eligible for reassessment next run. If both
            # Slack and Telegram failed, we deliberately don't
            # persist, so these same internships get retried and
            # actually delivered on the next run instead of being
            # silently lost forever.
            saved_ok = save_seen(updated_seen)
            print(f"✅ Internship report sent! "
                  f"({len(new_jobs)} new)")
            if not saved_ok:
                record_persistence_failure(
                    "Internship dedup (seen_internships.json)",
                    "write failed after a successful report send"
                )
        else:
            print("⚠️ Delivery failed on BOTH Slack and Telegram — "
                  "NOT marking these internships as seen, "
                  "they'll be retried next run")

    except Exception as e:
        print(f"❌ Internship Finder failed: {safe_error_message(e)}")
        record_activity("Internship Finder", found=None, new=None,
                         delivered=False, channel=None)
        alert_failure(
            "Internship Finder",
            "#pika-internships", e
        )

# ════════════════════════════════════════
# FEATURE 2 — AI NEWS BRIEFING
# ════════════════════════════════════════
def run_ai_news():
    try:
        print("📰 Running AI News Briefing...")
        news = fetch_ai_news()

        msg = format_news_message(news)
        result = send_alert("#pika-news", msg)
        record_activity("AI News", found=len(news), delivered=result["overall"],
                         channel=_channel_of(result), diagnostics=getattr(news, "diagnostics", None))
        print("🧪 News briefing preview generated" if IS_TESTING else
              "✅ News briefing sent!" if result["overall"] else "❌ News delivery failed")

    except Exception as e:
        print(f"❌ AI News failed: {safe_error_message(e)}")
        record_activity("AI News", found=None, delivered=False, channel=None)
        alert_failure(
            "AI News", "#pika-news", e
        )

# ════════════════════════════════════════
# FEATURE 3 — GITHUB TRENDING
# ════════════════════════════════════════
def run_github_trending():
    try:
        print("🔥 Running GitHub Trending...")
        projects = fetch_github_trending()
        health = summarize_sources([projects])
        notice = coverage_notice(health)

        if not projects:
            result = send_alert(
                "#pika-github",
                notice + "⚠️ *Pika*: No GitHub trending "
                "AI repos found.\n"
                "Check: github.com/trending"
            )
            record_activity("GitHub Trending", found=None if health["collection_status"] == "unavailable" else 0, delivered=result["overall"],
                             channel=_channel_of(result), diagnostics=health)
            print("⚠️ No trending repos found")
            return

        msg = notice + format_github_message(projects)
        result = send_alert("#pika-github", msg)
        record_activity("GitHub Trending", found=None if health["collection_status"] == "unavailable" else len(projects), delivered=result["overall"],
                         channel=_channel_of(result), diagnostics=health)
        print("🧪 GitHub trending preview generated" if IS_TESTING else
              "✅ GitHub trending sent!" if result["overall"] else "❌ GitHub trending delivery failed")

    except Exception as e:
        print(f"❌ GitHub Trending failed: {safe_error_message(e)}")
        record_activity("GitHub Trending", found=None, delivered=False, channel=None)
        alert_failure(
            "GitHub Trending",
            "#pika-github", e
        )

# ════════════════════════════════════════
# FEATURE 4 — SCHOLARSHIP FINDER
# ════════════════════════════════════════
def run_scholarship_finder():
    try:
        print("🎓 Running Scholarship Finder...")
        scholarships = []
        batches = [scrape_buddy4study(), scrape_nsp(), scrape_ecss()]
        health = summarize_sources(batches)
        diagnostics = health["sources"]
        scholarships.extend(s for batch in batches for s in batch)
        scholarships.extend(get_known_scholarships())
        unique = deduplicate_scholarships(
            scholarships
        )
        scholarship_sources.write_summary(diagnostics)
        stale = scholarship_sources.snapshot(batches, scheduled=not IS_TESTING)
        discovery = [link for batch in batches for link in getattr(batch, 'discovery', ())]
        programme_status, extra = {}, ""
        if os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("GITHUB_EVENT_NAME") in ("workflow_dispatch", "schedule"):
            from tools import scholarship_watch
            try:
                checks = scholarship_watch.check_programmes(now_ist().date())
                programme_status = {name: status for name, (status, _) in checks.items()}
                extra = scholarship_watch.render(checks)
            except Exception:
                print("::warning::Supplementary scholarship checks unavailable")
                extra = "Official programme checks unavailable. Verify provider pages separately."
        msg = format_scholarship_message(unique, diagnostics, discovery=discovery, stale=stale,
                                         programme_note=extra)
        result = send_alert("#pika-scholarships", msg)
        live_count = sum(s.get('provenance') != 'saved_lead' for s in unique)
        record_activity("Scholarship Finder", found=None if health["collection_status"] == "unavailable" else live_count, delivered=result["overall"],
                         channel=_channel_of(result), diagnostics={**health,
                         "programme_checks": programme_status, "source_listings": live_count, "saved_leads": len(unique) - live_count})
        print("🧪 Scholarship report preview generated" if IS_TESTING else
              "✅ Scholarship report sent!" if result["overall"] else "❌ Scholarship delivery failed")

    except Exception as e:
        print(f"❌ Scholarship Finder failed: {safe_error_message(e)}")
        record_activity("Scholarship Finder", found=None, delivered=False, channel=None)
        alert_failure(
            "Scholarship Finder",
            "#pika-scholarships", e
        )

# ════════════════════════════════════════
# FEATURE 5 — HACKATHON FINDER
# ════════════════════════════════════════
def run_hackathon_finder():
    try:
        print("🏆 Running Hackathon Finder...")
        hackathons = []
        batches = [scrape_devfolio(), scrape_hackerearth(), scrape_unstop()]
        health = summarize_sources(batches)
        for batch in batches:
            for source, status in getattr(batch, 'diagnostics', {}).items():
                print(f"Hackathon source {source}: {status}, {len(batch)} listings")
        hackathons.extend(item for batch in batches for item in batch)
        hackathons.extend(get_known_hackathons())
        rejected = []
        matches = filter_ai_relevant(hackathons, rejected=rejected) if IS_TESTING else filter_ai_relevant(hackathons)
        relevant = deduplicate_hackathons(matches)
        before_expiry_filter = len(relevant)
        before_expiry_live = sum(h.get("provenance") != "saved_lead" for h in relevant)
        relevant = [h for h in relevant if classify_hackathon_status(h) != STATUS_EXPIRED]
        if before_expiry_filter != len(relevant):
            print(f"🗑️ Dropped {before_expiry_filter - len(relevant)} expired hackathon(s)")
        def source_count(rows):
            return sum(h.get('provenance') != 'saved_lead' for h in rows)

        live_count = source_count(relevant)
        print(f"Hackathon source listings: {source_count(hackathons)} collected, "
              f"{before_expiry_live} unique relevant, {live_count} retained after expiry check")
        msg = coverage_notice(health) + format_hackathon_message(
            relevant, collected=source_count(hackathons), rejected=rejected)
        result = send_alert("#pika-hackathons", msg)
        saved_count = len(relevant) - live_count
        record_activity("Hackathon Finder", found=None if health["collection_status"] == "unavailable" else live_count, delivered=result["overall"],
                         channel=_channel_of(result), diagnostics={**health, "source_listings": live_count,
                         "saved_leads": saved_count, "shown_source_listings": min(8, live_count),
                         "shown_saved_leads": min(3, saved_count)})
        print("🧪 Hackathon report preview generated" if IS_TESTING else
              "✅ Hackathon report sent!" if result["overall"] else "❌ Hackathon delivery failed")

    except Exception as e:
        print(f"❌ Hackathon Finder failed: {safe_error_message(e)}")
        record_activity("Hackathon Finder", found=None, delivered=False, channel=None)
        alert_failure(
            "Hackathon Finder",
            "#pika-hackathons", e
        )

# ════════════════════════════════════════
# FEATURE 6 — WEEKLY PROJECT GENERATOR
# ════════════════════════════════════════
def send_project_document(path, introduction):
    """Production file delivery only; text success must never consume a project week."""
    if IS_TESTING:
        print(f'🧪 Word guide preview created: {path}')
        print(introduction)
        print('🧪 No files sent; no delivery history changed')
        return {'slack': False, 'telegram': False, 'overall': False}
    channel_id = os.getenv('SLACK_PROJECTS_CHANNEL_ID', '').strip()
    slack_ok = send_document_to_slack(channel_id, path, introduction)
    telegram_ok = False if slack_ok else send_document_to_telegram(path, introduction)
    return {'slack': slack_ok, 'telegram': telegram_ok, 'overall': slack_ok or telegram_ok}


def run_project_generator():
    try:
        print("🧠 Running Project Generator...")
        # Retry the failed stage only. This context expires with the feature run.
        context = getattr(_feature_attempt_context, "current", None)
        state = context.setdefault("project", {}) if context is not None else {}
        if "guide" not in state:
            state["guide"] = generate_project_guide()
        brief, history_entry = state["guide"]
        if "document" not in state:
            print("Project stage: rendering Word guide")
            state["document"] = write_project_document(
                brief, history_entry, PROJECT_GUIDE_DIR / project_document_filename(history_entry),
                next_domain=get_project_domain(history_entry['week'] + 1),
            )
        print("Project stage: preview" if IS_TESTING else "Project stage: file delivery")
        result = send_project_document(state["document"], project_introduction(brief, history_entry))
        record_activity("Project Generator", found=1, delivered=result["overall"],
                        channel=_channel_of(result),
                        diagnostics=({"guide_source": history_entry["source"]}
                                     if "source" in history_entry else None))
        if IS_TESTING:
            print("🧪 Testing — skipping project_history.json write "
                  f"(would have been Week {history_entry['week']}, "
                  f"{history_entry['domain']}, "
                  f"{history_entry['difficulty']})")
        elif result["overall"]:
            # Only a confirmed guide file can advance this week, never an intro alone.
            saved_ok = record_project_success(history_entry)
            print(f"✅ Project brief sent! "
                  f"(Week {history_entry['week']}, "
                  f"{history_entry['domain']}, "
                  f"{history_entry['difficulty']})")
            if not saved_ok:
                record_persistence_failure(
                    "Project history (project_history.json)",
                    "write failed after a successful report send"
                )
        else:
            print("⚠️ Delivery failed on BOTH Slack and Telegram — "
                  "NOT recording this week as used, "
                  "it'll be retried next run")

    except Exception as e:
        print(f"❌ Project Generator failed: {safe_error_message(e)}")
        record_activity("Project Generator", found=None, delivered=False, channel=None)
        alert_failure(
            "Project Generator",
            "#pika-projects", e
        )

# ════════════════════════════════════════
# MAIN RUNNER — now runs all 6 features
# concurrently via ThreadPoolExecutor instead
# of one after another. Each feature already
# has its own try/except and sends its own
# alert, so a crash in one thread never stops
# the others — same safety as before, just
# faster since network-bound scraping happens
# in parallel instead of waiting in sequence.
# ════════════════════════════════════════
FEATURE_RUNNERS = [
    ("Internship Finder", run_internship_finder),
    ("AI News", run_ai_news),
    ("GitHub Trending", run_github_trending),
    ("Scholarship Finder", run_scholarship_finder),
    ("Hackathon Finder", run_hackathon_finder),
    ("Project Generator", run_project_generator),
]

FEATURE_MAX_ATTEMPTS = 2
FEATURE_FAILURE_CHANNELS = {
    "Internship Finder": "#pika-internships",
    "AI News": "#pika-news",
    "GitHub Trending": "#pika-github",
    "Scholarship Finder": "#pika-scholarships",
    "Hackathon Finder": "#pika-hackathons",
    "Project Generator": "#pika-projects",
}


def _run_feature_with_retry(name, runner):
    context = {"defer_alerts": True, "error": None, "channel": None}
    _feature_attempt_context.current = context
    status = "failed"
    attempts = 0
    previous_error = None

    try:
        for attempts in range(1, FEATURE_MAX_ATTEMPTS + 1):
            context["error"] = None
            context["channel"] = None
            if name == "Project Generator" and attempts == 2:
                set_project_retry_feedback(previous_error)
            try:
                runner()
            except Exception as error:
                context["error"] = error
                print(f"❌ {name} raised unexpectedly: {safe_error_message(error)}")
                record_activity(name, found=None, delivered=False)

            with _activity_lock:
                activity = _activity.get(name)
                status = activity.get("status", "failed") if activity else "failed"
                delivered = activity.get("delivered", False) if activity else False

            if name == "Project Generator" and isinstance(context["error"], StopGeneration):
                break
            if status != "failed":
                break
            if delivered:
                print(
                    f"⚠️ {name} reported a collection problem after delivering "
                    "its warning; skipping retry to avoid a duplicate message"
                )
                break
            if attempts < FEATURE_MAX_ATTEMPTS:
                previous_error = context["error"]
                print(f"⚠️ {name} failed on attempt {attempts}; retrying this feature once")

        with _activity_lock:
            activity = _activity.setdefault(name, {
                "found": None, "new": None, "delivered": False,
                "channel": None, "status": "failed",
            })
            activity["attempts"] = attempts
            activity["retry_count"] = attempts - 1
            if status == "failed":
                reason_error = context["error"] or RuntimeError(
                    "No confirmed successful collection and delivery."
                )
                activity["failure_reason"] = _safe_failure_reason(reason_error)
            elif attempts > 1 and previous_error:
                activity["retry_reason"] = _safe_failure_reason(previous_error)

        if status == "failed":
            error = context["error"] or RuntimeError(
                "No confirmed successful collection and delivery."
            )
            context["defer_alerts"] = False
            alert_failure(
                name,
                context["channel"] or FEATURE_FAILURE_CHANNELS.get(name, "#pika-alerts"),
                error,
                attempts=attempts,
            )
    finally:
        clear_project_retry_feedback()
        del _feature_attempt_context.current


def selected_runners():
    if not IS_TESTING or PREVIEW_TASK == "All":
        return FEATURE_RUNNERS
    matches = [(name, run) for name, run in FEATURE_RUNNERS if name == PREVIEW_TASK]
    if not matches:
        raise ValueError("Unknown preview task")
    return matches


def run_pika():
    runners = selected_runners()
    # Each invocation reports only its own results, including in offline tests.
    with _activity_lock:
        _activity.clear()
    with _persistence_lock:
        _persistence_failures.clear()
    today = now_ist().strftime(
        "%d %b %Y %H:%M"
    )
    print(f"\n⚡ Pika starting — {today}")
    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = {
            executor.submit(_run_feature_with_retry, name, runner): name
            for name, runner in runners
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                future.result()
            except Exception as e:
                # Should not normally trigger, since each
                # runner already catches its own exceptions
                # and calls alert_failure() internally — this
                # is a last-resort safety net only.
                print(f"❌ {name} raised unexpectedly: {safe_error_message(e)}")
                record_activity(name, found=None, delivered=False)

    print("━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    print("⚡ Pika feature execution finished")
    failed_features = []
    print("Run results:")
    for name, _ in runners:
        activity = _activity.get(name, {})
        status = activity.get("status", "failed")
        attempts = activity.get("attempts", 1)
        retry_count = activity.get("retry_count", 0)
        retry_note = (
            f" ({attempts} attempts, {retry_count} retry)"
            if attempts > 1 else ""
        )
        reason = (
            f" — {activity['failure_reason']}"
            if status == "failed" and activity.get("failure_reason") else ""
        )
        print(f"  {name}: {status}{retry_note}{reason}")
        if status == "failed":
            failed_features.append(name)

    # Only real production runs get written to the activity log —
    # same rule as every other persisted file (see IS_TESTING above).
    # A run only partially completing (some features never reaching
    # record_activity due to an unexpected crash) still gets logged
    # with whatever features DID report in — partial history beats
    # none, and the dashboard just shows those features as missing
    # from that particular run.
    if not IS_TESTING:
        trigger = os.getenv("GITHUB_EVENT_NAME", "manual")
        logged_ok = save_activity_run(
            timestamp=now_ist().strftime("%Y-%m-%d %H:%M"),
            trigger=trigger,
            features=_activity,
        )
        if not logged_ok:
            record_persistence_failure(
                "Activity log (activity_log.json)",
                "write failed after run completed"
            )

    if _persistence_failures:
        print("\n🚨 RUN COMPLETED WITH PERSISTENCE FAILURES:")
        for failure in _persistence_failures:
            print(f"   - {failure}")
        print("   Successfully delivered reports may have unsaved state.")
    if failed_features:
        print("\n❌ RUN COMPLETED WITH FEATURE FAILURES:")
        for name in failed_features:
            print(f"   - {name}")
    if failed_features or _persistence_failures:
        sys.exit(1)
    print("✅ Pika run completed successfully")

if __name__ == "__main__":
    run_pika()
    if IS_TESTING:
        from tools.groq_briefing_preview import preview
        preview(PROJECT_GUIDE_DIR.parent, os.environ)
