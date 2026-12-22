"""Offline release regressions; no provider calls, delivery or production writes."""
import contextlib
import importlib
import io
import os
from pathlib import Path
import sys
import socket
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

from test_run_status import pika, FALLBACK
from tools import state_store
from tools.collection_health import CollectionItems, summarize_sources
from dashboard.data import load_dashboard_collection


class StateIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.json'
        self.before = b'{"weeks":[{"week":1}]}\n'
        self.path.write_bytes(self.before)

    def test_serialization_failure_preserves_old_bytes(self):
        with self.assertRaises(TypeError):
            state_store.atomic_write_json(self.path, {'weeks': [object()]})
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_replace_failure_preserves_old_bytes_and_cleans_temp(self):
        with patch.object(state_store.os, 'replace', side_effect=OSError('synthetic')), self.assertRaises(OSError):
            state_store.atomic_write_json(self.path, {'weeks': [{'week': 2}]})
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_corrupt_and_wrong_shape_state_is_never_empty_history(self):
        for value in ('{broken', '[]', '{"weeks":null}', '{"weeks":["bad"]}', '{}'):
            with self.subTest(value=value):
                self.path.write_text(value)
                with self.assertRaises(state_store.StateStoreError):
                    state_store.read_collection(self.path, 'weeks')

    def test_missing_and_valid_state_are_distinct_from_corrupt(self):
        self.assertEqual(state_store.read_collection(self.path, 'weeks'), [{'week': 1}])
        self.path.unlink()
        self.assertEqual(state_store.read_collection(self.path, 'weeks'), [])
        state_store.atomic_write_json(self.path, {'weeks': [{'week': 3}]})
        self.assertEqual(state_store.read_collection(self.path, 'weeks'), [{'week': 3}])

    def test_real_project_and_seen_loaders_fail_closed_on_corruption(self):
        project = importlib.import_module('project_generator')
        self.path.write_text('{corrupt')
        with patch.object(project, 'HISTORY_FILE', str(self.path)), self.assertRaises(state_store.StateStoreError):
            project.load_history()
        with patch.object(pika, 'SEEN_FILE', str(self.path)), self.assertRaises(state_store.StateStoreError):
            pika.load_seen()

    def test_corrupt_project_week_metadata_does_not_restart_progress(self):
        project = importlib.import_module('project_generator')
        self.path.write_text('{"weeks":[{}]}')
        with patch.object(project, 'HISTORY_FILE', str(self.path)), self.assertRaises(state_store.StateStoreError):
            project.load_history()

    def test_activity_write_does_not_overwrite_corrupt_state(self):
        logger = importlib.import_module(pika.save_activity_run.__module__)
        self.path.write_text('{corrupt')
        with patch.object(logger, 'ACTIVITY_LOG_FILE', str(self.path)), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(logger.save_activity_run('2026-11-05', 'schedule', {}))
        self.assertEqual(self.path.read_text(), '{corrupt')


class ReleaseBehaviorTests(unittest.TestCase):
    def setUp(self):
        for target in ('connect', 'connect_ex'):
            blocker = patch.object(socket.socket, target, side_effect=AssertionError('No network'))
            blocker.start()
            self.addCleanup(blocker.stop)
        pika._activity.clear()

    def test_retired_entry_points_stay_removed(self):
        self.assertFalse((Path(__file__).parent / 'tools/scheduler.py').exists())
        self.assertIsNone(getattr(sys.modules['scraper'], 'scrape_internshala', None))

    def test_exception_diagnostics_do_not_echo_private_payloads(self):
        error = RuntimeError('private-token=https://example.invalid/?secret=private-profile')
        self.assertEqual(pika.safe_error_message(error), 'RuntimeError')
        known = RuntimeError('Weekly project temporarily unavailable: Gemini HTTP 504 after 3 attempts. Try again later.')
        self.assertIn('Gemini HTTP 504', pika.safe_error_message(known))

    def test_scholarship_source_outage_is_collection_failure(self):
        unavailable = CollectionItems([], {'sample-source': 'unavailable'})
        with patch.object(pika, 'scrape_buddy4study', return_value=unavailable), \
             patch.object(pika, 'scrape_nsp', return_value=unavailable), \
             patch.object(pika, 'scrape_ecss', return_value=unavailable), \
             patch.object(pika, 'send_alert', return_value=FALLBACK), \
             patch.object(pika, 'IS_TESTING', False), contextlib.redirect_stdout(io.StringIO()):
            pika.run_scholarship_finder()
        result = pika._activity['Scholarship Finder']
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(result['delivered'])

    def test_total_github_outage_is_failed_even_if_warning_delivered(self):
        github = importlib.import_module(pika.fetch_github_trending.__module__)
        with patch.object(github, 'fetch_with_retry', side_effect=TimeoutError), \
             patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'send_alert', return_value=FALLBACK), contextlib.redirect_stdout(io.StringIO()):
            pika.run_github_trending()
        result = pika._activity['GitHub Trending']
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(result['delivered'])
        self.assertEqual(result['diagnostics']['collection_status'], 'unavailable')

    def test_total_hackathon_outage_retains_saved_leads_without_claiming_success(self):
        hacks = importlib.import_module(pika.scrape_devfolio.__module__)
        with patch.object(hacks, 'fetch_with_retry', side_effect=TimeoutError), \
             patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'send_alert', return_value=FALLBACK) as send, contextlib.redirect_stdout(io.StringIO()):
            pika.run_hackathon_finder()
        self.assertEqual(pika._activity['Hackathon Finder']['status'], 'failed')
        self.assertTrue(pika._activity['Hackathon Finder']['delivered'])
        self.assertIn('Collection coverage', send.call_args.args[1])

    def test_source_health_distinguishes_partial_outage_from_verified_empty(self):
        good = CollectionItems([], {'sourceA': 'ok'})
        bad = CollectionItems([], {'sourceB': 'unavailable'})
        self.assertEqual(summarize_sources([good])['collection_status'], 'ok')
        self.assertEqual(summarize_sources([good, bad])['collection_status'], 'degraded')
        self.assertEqual(summarize_sources([bad])['collection_status'], 'unavailable')

    def test_hackathon_keyword_boundaries_reject_retail_poetry(self):
        hacks = importlib.import_module(pika.scrape_devfolio.__module__)
        bad = {'title': 'Retail Poetry Challenge', 'description': 'Write poems for a shop.'}
        good = {'title': 'AI developer challenge', 'description': 'Build machine learning software.'}
        self.assertEqual(hacks.filter_ai_relevant([bad, good]), [good])

    def test_telegram_chunks_bound_oversized_lines_and_emoji_without_losing_text(self):
        telegram = importlib.import_module(pika.send_to_telegram.__module__)
        for text in ('x' * 9000, '😀' * 4500, 'short\n' + 'x' * 8000, 'x' * 3999 + '\n😀' * 5000):
            with self.subTest(length=len(text)):
                chunks = telegram.split_message(text)
                self.assertEqual(''.join(chunks), text)
                self.assertTrue(all(0 < len(c.encode('utf-16-le')) // 2 <= 4000 for c in chunks))

    def test_telegram_partial_chunk_failure_is_not_success(self):
        telegram = importlib.import_module(pika.send_to_telegram.__module__)
        bot = AsyncMock()
        bot.__aenter__.return_value = bot
        bot.send_message.side_effect = [object(), RuntimeError('synthetic')]
        with patch.object(telegram, 'Bot', return_value=bot), \
             patch.object(telegram, 'TELEGRAM_TOKEN', 'fake'), patch.object(telegram, 'CHANNEL_ID', 'fake'), \
             patch.object(telegram.asyncio, 'sleep', new=AsyncMock()), contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(telegram.send_to_telegram('x' * 9000))
        self.assertEqual(bot.send_message.await_count, 2)

    def test_truncated_slack_post_uses_fallback_for_the_complete_report(self):
        slack = importlib.import_module(pika.send_to_slack.__module__)
        receipt = {'ok': True, 'response_metadata': {'warnings': ['message_truncated']}}
        with patch.object(slack.client, 'chat_postMessage', return_value=receipt), \
             patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'send_to_telegram', return_value=True) as fallback:
            result = pika.send_alert('#example', 'Complete report')
        fallback.assert_called_once_with('Complete report')
        self.assertEqual(result, {'slack': False, 'telegram': True, 'overall': True})

    def test_slack_source_text_cannot_inject_special_mentions(self):
        slack = importlib.import_module(pika.send_to_slack.__module__)
        with patch.object(slack.client, 'chat_postMessage', return_value={'ok': True}) as send:
            slack.send_to_slack('#example', 'Source <!channel> <@U123> & text')
        self.assertEqual(send.call_args.kwargs['text'], 'Source &lt;!channel&gt; &lt;@U123&gt; &amp; text')

    def test_scholarship_profile_fields_are_private_opt_in(self):
        module = importlib.import_module(pika.format_scholarship_message.__module__)
        with patch.dict(os.environ, {}, clear=True):
            report = module.format_scholarship_message([])
        self.assertNotIn('CGPA:', report)
        self.assertNotIn('Income:', report)
        with patch.dict(os.environ, {'PIKA_INCLUDE_PROFILE_DETAILS': 'true'}, clear=True):
            self.assertIn('CGPA:', module.format_scholarship_message([]))


    def test_actions_never_includes_scholarship_profile_even_with_opt_in(self):
        for event in ('workflow_dispatch', 'schedule'):
            with self.subTest(event=event), patch.dict(os.environ, {
                    'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': event,
                    'PIKA_INCLUDE_PROFILE_DETAILS': 'true'}, clear=True):
                report = pika.format_scholarship_message([])
                for label in ('CGPA:', 'Income:', 'Category:', '12th:'):
                    self.assertNotIn(label, report)


class DashboardStateTests(unittest.TestCase):
    def test_invalid_state_is_visible_and_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for data in ('{corrupt', '[]', '{"runs":[{"timestamp":"bad","features":{}}]}',
                         '{"runs":[{"timestamp":"2026-11-05","features":[]}]}'):
                path = root / 'activity_log.json'
                path.write_text(data)
                items, problem = load_dashboard_collection(root, path.name, 'runs')
                self.assertEqual(items, [])
                self.assertIsNotNone(problem)
                self.assertEqual(path.read_text(), data)

    def test_empty_feature_mapping_is_valid_empty_view(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'activity_log.json').write_text('{"runs":[{"timestamp":"2026-11-05","features":{}}]}')
            items, problem = load_dashboard_collection(root, 'activity_log.json', 'runs')
            self.assertEqual(len(items), 1)
            self.assertIsNone(problem)
