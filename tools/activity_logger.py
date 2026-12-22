# Pika — Activity Logger
#
# Every other feature's history either doesn't exist at all
# (hackathons, scholarships, AI news, GitHub Trending keep zero
# record of past runs) or is too thin to chart (seen_internships.json
# is just a flat list of links, no per-run counts or dates). This
# gives every feature, on every real run, one compact record: how
# many items it found, whether delivery succeeded, and which channel
# it went out on. That's what the Streamlit dashboard reads to show
# "what Pika has done over time."
#
# Written the same way project_history.json already is — appended to
# by the GitHub Actions workflow's existing "Save updated memory
# files" step, so this becomes real committed history across runs,
# not just a local file that resets on every disposable Actions VM.

from tools.state_store import read_collection, atomic_write_json
import os

ACTIVITY_LOG_FILE = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "memory", "activity_log.json"
)

# Keep a long tail without the file growing unbounded forever —
# at one run/week this is close to 4 years of history.
MAX_RUNS = 200


def load_activity_log():
    return read_collection(ACTIVITY_LOG_FILE, 'runs')


def save_activity_run(timestamp, trigger, features):
    """
    features: dict like
        {
          "Internship Finder": {"found": 12, "new": 3, "delivered": True, "channel": "slack"},
          "AI News":           {"found": 3,  "new": None, "delivered": True, "channel": "slack"},
          ...
        }
    "new" is None for features that don't track new-vs-seen (everything
    except Internship Finder right now).
    """
    try:
        runs = load_activity_log()
        runs.append({
            "timestamp": timestamp,
            "trigger": trigger,
            "features": features,
        })
        runs = runs[-MAX_RUNS:]
        atomic_write_json(ACTIVITY_LOG_FILE, {'runs': runs})
        return True
    except Exception:
        print("⚠️ Could not save activity log; previous state retained")
        return False
