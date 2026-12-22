"""Optional real Streamlit smoke checks with synthetic state in a temporary tree."""
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest


@unittest.skipUnless(importlib.util.find_spec('streamlit'), 'Dashboard dependencies not installed')
class DashboardUITests(unittest.TestCase):
    def check_dashboard(self, activity):
        from streamlit.testing.v1 import AppTest
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = Path(__file__).parent
            shutil.copytree(source / 'dashboard', root / 'dashboard')
            shutil.copytree(source / 'tools', root / 'tools')
            (root / 'memory').mkdir()
            (root / 'memory/activity_log.json').write_text(activity)
            (root / 'memory/project_history.json').write_text('{"weeks":[]}')
            (root / 'memory/seen_internships.json').write_text('{"links":[]}')
            app = AppTest.from_file(str(root / 'dashboard/app.py')).run(timeout=20)
            self.assertEqual(len(app.exception), 0)
            return [element.value for element in app.error], [element.value for element in app.info]

    def test_corrupt_state_is_reported_in_the_actual_dashboard(self):
        errors, _ = self.check_dashboard('{corrupt')
        self.assertTrue(any('unreadable' in message for message in errors))

    def test_actual_dashboard_handles_runs_without_feature_rows(self):
        errors, messages = self.check_dashboard(json.dumps({'runs': [
            {'timestamp': '2026-11-05', 'features': {}}]}))
        self.assertEqual(errors, [])
        self.assertTrue(any('no feature outcomes' in message for message in messages))
