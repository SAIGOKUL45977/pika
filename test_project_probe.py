import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import project_probe as lab
from tools.project_backups import reviewed_backup
from tools.project_stages import CORE, NOTES


class ProbeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        env = patch.dict(os.environ, dict(GITHUB_EVENT_NAME='workflow_dispatch',
                                         GROQ_API_KEY='fake', GEMINI_API_KEY='fake'), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_offline(self):
        with patch.object(lab.generator, 'call_gemini') as gem, patch.object(lab.project_groq, '_request') as groq:
            for week in [4, 5, 6]:
                r = lab.probe('offline', week, self.path)
                self.assertTrue(r['passed'], r)
                self.assertEqual(r['groq_simulated'], 1)
            gem.assert_not_called()
            groq.assert_not_called()

    def test_missing_key(self):
        del os.environ['GROQ_API_KEY']
        self.assertFalse(lab.probe('groq', 5, self.path)['passed'])

    def test_backup_does_not_pass_live_test(self):
        with patch.object(lab.project_groq, '_request', side_effect=lab.generator.ProjectValidationError('test')):
            r = lab.probe('groq', 5, self.path)
            self.assertFalse(r['passed'])
            self.assertEqual(r['actual'], 'reviewed_backup')

    def test_provider_routing(self):
        data = reviewed_backup(dict(week=5, domain='Healthcare', difficulty='Intermediate'))
        def response(keys):
            return json.dumps({k:data[k] for k in keys if k in data and k not in ('dataset_name','dataset_url','dataset_instructions')})
        with patch.object(lab.generator, 'call_gemini', side_effect=[response(CORE), response(NOTES)]) as gem, \
                patch.object(lab.project_groq, '_request', return_value=response(CORE+NOTES)) as groq:
            for mode in ['gemini', 'groq']:
                r = lab.probe(mode, 5, self.path)
                self.assertTrue(r['passed'], r)
            self.assertEqual(gem.call_count, 2)
            self.assertEqual(groq.call_count, 1)

    def test_diagnostics_discard_private_text(self):
        events = lab.safe_events(
            'Project request diagnostics: {"model":"PRIVATE","outcome":"http_504","body":"PRIVATE"}\n'
            'Project Groq failure: 400 json_validate_failed\n'
            'Project starter rejected: Project formatting: requirements=PRIVATE\n'
            'Project request diagnostics: PRIVATE\nPRIVATE')
        self.assertEqual(events, [
            dict(provider='gemini', model='custom', outcome='http_504'),
            dict(provider='groq', status='400', category='json_validate_failed'),
            dict(event='starter rejected', reasons=['requirements', 'Project formatting'])])

    def test_rejected_live_response(self):
        with patch.object(lab.project_groq, '_request', return_value='PRIVATE'):
            report = lab.probe('groq', 5, self.path)
        self.assertFalse(report['passed'])
        self.assertEqual(report['groq_live'], 2)
        self.assertIn('malformed stage JSON', str(report['diagnostics']))
        self.assertNotIn('PRIVATE', json.dumps(report))

    def test_week5_schema_retry_is_bounded_and_private(self):
        data = reviewed_backup(dict(week=5, domain='Healthcare', difficulty='Intermediate'))
        valid = json.dumps({k:data[k] for k in CORE+NOTES if not k.startswith('dataset_')})
        invalid = '{"wrapper":"PRIVATE"}'
        for second, passed in [(valid, True), (invalid, False)]:
            with patch.object(lab.project_groq, '_request', side_effect=[invalid, second]) as api:
                report = lab.probe('groq', 5, self.path)
                self.assertEqual(api.call_count, 2)
                self.assertNotIn('PRIVATE', api.call_args.args[1])
                self.assertNotIn('PRIVATE', json.dumps(report))
                self.assertEqual(report['passed'], passed, report)
                self.assertIn('schema_retry', str(report['diagnostics']))

    def test_week5_retry_requires_every_note_and_no_extra_keys(self):
        with patch.object(lab.project_groq, '_request', side_effect=[
                lab.project_groq._InvalidJSON(), '{}']) as api:
            report = lab.probe('groq', 5, self.path)
        self.assertFalse(report['passed'])
        self.assertEqual(api.call_count, 2)
        for call in api.call_args_list:
            spec = lab.project_groq.response_format(call.kwargs['fields'])['json_schema']
            self.assertTrue(spec['strict'])
            shape = spec['schema']
            self.assertFalse(shape['additionalProperties'])
            self.assertEqual(set(shape['required']), set(shape['properties']))
            self.assertTrue(set(NOTES).issubset(shape['required']))
            self.assertNotIn('dataset_url', shape['required'])
