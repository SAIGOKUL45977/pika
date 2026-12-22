"""File acknowledgements, fallback and history gates with no external delivery."""

import contextlib
import io
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from slack_sdk.errors import SlackApiError
import test_run_status as runner_tests
import slack_alert
import telegram_alert

pika = runner_tests.pika
example_project = runner_tests.example_project
FALLBACK = runner_tests.FALLBACK


class ProjectDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.harness = runner_tests.RunStatusTests()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        self.brief, self.entry = example_project()
        self.path = pika.PROJECT_GUIDE_DIR / 'guide.docx'
        self.path.write_bytes(b'PK offline document fixture')

    def run_project(self):
        return self.harness.run_features([('Project Generator', pika.run_project_generator)])

    def test_preview_creates_word_file_without_uploads_or_history(self):
        with patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)), \
             patch.object(pika, 'send_document_to_slack') as slack, \
             patch.object(pika, 'send_document_to_telegram') as telegram, \
             patch.object(pika, 'record_project_success') as history:
            self.assertEqual(self.run_project(), 0)
        slack.assert_not_called();telegram.assert_not_called();history.assert_not_called()
        self.assertTrue((pika.PROJECT_GUIDE_DIR / 'pika-week-01-sports.docx').is_file())
        self.assertEqual(pika._activity['Project Generator']['status'], 'previewed')

    def test_slack_file_success_does_not_send_telegram_and_records_week(self):
        with patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)) as generate, \
             patch.object(pika, 'send_document_to_slack', return_value=True) as slack, \
             patch.object(pika, 'send_document_to_telegram') as telegram, \
             patch.object(pika, 'record_project_success', return_value=True) as history, \
             patch.object(pika, 'save_activity_run', return_value=True):
            self.assertEqual(self.run_project(), 0)
        generate.assert_called_once();slack.assert_called_once();telegram.assert_not_called()
        history.assert_called_once_with(self.entry)
        self.assertEqual(pika._activity['Project Generator']['channel'], 'slack')

    def test_slack_failure_falls_back_with_same_file_and_records_one_week(self):
        with patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)) as generate, \
             patch.object(pika, 'send_document_to_slack', return_value=False) as slack, \
             patch.object(pika, 'send_document_to_telegram', return_value=True) as telegram, \
             patch.object(pika, 'record_project_success', return_value=True) as history, \
             patch.object(pika, 'save_activity_run', return_value=True):
            self.assertEqual(self.run_project(), 0)
        generate.assert_called_once();history.assert_called_once_with(self.entry)
        self.assertEqual(slack.call_args.args[1:], telegram.call_args.args)
        self.assertEqual(pika._activity['Project Generator']['channel'], 'telegram')

    def test_delivery_retry_reuses_one_document_and_records_once(self):
        with (patch.object(pika, 'IS_TESTING', False),
              patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)) as generate,
              patch.object(pika, 'write_project_document', return_value=self.path) as render,
              patch.object(pika, 'send_document_to_slack', side_effect=[False, True]) as slack,
              patch.object(pika, 'send_document_to_telegram', return_value=False) as telegram,
              patch.object(pika, 'record_project_success', return_value=True) as history,
              patch.object(pika, 'save_activity_run', return_value=True)):
            self.assertEqual(self.run_project(), 0)
        generate.assert_called_once()
        render.assert_called_once()
        self.assertEqual(slack.call_count, 2)
        self.assertEqual(slack.call_args_list[0], slack.call_args_list[1])
        telegram.assert_called_once()
        history.assert_called_once_with(self.entry)

    def test_render_retry_reuses_guide_only_within_same_run(self):
        with (patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)) as generate,
              patch.object(pika, 'write_project_document',
                           side_effect=[RuntimeError('offline'), self.path, self.path]) as render,
              patch.object(pika, 'send_document_to_slack') as slack,
              patch.object(pika, 'send_document_to_telegram') as telegram,
              patch.object(pika, 'record_project_success') as history):
            self.assertEqual(self.run_project(), 0)
            generate.assert_called_once()
            self.assertEqual(render.call_count, 2)
            self.assertEqual(self.run_project(), 0)
            self.assertEqual(generate.call_count, 2)
            self.assertEqual(render.call_count, 3)
        slack.assert_not_called()
        telegram.assert_not_called()
        history.assert_not_called()

    def test_both_file_deliveries_fail_without_consuming_week(self):
        with patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, "send_alert", return_value=runner_tests.NO_DELIVERY) as alert, \
             patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)), \
             patch.object(pika, 'send_document_to_slack', return_value=False), \
             patch.object(pika, 'send_document_to_telegram', return_value=False), \
             patch.object(pika, 'record_project_success') as history, \
             patch.object(pika, 'save_activity_run', return_value=True):
            self.assertEqual(self.run_project(), 1)
        alert.assert_called_once()
        history.assert_not_called()
        self.assertEqual(pika._activity['Project Generator']['status'], 'failed')

    def test_word_creation_failure_blocks_all_file_uploads(self):
        with patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)), \
             patch.object(pika, 'write_project_document', side_effect=RuntimeError('creation failed')), \
             patch.object(pika, 'send_document_to_slack') as slack, \
             patch.object(pika, 'send_document_to_telegram') as telegram, \
             patch.object(pika, 'record_project_success') as history, \
             patch.object(pika, 'save_activity_run', return_value=True), \
             patch.object(pika, 'alert_failure'):
            self.assertEqual(self.run_project(), 1)
        slack.assert_not_called();telegram.assert_not_called();history.assert_not_called()

    def test_successful_file_delivery_with_failed_history_write_still_fails_run(self):
        with patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'generate_project_guide', return_value=(self.brief, self.entry)), \
             patch.object(pika, 'send_project_document', return_value=FALLBACK), \
             patch.object(pika, 'record_project_success', return_value=False), \
             patch.object(pika, 'save_activity_run', return_value=True):
            self.assertEqual(self.run_project(), 1)
        self.assertTrue(pika._activity['Project Generator']['delivered'])
        self.assertEqual(len(pika._persistence_failures), 1)

    def test_slack_upload_uses_channel_id_and_single_file_with_intro(self):
        with patch.object(slack_alert.client, 'files_upload_v2', return_value={'ok': True, 'files': [{'id': 'FEXAMPLE'}]}) as upload:
            self.assertTrue(slack_alert.send_document_to_slack('C0123456789', self.path, 'Week 1 <@unsafe>'))
        self.assertEqual(upload.call_args.kwargs['channel'], 'C0123456789')
        self.assertEqual(upload.call_args.kwargs['file'], str(self.path))
        self.assertEqual(upload.call_args.kwargs['filename'], self.path.name)
        self.assertEqual(upload.call_args.kwargs['initial_comment'], 'Week 1 &lt;@unsafe&gt;')

    def test_slack_requires_file_acknowledgement_and_never_posts_intro_alone(self):
        for response in ({'ok': False}, {'ok': True}, {'ok': True, 'files': []}, {'ok': True, 'files': [{}]}):
            with self.subTest(response=response), patch.object(slack_alert.client, 'files_upload_v2', return_value=response), \
                 patch.object(slack_alert.client, 'chat_postMessage') as text:
                self.assertFalse(slack_alert.send_document_to_slack('C0123456789', self.path, 'Intro'))
            text.assert_not_called()

    def test_missing_or_named_slack_channel_never_creates_an_unshared_file(self):
        for channel in ('', '#pika-projects', 'private-channel-value'):
            with self.subTest(channel=channel), patch.object(slack_alert.client, 'files_upload_v2') as upload:
                self.assertFalse(slack_alert.send_document_to_slack(channel, self.path, 'Intro'))
            upload.assert_not_called()

    def test_slack_errors_are_sanitized_and_available_for_fallback(self):
        for error in (RuntimeError('private-token-in-exception'), SlackApiError('private-token-in-exception', {'error': 'missing_scope'})):
            output = io.StringIO()
            with patch.object(slack_alert.client, 'files_upload_v2', side_effect=error), contextlib.redirect_stdout(output):
                self.assertFalse(slack_alert.send_document_to_slack('C0123456789', self.path, 'Intro'))
            self.assertNotIn('private-token-in-exception', output.getvalue())

    def telegram_bot(self, response):
        bot = MagicMock()
        bot.__aenter__ = AsyncMock(return_value=bot)
        bot.__aexit__ = AsyncMock(return_value=False)
        bot.send_document = AsyncMock(return_value=response)
        return bot

    def test_telegram_sends_actual_bytes_closes_client_and_confirms_document(self):
        bot = self.telegram_bot(SimpleNamespace(document=SimpleNamespace(file_id='offline-document-id')))
        captured = []
        async def capture(**kwargs):
            captured.append(kwargs)
            self.assertEqual(kwargs['document'].read(), self.path.read_bytes())
            return SimpleNamespace(document=SimpleNamespace(file_id='offline-document-id'))
        bot.send_document.side_effect = capture
        with patch.object(telegram_alert, 'TELEGRAM_TOKEN', 'fictitious-token'), \
             patch.object(telegram_alert, 'CHANNEL_ID', 'offline-channel'), \
             patch.object(telegram_alert, 'Bot', return_value=bot) as factory:
            self.assertTrue(telegram_alert.send_document_to_telegram(self.path, 'Short intro'))
            self.assertTrue(telegram_alert.send_document_to_telegram(self.path, 'Short intro'))
        self.assertEqual(factory.call_count, 2)
        self.assertEqual(bot.__aexit__.await_count, 2)
        self.assertEqual(captured[0]['filename'], self.path.name)
        self.assertEqual(captured[0]['caption'], 'Short intro')
        self.assertTrue(captured[0]['document'].closed)

    def test_telegram_text_only_response_is_not_document_delivery(self):
        bot = self.telegram_bot(SimpleNamespace(document=None))
        with patch.object(telegram_alert, 'TELEGRAM_TOKEN', 'fictitious-token'), \
             patch.object(telegram_alert, 'CHANNEL_ID', 'offline-channel'), \
             patch.object(telegram_alert, 'Bot', return_value=bot):
            self.assertFalse(telegram_alert.send_document_to_telegram(self.path, 'Short intro'))

    def test_telegram_missing_config_and_long_caption_skip_network(self):
        with patch.object(telegram_alert, '_send_document_async') as send:
            with patch.object(telegram_alert, 'TELEGRAM_TOKEN', None):
                self.assertFalse(telegram_alert.send_document_to_telegram(self.path, 'Intro'))
            with patch.object(telegram_alert, 'TELEGRAM_TOKEN', 'fictitious-token'), \
                 patch.object(telegram_alert, 'CHANNEL_ID', 'offline-channel'):
                self.assertFalse(telegram_alert.send_document_to_telegram(self.path, '🎓' * 513))
        send.assert_not_called()

    def test_telegram_errors_do_not_leak_exception_content(self):
        bot = self.telegram_bot(None)
        bot.send_document.side_effect = RuntimeError('private-token-in-exception')
        output = io.StringIO()
        with patch.object(telegram_alert, 'TELEGRAM_TOKEN', 'fictitious-token'), \
             patch.object(telegram_alert, 'CHANNEL_ID', 'offline-channel'), \
             patch.object(telegram_alert, 'Bot', return_value=bot), contextlib.redirect_stdout(output):
            self.assertFalse(telegram_alert.send_document_to_telegram(self.path, 'Intro'))
        self.assertNotIn('private-token-in-exception', output.getvalue())
        bot.__aexit__.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
