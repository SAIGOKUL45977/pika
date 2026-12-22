"""Offline lifecycle regression with a frozen clock."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch
from tools.hackathon_finder import classify_hackathon_status, format_hackathon_message


class HackathonStatusTests(unittest.TestCase):
    def test_closing_soon(self):
        event = {'title': 'AI regression event', 'description': 'Machine learning',
                 'prize': 'Check website', 'deadline': '13 Nov 2026',
                 'team_size': 'Not stated', 'link': 'https://example.org/event',
                 'source': 'Offline fixture', 'urgent': False}
        with patch('tools.hackathon_finder.now_ist', return_value=datetime(2026, 11, 10, tzinfo=timezone.utc)):
            self.assertEqual(classify_hackathon_status(event), 'CLOSING_SOON')
            report = format_hackathon_message([event])
        self.assertIn('STATUS: ' + 'CLOSING_SOON', report)
        self.assertNotIn('Check website', report)


if __name__ == '__main__':
    unittest.main()
