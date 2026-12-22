# Pika — Scholarship Profile Config (EXAMPLE)
#
# Copy this file to profile_config.py (same folder) and fill in your
# own real details. profile_config.py is gitignored, so your actual
# income, CGPA, and other personal figures never get committed —
# only this example template with placeholder values does.
#
#   cp tools/profile_config.example.py tools/profile_config.py
#
# Then edit tools/profile_config.py with your real numbers.
# GitHub Actions uses PIKA_PROFILE_* secrets instead.
# If any PIKA_PROFILE_* environment variable is present locally, the
# environment profile takes precedence and must contain all five required
# fields: cgpa, category, income, marks_12th, college. No partial merging.

PROFILE = {
    "name": "Your Full Name",
    "degree": "B.Tech",
    "branch": "Your Branch",
    "year": 3,
    "cgpa": 8.0,
    "state": "Your State",
    "category": "General",
    "income": 500000,
    "gender": "Prefer not to say",
    "marks_12th": 90.0,
    "marks_10th": 90.0,
    "certifications": [],
    "college": "Your College Name"
}
