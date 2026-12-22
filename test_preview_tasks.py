"""Offline dispatch, privacy and scholarship regressions."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_run_status import pika
import scholarship_finder as finder


class PreviewTests(unittest.TestCase):
    def test_each_task_runs_alone_and_never_records_activity(self):
        for selected, _ in pika.FEATURE_RUNNERS:
            calls = []

            def run(name):
                calls.append(name)
                pika.record_activity(name, found=1, delivered=False)

            runners = [(name, lambda n=name: run(n)) for name, _ in pika.FEATURE_RUNNERS]
            with self.subTest(task=selected), patch.object(pika, 'FEATURE_RUNNERS', runners), \
                    patch.object(pika, 'PREVIEW_TASK', selected), patch.object(pika, 'IS_TESTING', True), \
                    patch.object(pika, 'save_activity_run') as save, contextlib.redirect_stdout(io.StringIO()):
                pika.run_pika()
                self.assertEqual(calls, [selected])
                save.assert_not_called()

    def test_schedule_ignores_selection_and_unknown_preview_fails_closed(self):
        with patch.object(pika, 'PREVIEW_TASK', 'unknown'):
            with patch.object(pika, 'IS_TESTING', False):
                self.assertEqual(len(pika.selected_runners()), 6)
            with patch.object(pika, 'IS_TESTING', True), self.assertRaises(ValueError):
                pika.selected_runners()

    def test_scholarship_artifact_is_silent_and_value_free(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                'GITHUB_EVENT_NAME': 'workflow_dispatch', 'PIKA_EXPORT_PREVIEWS': 'true',
                'PIKA_INCLUDE_PROFILE_DETAILS': 'true'}), \
                patch.object(pika, 'PROJECT_GUIDE_DIR', Path(tmp) / 'project-guides'), \
                patch.object(pika, 'IS_TESTING', True), patch.object(pika, 'send_to_slack') as slack, \
                patch.object(pika, 'send_to_telegram') as telegram, contextlib.redirect_stdout(output):
            result = pika.send_alert('#pika-scholarships', finder.format_scholarship_message([]))
            text = (Path(tmp) / 'reports/pika-scholarships.txt').read_text(encoding='utf-8')
            self.assertIn('Pika Scholarship Report', text)
            self.assertNotIn('Pika Scholarship Report', output.getvalue())
            self.assertNotIn('CGPA:', text)
            self.assertFalse(result['overall'])
            slack.assert_not_called()
            telegram.assert_not_called()


class MatchingTests(unittest.TestCase):
    def test_mixed_degree_schemes_are_reviewable(self):
        for text in ('Undergraduate and postgraduate', 'UG / Postgraduate', 'B.Tech and postgraduate'):
            self.assertIn('Needs verification', finder.check_eligibility(text, {'degree': 'B.Tech'}))
        self.assertIn('Not applicable', finder.check_eligibility('Postgraduate only', {'degree': 'B.Tech'}))

    def test_separate_renewals_and_special_rules_from_review(self):
        with patch.object(finder, 'PROFILE', {}):
            items = [finder._item('College award', 'a', 'NSP'),
                     finder._item('Existing award', 'b', 'NSP', application_kind='Renewal only'),
                     finder._item('For Girl Students', 'c', 'NSP')]
            report = finder.format_scholarship_message(items + finder.get_known_scholarships())
        self.assertIn('Missing fields', report)
        self.assertIn('review (0 shown)', report)
        self.assertIn('1 listing lacks course evidence', report)
        self.assertLess(report.index('Specific conditions'), report.index('For Girl Students'))
        self.assertLess(report.index('Renewal only'), report.index('Existing award'))
        self.assertNotIn('Saved discovery links', report)
