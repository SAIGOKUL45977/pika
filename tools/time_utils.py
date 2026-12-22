# Pika — Centralized timezone helper
# GitHub Actions runners default to UTC; the briefing uses IST.
# Every message timestamp and date-based calculation should go
# through this so there's one place to reason about timezone,
# instead of 12+ scattered naive datetime.now() calls.

from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def now_ist():
    """Current time, correctly localized to Asia/Kolkata regardless
    of what timezone the machine running this is set to."""
    return datetime.now(IST)
