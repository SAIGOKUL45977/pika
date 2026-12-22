"""Saved discovery leads must not invent current application windows."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from tools.hackathon_finder import get_known_hackathons, format_hackathon_message


class HackathonFreshnessTests(unittest.TestCase):
    def test_saved_leads_do_not_advertise_obsolete_application_windows(self):
        with patch('tools.hackathon_finder.now_ist', return_value=datetime(2026, 11, 10, tzinfo=timezone.utc)):
            report = format_hackathon_message(get_known_hackathons())
        for obsolete in ('Expected Jan 2026 submission window', 'Expected Jan–Feb 2026'):
            self.assertNotIn(obsolete, report)
        self.assertIn('saved discovery leads', report)


if __name__ == '__main__':
    unittest.main()
