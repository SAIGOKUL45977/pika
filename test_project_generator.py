"""Exercise Gemini's real SDK retry path with HTTP responses, never live services."""

import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

import httpx
from google import genai

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import project_generator as project
from project_brief import ProjectValidationError, StarterSourceError
from test_project_brief import fixture


REAL_CLIENT = genai.Client
SUCCESS = {"candidates": [{"content": {"parts": [{"text": "  Example brief  "}]}}]}


def guide_response(source='raise AssertionError("generated source must not run")\n',
                   requirements=None):
    guide = fixture()
    guide['files'][0]['content'] = source
    if requirements is not None:
        guide['requirements'] = requirements
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(guide)}]}}]}


def stage_response(data):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(data)}]}}]}


class GeminiRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.close_calls = []
        self.outcomes = []
        for fixture in (
            patch.dict(os.environ, {}, clear=True),
            patch.object(project, "GEMINI_API_KEY", "fictitious-test-key"),
            patch.object(socket.socket, "connect", side_effect=AssertionError("No network")),
            patch.object(socket.socket, "connect_ex", side_effect=AssertionError("No network")),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)
        sleep_fixture = patch("time.sleep")
        self.sleep = sleep_fixture.start()
        self.addCleanup(sleep_fixture.stop)
        client_fixture = patch.object(project.genai, "Client", side_effect=self.make_client)
        self.client_factory = client_fixture.start()
        self.addCleanup(client_fixture.stop)

    def respond(self, request):
        self.requests.append(request)
        if not self.outcomes:
            raise AssertionError("Unexpected extra Gemini request")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, dict):
            return httpx.Response(200, json=outcome)
        return httpx.Response(outcome, json={"error": {
            "code": outcome, "message": "private-provider-payload",
            "status": "UNAVAILABLE" if outcome == 503 else "EXAMPLE_ERROR",
        }})

    def make_client(self, **kwargs):
        transport_client = httpx.Client(transport=httpx.MockTransport(self.respond), **(kwargs["http_options"].client_args or {}))
        # The SDK deliberately leaves caller-supplied transports open.
        self.addCleanup(transport_client.close)
        kwargs["http_options"].httpx_client = transport_client
        client = REAL_CLIENT(**kwargs)
        close_fixture = patch.object(client, "close", wraps=client.close)
        self.close_calls.append(close_fixture.start())
        self.addCleanup(close_fixture.stop)
        return client

    def generate(self, outcomes, **kwargs):
        self.outcomes = list(outcomes)
        with contextlib.redirect_stdout(io.StringIO()):
            return project.call_gemini("fictitious prompt", **kwargs)

    def run_weekly(self, outcomes):
        from test_run_status import pika, NO_DELIVERY
        self.outcomes = list(outcomes)
        with (patch.object(project, "load_history", return_value=[{}] * 3),
              patch.object(pika, "_activity", {}),
              patch.object(pika, "IS_TESTING", True),
              patch.object(pika, "write_project_document", return_value=Path("guide.docx")) as write,
              patch.object(pika, "send_project_document", return_value=NO_DELIVERY) as preview,
              patch.object(pika, "record_project_success") as history,
              patch.object(pika, "send_alert") as alert,
              contextlib.redirect_stdout(io.StringIO()) as log):
            pika._run_feature_with_retry("Project Generator", pika.run_project_generator)
            status = pika._activity["Project Generator"]["status"]
        self.assertEqual(write.call_count, int(status == "previewed"))
        self.assertEqual(preview.call_count, write.call_count)
        self.assertEqual(alert.call_count, int(status == "failed"))
        history.assert_not_called()
        self.assertEqual(project.active_model(), "gemini-3.8-flash")
        self.assertNotIn("private-provider-payload", log.getvalue())
        self.assertNotIn("fictitious-test-key", log.getvalue())
        self.assertFalse(self.outcomes)
        return status, log.getvalue()

    def assert_route(self, *versions):
        self.assertEqual([r.url.path.split('/')[-1] for r in self.requests],
                         [f'gemini-{v}-flash:generateContent' for v in versions])

    def staged(self):
        from tools.project_stages import CORE, NOTES
        os.environ['PIKA_PROJECT_STAGED'] = 'true'
        data = fixture()
        return {k: data[k] for k in CORE}, {k: data[k] for k in NOTES}

    def test_staged_repairs_only_second_module_after_primary_timeout(self):
        core, notes = self.staged()
        core['files'].append({'path': 'weather.py', 'content':
            "def predict(data):\n    current = data.get('current_weather', {})\n"
            "    return current.get('temperature', 0)"})
        fixed = "def predict(data):\n    return data['current_weather']['temperature']"
        brief, entry = self.generate_guide([504, stage_response(core),
            stage_response({'content': fixed}), stage_response(notes)])
        self.assert_route('3.8', '3.6', '3.6', '3.6')
        self.assertEqual(entry['source'], 'generated')
        self.assertEqual(brief['files'][0], core['files'][0])
        self.assertEqual(brief['files'][1]['content'].strip(), fixed)
        self.assertNotIn(b'math.sqrt', self.requests[2].content)
        config = json.loads(self.requests[2].content)['generationConfig']
        self.assertEqual(config['responseJsonSchema']['required'], ['content'])

    def transport_stages(self):
        from tools.project_catalog import CATALOG
        dataset = CATALOG[4, 'Transport', 'Intermediate']
        core, notes = self.staged()
        for field in dataset.fields():
            del core[field]
        core['readme'] = 'python app.py --data ' + dataset.filename
        return core, notes

    def test_staged_notes_retry_keeps_starter(self):
        core, notes = self.transport_stages()
        status, log = self.run_weekly([stage_response(core), 503, stage_response(notes)])
        self.assertEqual(status, 'previewed')
        self.assertEqual(log.count('Project stage: starter'), 1)
        self.assertIn('Guide source: generated', log)
        self.assert_route('3.8', '3.8', '3.8')

    def test_staged_outage_uses_backup_for_week_four_but_not_three(self):
        self.staged()
        status, log = self.run_weekly([504, 503])
        self.assert_route('3.8', '3.6')
        self.assertEqual(status, 'previewed')
        self.assertIn('Guide source: reviewed_backup', log)
        with self.assertRaises(project.StopGeneration):
            self.generate_guide([504, 503])

    def test_reviewed_backup_renders_and_is_labelled(self):
        from tempfile import TemporaryDirectory
        from docx import Document
        from project_document import write_project_document, project_introduction
        self.staged()
        self.outcomes = [504, 503]
        with patch.object(project, 'load_history', return_value=[{}] * 3), \
                contextlib.redirect_stdout(io.StringIO()):
            brief, entry = project.generate_project_guide()
        self.assertEqual(entry['source'], 'reviewed_backup')
        self.assertIn('Reviewed backup', project_introduction(brief, entry))
        with TemporaryDirectory() as folder:
            path = write_project_document(brief, entry, Path(folder) / 'backup.docx',
                                          next_domain='Example')
            paragraphs = Document(path).paragraphs
            self.assertIn('Reviewed backup', paragraphs[0].text)
            self.assertEqual(sum(p.style.name.startswith('Heading') for p in paragraphs), 13)

    def test_catalog_keeps_dataset_fields_out_of_generation_and_repair(self):
        core, notes = self.transport_stages()
        fixed = {key: core[key] for key in ('readme', 'testing_steps')}
        core['readme'] = 'python app.py --data wrong.csv'
        status, log = self.run_weekly([503, stage_response(core), stage_response(fixed),
                                       stage_response(notes)])
        self.assertEqual(status, 'previewed')
        self.assertIn('missing_csv_command', log)
        self.assertIn('Guide source: generated', log)
        for request in self.requests:
            props = json.loads(request.content)['generationConfig']['responseJsonSchema']['properties']
            self.assertFalse(set(props) & {'dataset_instructions', 'dataset_url', 'dataset_name'})
            self.assertIn(b'Metro_Interstate_Traffic_Volume.csv.gz', request.content)

    def groq_transport(self, outcome, *more):
        from tools import project_groq
        os.environ.update(GROQ_API_KEY='fictitious-groq', PIKA_PROJECT_GROQ_PREVIEW='true')
        requests = []
        outcomes = iter((outcome, *more))
        def respond(request):
            requests.append(request)
            outcome = next(outcomes)
            if outcome == 'json_validate_failed':
                return httpx.Response(400, json={'error': {
                    'code': outcome, 'param': 'response_format',
                    'message': 'private-provider-payload', 'failed_generation': 'private-provider-payload'}})
            if isinstance(outcome, int):
                return httpx.Response(outcome, json={'error': {
                    'message': 'private-provider-payload', 'param': 'response_format',
                    'failed_generation': 'private-provider-payload'}})
            return httpx.Response(200, json={'id': 'test', 'object': 'chat.completion',
                'created': 1, 'model': project_groq.MODEL, 'choices': [
                    {'index': 0, 'finish_reason': 'stop',
                     'message': {'role': 'assistant', 'content': json.dumps(outcome)}}]})
        real = project_groq.groq.Groq
        def factory(**kwargs):
            self.assertEqual(kwargs['max_retries'], 0)
            return real(http_client=httpx.Client(transport=httpx.MockTransport(respond)), **kwargs)
        mock = patch.object(project_groq.groq, 'Groq', side_effect=factory)
        mock.start()
        self.addCleanup(mock.stop)
        return requests

    def test_run_109_json_retry_uses_last_slot(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport('json_validate_failed', {**core, **notes})
        status, log = self.run_weekly([503, 504])
        self.assertEqual(status, 'previewed')
        self.assertIn(b'hourly means', self.requests[0].content)
        self.assertIn('Groq json_retry (request 4/4)', log)
        self.assertIn('Guide source: generated_groq', log)
        self.assertEqual(len(requests), 2)
        self.assertIn(b'compact JSON only', requests[1].content)
        self.assertNotIn(b'private-provider-payload', requests[1].content)
        self.assertNotIn('private-provider-payload', log)

    def test_repeated_json_failure_stops(self):
        self.staged()
        requests = self.groq_transport('json_validate_failed', 'json_validate_failed')
        _, log = self.run_weekly([503, 504])
        self.assertEqual(len(requests), 2)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_json_failure_in_last_slot_stops(self):
        core, _ = self.transport_stages()
        requests = self.groq_transport('json_validate_failed')
        _, log = self.run_weekly([504, stage_response(core), 503])
        self.assertEqual(len(requests), 1)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_run_107_all_preview_recovers_without_profile_fields(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport({**core, **notes})
        os.environ.update(GITHUB_EVENT_NAME='workflow_dispatch', PIKA_TASK='All',
                          PIKA_PROFILE_COLLEGE='private-college-example')
        status, log = self.run_weekly([503, 504])
        self.assertEqual(status, 'previewed')
        self.assertIn('Guide source: generated_groq', log)
        self.assertEqual(len(requests), 1)
        self.assertNotIn(b'private-college-example', requests[0].content)
        self.assert_route('3.8', '3.6')

    def scheduled_recovery(self):
        os.environ.update(GITHUB_EVENT_NAME='schedule', GITHUB_REF='refs/heads/main',
                          PIKA_TASK='All', PIKA_PROJECT_GROQ_PREVIEW='false',
                          PIKA_PROJECT_GROQ_SCHEDULE='true')

    def test_schedule_run_111_recovers_with_groq(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport({**core, **notes})
        self.scheduled_recovery()
        _, log = self.run_weekly([504, 503])
        self.assertIn('Guide source: generated_groq', log)
        self.assertEqual(len(requests), 1)
        self.assert_route('3.8', '3.6')
        self.assertEqual(self.requests[0].extensions['timeout']['read'], 90.0)

    def test_schedule_exhausted_four_calls_uses_backup(self):
        self.staged()
        requests = self.groq_transport('json_validate_failed', 429)
        self.scheduled_recovery()
        _, log = self.run_weekly([504, 503])
        self.assertEqual(len(self.requests) + len(requests), 4)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_schedule_non_main_cannot_use_groq(self):
        self.staged()
        requests = self.groq_transport(503)
        self.scheduled_recovery()
        os.environ['GITHUB_REF'] = 'refs/heads/other'
        _, log = self.run_weekly([504, 503])
        self.assertFalse(requests)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_schedule_never_calls_preview_groq(self):
        self.staged()
        requests = self.groq_transport(503)
        os.environ.update(GITHUB_EVENT_NAME='schedule', PIKA_TASK='All')
        _, log = self.run_weekly([503, 504])
        self.assertFalse(requests)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_groq_authorization_stops_calls_but_preserves_backup(self):
        self.staged()
        requests = self.groq_transport(403)
        status, log = self.run_weekly([503, 504])
        self.assertEqual(status, 'previewed')
        self.assertEqual(len(requests), 1)
        self.assertIn('authorization failed', log)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_groq_recovers_run_98_without_sending_gemini_draft(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport({**core, **notes})
        core.update(title='private-draft', readme='python app.py --data wrong.csv')
        repair = {k: core[k] for k in ('readme', 'testing_steps')}
        status, log = self.run_weekly([503, stage_response(core), stage_response(repair)])
        self.assertEqual(status, 'previewed')
        self.assertIn('Project repair unavailable:', log)
        self.assertIn('missing_csv_command', log)
        self.assertIn('Guide source: generated_groq', log)
        self.assertEqual(len(requests), 1)
        self.assertNotIn(b'private-draft', requests[0].content)
        self.assertNotIn('private-draft', log)
        self.assertNotIn('fictitious-groq', log)
        body = json.loads(requests[0].content)
        self.assertEqual(body['response_format'], {'type': 'json_object'})
        self.assertNotIn('reasoning_effort', body)
        self.assertIn('na_values', body['messages'][0]['content'])

    def test_groq_400_logs_only_allowlisted_cause(self):
        self.staged()
        requests = self.groq_transport(400)
        status, log = self.run_weekly([504, 503])
        self.assertEqual(len(requests), 1)
        self.assertIn('Project Groq failure: 400 response_format', log)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_groq_rejects_module_outside_original_schema(self):
        core, notes = self.transport_stages()
        core['files'][0]['path'] = 'unlisted.py'
        self.groq_transport({**core, **notes})
        status, log = self.run_weekly([504, 503])
        self.assertIn('unsupported module name', log)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_run_99_csv_repair_stays_on_gemini_and_within_budget(self):
        for options, reason in [('dtype=str', 'csv_missing_policy'),
                                ('na_values=[]', 'csv_dtype'),
                                ('na_values=[], dtype=str, usecols=[0]', 'csv_raw_schema')]:
            with self.subTest(reason=reason):
                self.requests.clear()
                core, notes = self.transport_stages()
                core['requirements'] = ['pandas']
                source = 'import pandas as pd\ndef load(path):\n    return pd.read_csv(path, '
                core['files'][0]['content'] = source + options + ')'
                core['files'].append({'path': 'test_app.py', 'content': '# other-module-private\npass'})
                fixed = source + 'dtype=str, na_values=["", "?"], na_filter=True)'
                status, log = self.run_weekly([504, stage_response(core),
                    stage_response({'content': fixed}), stage_response(notes)])
                self.assert_route('3.8', '3.6', '3.6', '3.6')
                self.assertEqual(status, 'previewed')
                self.assertIn('starter_file_' + reason, log)
                self.assertIn('Guide source: generated', log)
                self.assertIn(b'na_values', self.requests[0].content)
                self.assertNotIn(b'other-module-private', self.requests[2].content)
                repair = json.loads(self.requests[2].content)
                self.assertEqual(repair['generationConfig']['responseJsonSchema']['required'], ['content'])
                self.assertIn('na_filter=True', repair['contents'][0]['parts'][0]['text'])

    def test_csv_repair_revalidated_before_notes(self):
        core, _ = self.transport_stages()
        core['requirements'] = ['pandas']
        bad = 'import pandas as pd\nx = pd.read_csv("local.csv", dtype=str)'
        core['files'][0]['content'] = bad
        status, log = self.run_weekly([504, stage_response(core), stage_response({'content': bad})])
        self.assertIn('Project repair unavailable:', log)
        self.assertIn('Guide source: reviewed_backup', log)
        self.assertNotIn('Project stage: notes', log)

    def test_run_100_groq_uses_spare_slot_for_failed_sections_only(self):
        core, notes = self.transport_stages()
        draft = {**core, **notes, 'common_errors': ['bad'], 'interview_qa': []}
        requests = self.groq_transport(draft, {k: notes[k] for k in ('common_errors', 'interview_qa')})
        status, log = self.run_weekly([503, 504])
        self.assertEqual(status, 'previewed')
        self.assertEqual(len(requests) + len(self.requests), 4)
        self.assertIn('Groq repair (request 4/4)', log)
        self.assertIn('common_errors=expected_3_got_1', log)
        self.assertIn('interview_qa=expected_3_got_0', log)
        self.assertIn('Guide source: generated_groq', log)

    def test_run_100_gemini_corrects_only_dependency_list(self):
        core, notes = self.transport_stages()
        core['requirements'] = ['pandas==2.2.3']
        status, log = self.run_weekly([stage_response(core), stage_response({'requirements': ['pandas']}),
                                       stage_response(notes)])
        self.assertIn('Guide source: generated', log)
        self.assertIn('requirements=version_constraint', log)
        self.assert_route('3.8', '3.8', '3.8')
        self.assertEqual(json.loads(self.requests[1].content)['generationConfig']
                         ['responseJsonSchema']['required'], ['requirements'])

    def test_spare_slot_after_first_model_starter_correction(self):
        core, notes = self.transport_stages()
        core['requirements'] = ['pip install pandas==2.2.3']
        fixed = {'common_errors': notes['common_errors']}
        notes['common_errors'] = ['only one']
        status, log = self.run_weekly([stage_response(core), stage_response({'requirements': ['pandas']}),
                                       stage_response(notes), stage_response(fixed)])
        self.assertEqual(status, 'previewed')
        self.assertIn('Guide source: generated', log)
        self.assert_route('3.8', '3.8', '3.8', '3.8')

    def test_notes_patch_is_limited_to_missing_list(self):
        core, notes = self.transport_stages()
        fix = {'interview_qa': notes.pop('interview_qa')}
        status, log = self.run_weekly([504, stage_response(core), stage_response(notes), stage_response(fix)])
        self.assertEqual(status, 'previewed')
        self.assertIn('Guide source: generated', log)
        self.assertEqual(json.loads(self.requests[3].content)['generationConfig']
                         ['responseJsonSchema']['required'], ['interview_qa'])

    def test_no_fifth_request_when_groq_needs_repair(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport({**core, **notes, 'testing_steps': []})
        status, log = self.run_weekly([504, stage_response(core), 503])
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(self.requests), 3)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_run108_declared_import_repair_timeout_leaves_groq_capacity(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport({**core, **notes})
        os.environ.update(GITHUB_EVENT_NAME='workflow_dispatch', PIKA_TASK='All')
        bad = json.loads(json.dumps(core))
        bad['files'][0]['content'] += '\nimport pydantic\n'
        status, log = self.run_weekly([stage_response(bad), 504])
        self.assertIn('starter_file_imports', log)
        self.assertIn('Guide source: generated_groq', log)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(requests), 1)
        self.assertNotIn(b'import pydantic', requests[0].content)

    def test_groq_bad_repairs_never_reach_the_document(self):
        core, notes = self.transport_stages()
        draft = {**core, **notes, 'testing_steps': []}
        requests = self.groq_transport(draft, {'testing_steps': core['testing_steps'], 'title': 'extra'},
                                       draft, {'testing_steps': ['incomplete']})
        for count in (2, 4):
            self.requests.clear()
            status, log = self.run_weekly([504, 503])
            self.assertEqual(len(requests), count)
            self.assertIn('Guide source: reviewed_backup', log)

    def test_groq_invalid_output_never_published(self):
        self.staged()
        requests = self.groq_transport({'unexpected': 'private-provider-payload'})
        status, log = self.run_weekly([503, 504])
        self.assertEqual(len(requests), 1)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_groq_does_not_retry_rate_limit(self):
        self.staged()
        requests = self.groq_transport(429)
        status, log = self.run_weekly([503, 504])
        self.assertEqual(len(requests), 1)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_groq_gets_fourth_call_instead_of_gemini_notes_retry(self):
        core, notes = self.transport_stages()
        requests = self.groq_transport({**core, **notes})
        status, log = self.run_weekly([504, stage_response(core), 503])
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(len(requests), 1)
        self.assertIn('Groq guide (request 4/4)', log)
        self.assertIn('Guide source: generated_groq', log)

    def test_no_key_preserves_four_gemini_slots(self):
        core, notes = self.transport_stages()
        os.environ.update(PIKA_PROJECT_GROQ_PREVIEW='true', PIKA_TASK='All')
        status, log = self.run_weekly([504, stage_response(core), 503, stage_response(notes)])
        self.assertEqual(len(self.requests), 4)
        self.assertIn('Guide source: generated', log)

    def test_groq_opt_in_required_even_with_key(self):
        self.staged()
        requests = self.groq_transport(503)
        os.environ['PIKA_PROJECT_GROQ_PREVIEW'] = 'false'
        status, log = self.run_weekly([504, 503])
        self.assertFalse(requests)
        self.assertIn('Guide source: reviewed_backup', log)

    def test_staged_auth_failure_stops_immediately(self):
        self.staged()
        status, log = self.run_weekly([401])
        self.assertEqual(status, 'failed')
        self.assertNotIn('reviewed_backup', log)
        self.assert_route('3.8')

    def test_staged_rejects_invalid_or_excess_repair(self):
        core, _ = self.transport_stages()
        core['files'][0]['content'] = 'def invalid(:'
        for repair in ({'content': 'def invalid(:'}, {'content': 'pass', 'title': 'extra'}):
            self.requests.clear()
            status, log = self.run_weekly([stage_response(core), stage_response(repair), 503])
            self.assert_route('3.8', '3.8', '3.6')
            self.assertIn('Guide source: reviewed_backup', log)
            self.assertEqual(status, 'previewed')

    def test_primary_success_and_short_outage_keep_primary(self):
        for outcomes in ([guide_response()], [503, guide_response()]):
            with self.subTest(requests=len(outcomes)):
                self.requests.clear()
                self.assertEqual(self.run_weekly(outcomes)[0], 'previewed')
                self.assert_route(*(['3.8'] * len(outcomes)))

    def test_run_86_outage_recovers_on_fallback(self):
        status, log = self.run_weekly([503, 503, guide_response()])
        self.assertEqual(status, "previewed")
        self.assert_route('3.8', '3.8', '3.6')
        for version in ('3.8', '3.6'):
            self.assertIn(f'"model": "gemini-{version}-flash"', log)
        for request in self.requests:
            body = json.loads(request.content)
            self.assertIn('Week: 4. Domain: Transport', body['contents'][0]['parts'][0]['text'])
            self.assertIn('responseJsonSchema', body['generationConfig'])

    def test_timeout_then_omitted_module_needs_no_fallback_or_extra_request(self):
        data = fixture()
        source = ("import unittest\nclass TestSample(unittest.TestCase):\n"
                  "    def test_valid(self):\n        self.assertEqual(2 + 2, 4)\n")
        data['files'].append({'path': 'test_app.py', 'content': source})
        data['testing_steps'][1] = 'Run `python -m unittest TestSample.test_valid`.'
        data['readme'] += '\npython -m unittest -v TestSample.test_valid\n'
        response = {'candidates': [{'content': {'parts': [{'text': json.dumps(data)}]}}]}
        brief, _ = self.generate_guide([504, response])
        self.assert_route('3.8', '3.8')
        self.assertIn('test_app.TestSample.test_valid', brief['testing_steps'][1])
        self.assertIn('-v test_app.TestSample.test_valid', brief['readme'])
        self.assertEqual(data['files'], brief['files'])

    def test_transport_timeout_classified_without_payload(self):
        status, log = self.run_weekly([httpx.ReadTimeout('private-provider-payload'),
                                       httpx.ReadTimeout('private-provider-payload'), guide_response()])
        self.assertEqual(status, 'previewed')
        self.assertIn('"outcome": "timeout"', log)
        self.assert_route('3.8', '3.8', '3.6')

    def test_both_models_overloaded_stop_at_four(self):
        self.assertEqual(self.run_weekly([503] * 4)[0], 'failed')
        self.assert_route('3.8', '3.8', '3.6', '3.6')

    def test_model_missing_switches_immediately(self):
        self.assertEqual(self.run_weekly([404, guide_response()])[0], 'previewed')
        self.assert_route('3.8', '3.6')

    def test_validation_feedback_reaches_fallback_and_bad_guide_still_fails(self):
        bad = guide_response("try: work()\nexcept Exception: pass")
        self.assertEqual(self.run_weekly([bad, bad])[0], 'failed')
        self.assert_route('3.8', '3.6')
        self.assertIn(b'swallowed an exception', self.requests[-1].content)

    def test_fallback_correction_counts_toward_limit(self):
        status, _ = self.run_weekly([503, 503, guide_response('return 1'), guide_response()])
        self.assertEqual(status, 'previewed')
        self.assert_route('3.8', '3.8', '3.6', '3.6')

    def test_rejected_or_blocked_requests_do_not_switch(self):
        for outcome in (400, 401, 403, {"promptFeedback": {"blockReason": "SAFETY"}}):
            with self.subTest(outcome=outcome):
                self.requests.clear()
                self.assertEqual(self.run_weekly([outcome])[0], 'failed')
                self.assert_route('3.8')

    def test_success_needs_one_request_and_closes_client(self):
        self.assertEqual(self.generate([SUCCESS]), "Example brief")
        self.assertEqual(len(self.requests), 1)
        self.sleep.assert_not_called()
        self.close_calls[0].assert_called_once()
        self.assertEqual(self.requests[0].extensions["timeout"]["read"], 90.0)
        config = json.loads(self.requests[0].content)["generationConfig"]
        self.assertEqual(config["responseMimeType"], "application/json")
        self.assertIn("files", config["responseJsonSchema"]["required"])
        self.assertEqual(config["responseJsonSchema"]["properties"]["dataset_url"]["description"],
                         project.DATASET_URL_DESCRIPTION)
        for field, guidance in (
            ('dataset_instructions', project.DATASET_HANDLING_DESCRIPTION),
            ('testing_steps', project.PROJECT_TESTING_DESCRIPTION),
        ):
            self.assertEqual(config['responseJsonSchema']['properties'][field]['description'], guidance)

    def test_timeout_and_per_attempt_diagnostics_are_private_and_real_sdk_driven(self):
        self.outcomes = [504, SUCCESS]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(project.call_gemini('private-prompt'), 'Example brief')
        lines = output.getvalue().splitlines()
        data = json.loads(next(line.split(': ', 1)[1] for line in lines if line.startswith('Project request diagnostics: ')))
        self.assertEqual(data['timeout_ms'], 90000)
        self.assertEqual([a['status'] for a in data['attempts']], [504, 200])
        self.assertEqual(len(self.requests), 2)
        for request in self.requests:
            self.assertEqual(request.headers['x-server-timeout'], '90')
            self.assertEqual(request.extensions['timeout']['read'], 90.0)
        self.assertTrue(all(a['elapsed_seconds'] >= 0 for a in data['attempts']))
        for private in ('private-prompt', 'private-provider-payload', 'fictitious-test-key', 'Example brief'):
            self.assertNotIn(private, output.getvalue())

    def test_each_transient_status_recovers(self):
        for code in project.GEMINI_RETRYABLE_STATUS_CODES:
            with self.subTest(code=code):
                before = len(self.requests)
                self.assertEqual(self.generate([code, SUCCESS]), "Example brief")
                self.assertEqual(len(self.requests) - before, 2)

    def test_beginner_request_restricts_dependency_names_before_generation(self):
        self.assertEqual(self.generate([SUCCESS], difficulty='Beginner'), 'Example brief')
        schema = json.loads(self.requests[-1].content)['generationConfig']['responseJsonSchema']
        requirements = schema['properties']['requirements']
        self.assertEqual(requirements['items']['enum'],
                         ['matplotlib', 'numpy', 'pandas', 'scikit-learn'])
        self.assertEqual(requirements.get('minItems', 0), 0)
        self.assertIn('standard-library', requirements['description'])
        self.assertEqual(schema['properties']['dataset_url']['description'],
                         project.DATASET_URL_DESCRIPTION)

    def test_beginner_schema_does_not_restrict_later_requests(self):
        self.generate([SUCCESS], difficulty='Beginner')
        for difficulty in ('Intermediate', 'Advanced', 'Expert', None):
            with self.subTest(difficulty=difficulty):
                self.generate([SUCCESS], difficulty=difficulty)
                schema = json.loads(self.requests[-1].content)['generationConfig']['responseJsonSchema']
                self.assertNotIn('enum', schema['properties']['requirements']['items'])

    def test_starter_filename_choices_and_source_guidance_reach_the_sdk(self):
        for difficulty in ('Beginner', 'Expert'):
            with self.subTest(difficulty=difficulty):
                self.generate([SUCCESS], difficulty=difficulty)
                files = json.loads(self.requests[-1].content)['generationConfig']['responseJsonSchema']['properties']['files']
                self.assertEqual((files['minItems'], files['maxItems']), (1, 6))
                self.assertEqual(files['items']['properties']['path']['enum'],
                                 ['app.py', 'main.py', 'data.py', 'model.py', 'train.py',
                                  'predict.py', 'evaluate.py', 'utils.py', 'config.py', 'test_app.py'])
                self.assertIn('Python 3.10', files['items']['properties']['content']['description'])
                self.assertEqual(set(files['items']['required']), {'path', 'content'})
                self.assertFalse(files['items']['additionalProperties'])

    def test_persistent_503_stops_after_two_requests(self):
        with self.assertRaisesRegex(RuntimeError, "temporarily unavailable.*503.*2 attempts") as failure:
            self.generate([503, 503])
        self.assertEqual(len(self.requests), 2)
        delays = [call.args[0] for call in self.sleep.call_args_list]
        self.assertEqual(len(delays), 1)
        self.assertTrue(5.0 <= delays[0] <= 6.0)
        self.close_calls[0].assert_called_once()
        self.assertNotIn("private-provider-payload", str(failure.exception))

    def test_permanent_http_errors_fail_without_waiting(self):
        for code in (400, 401, 403, 404, 422, 501):
            with self.subTest(code=code):
                before = len(self.requests)
                with self.assertRaisesRegex(RuntimeError, f"HTTP {code}") as failure:
                    self.generate([code])
                self.assertEqual(len(self.requests) - before, 1)
                self.assertNotIn("private-provider-payload", str(failure.exception))
        self.sleep.assert_not_called()

    def test_transient_then_permanent_error_stops_at_second_request(self):
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            self.generate([503, 403])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.sleep.call_count, 1)

    def test_sdk_retries_connection_errors_and_timeouts(self):
        for error_type in (httpx.ConnectError, httpx.ReadTimeout):
            with self.subTest(error=error_type):
                before = len(self.requests)
                self.assertEqual(self.generate([error_type("offline fixture"), SUCCESS]), "Example brief")
                self.assertEqual(len(self.requests) - before, 2)

    def test_persistent_transport_error_is_bounded(self):
        with self.assertRaises(httpx.ReadTimeout):
            self.generate([httpx.ReadTimeout("offline fixture") for _ in range(2)])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.sleep.call_count, 1)
        self.close_calls[0].assert_called_once()

    def test_empty_blocked_and_whitespace_responses_fail_without_retry(self):
        responses = [
            {},
            {"promptFeedback": {"blockReason": "SAFETY"}},
            {"candidates": [{"content": {"parts": [{"text": " \n "}]}}]},
        ]
        for response in responses:
            with self.subTest(response=response):
                before = len(self.requests)
                with self.assertRaisesRegex(RuntimeError, "no usable project text"):
                    self.generate([response])
                self.assertEqual(len(self.requests) - before, 1)
        self.sleep.assert_not_called()

    def test_one_attempt_override_does_not_retry(self):
        with self.assertRaisesRegex(RuntimeError, "after 1 attempt\\."):
            self.generate([503], max_attempts=1)
        self.assertEqual(len(self.requests), 1)
        self.sleep.assert_not_called()

    def test_invalid_attempt_limits_do_not_create_client(self):
        for invalid in (0, -1, 3, 4, None, True, 2.5, "3"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.generate([], max_attempts=invalid)
        self.client_factory.assert_not_called()

    def test_missing_key_does_not_create_client(self):
        with patch.object(project, "GEMINI_API_KEY", ""), self.assertRaisesRegex(RuntimeError, "not set"):
            self.generate([])
        self.client_factory.assert_not_called()

    def test_unexpected_programming_error_is_not_retried(self):
        with self.assertRaisesRegex(ValueError, "offline fixture"):
            self.generate([ValueError("offline fixture")])
        self.assertEqual(len(self.requests), 1)
        self.sleep.assert_not_called()

    def generate_guide(self, outcomes):
        self.outcomes = list(outcomes)
        with patch.object(project, 'load_history', return_value=[{}, {}]), \
             patch.object(project, 'save_history') as save, \
             patch.object(project, 'record_success') as record, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.addCleanup(save.assert_not_called)
            self.addCleanup(record.assert_not_called)
            self.guide_log = output
            return project.generate_project_guide()

    def test_valid_source_needs_no_correction_and_is_never_executed(self):
        brief, entry = self.generate_guide([guide_response()])
        self.assertEqual((entry['week'], entry['domain']), (3, 'Finance'))
        self.assertIn('AssertionError', brief['files'][0]['content'])
        self.assertEqual(len(self.requests), 1)

    def test_syntax_failure_gets_one_fully_validated_correction(self):
        brief, entry = self.generate_guide([
            guide_response('def private_generated(:\n'), guide_response(),
        ])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(entry['week'], 3)
        self.assertIn('AssertionError', brief['files'][0]['content'])
        prompt = json.loads(self.requests[1].content)['contents'][0]['parts'][0]['text']
        self.assertIn('complete replacement JSON', prompt)
        self.assertIn('untrusted guide data', prompt)
        self.assertIn('private_generated', prompt)  # response reused only for correction
        self.assertIn('"category": "SyntaxError"', prompt)
        self.assertIn('"line": 1', prompt)
        log = self.guide_log.getvalue()
        self.assertIn('Project correction passed static checks', log)
        for private in ('private_generated', 'fictitious-test-key', 'raise AssertionError'):
            self.assertNotIn(private, log)
        self.assertTrue(all(close.call_count == 1 for close in self.close_calls))

    def test_no_correction_when_http_retry_used_second_request(self):
        with self.assertRaises(StarterSourceError):
            self.generate_guide([503, guide_response('return 1\n')])
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.sleep.call_count, 1)
        self.assertIn('budget exhausted', self.guide_log.getvalue())

    def test_a_second_syntax_failure_is_not_corrected_again(self):
        with self.assertRaises(StarterSourceError):
            self.generate_guide([guide_response('return 1\n'), guide_response('break\n')])
        self.assertEqual(len(self.requests), 2)
        self.sleep.assert_not_called()

    def test_correction_http_failure_is_not_retried(self):
        with self.assertRaisesRegex(RuntimeError, 'after 1 attempt'):
            self.generate_guide([guide_response('return 1\n'), 503])
        self.assertEqual(len(self.requests), 2)
        self.sleep.assert_not_called()

    def test_corrected_guide_must_pass_all_non_syntax_checks(self):
        with self.assertRaisesRegex(ProjectValidationError, 'absent from its requirements'):
            self.generate_guide([
                guide_response('return 1\n'), guide_response('import pandas\n'),
            ])
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn('correction passed', self.guide_log.getvalue())

    def test_run_87_fourth_file_repaired_on_primary(self):
        broken = fixture()
        broken['files'].extend({'path': name, 'content': 'pass'} for name in ('data.py', 'model.py'))
        broken['files'].append({'path': 'train.py', 'content': 'import os\nimport sklearn'})
        def response(packages):
            return {'candidates': [{'content': {'parts': [
                {'text': json.dumps(dict(broken, requirements=packages))}]}}]}
        status, log = self.run_weekly([response([]), response(['scikit-learn'])])
        self.assertEqual(status, 'previewed')
        self.assert_route('3.8', '3.8')
        self.assertIn('"file": 4', log)
        self.assertIn('"line": 2', log)
        self.assertIn('"distribution": "scikit-learn"', log)
        self.assertIn(b'Dependency validation failed', self.requests[1].content)
        self.assertNotIn('import sklearn', log)

    def test_unknown_import_is_private_and_fallback_gets_only_guidance(self):
        bad = guide_response('import private_untrusted_name')
        status, log = self.run_weekly([bad, bad, guide_response()])
        self.assertEqual(status, 'previewed')
        self.assert_route('3.8', '3.8', '3.6')
        self.assertNotIn('private_untrusted_name', log)
        self.assertNotIn(b'private_untrusted_name', self.requests[2].content)
        self.assertIn(b'Reconcile every third-party import', self.requests[2].content)

    def test_undeclared_import_after_transient_error_respects_budget(self):
        bad = guide_response('import pandas')
        status, _ = self.run_weekly([503, bad, bad, bad])
        self.assertEqual(status, 'failed')
        self.assert_route('3.8', '3.8', '3.6', '3.6')

    def test_quality_repair_stays_on_primary_and_rechecks_output(self):
        bad = guide_response('def live_predict(): return predict(clouds_all=50, temp=weather())')
        status, log = self.run_weekly([bad, guide_response()])
        self.assertEqual(status, 'previewed')
        self.assert_route('3.8', '3.8')
        self.assertIn('live_constant', log)
        self.assertNotIn('clouds_all=50', log)
        self.assertIn(b'Remove invented live weather inputs', self.requests[-1].content)

    def test_quality_retry_respects_budget_and_never_forwards_raw_guide_to_fallback(self):
        bad = guide_response('def live_predict(): return predict(temp=99, rain=private_weather())')
        status, log = self.run_weekly([504, bad, bad, bad])
        self.assertEqual(status, 'failed')
        self.assert_route('3.8', '3.8', '3.6', '3.6')
        self.assertIn(b'Remove invented live weather inputs', self.requests[2].content)
        self.assertNotIn(b'private_weather', self.requests[2].content)
        self.assertNotIn('private_weather', log)
        self.assertIn('budget exhausted', log)

    def test_unrelated_validation_failure_does_not_trigger_local_repair(self):
        with self.assertRaisesRegex(ProjectValidationError, 'relative|root-level'):
            self.generate_guide([guide_response('from . import helper')])
        self.assertEqual(len(self.requests), 1)

    def test_empty_correction_stops_without_retry(self):
        with self.assertRaisesRegex(RuntimeError, 'no usable project text'):
            self.generate_guide([guide_response('return 1\n'), {}])
        self.assertEqual(len(self.requests), 2)

    def test_test_command_retry_guidance_does_not_echo_the_invalid_target(self):
        project.set_retry_feedback(project.ProjectValidationError(
            "invalid unittest command [project_test_command] private-target"))
        try:
            retry = project.build_prompt(4, "Transport", "Intermediate")
        finally:
            project.clear_retry_feedback()
        self.assertIn("previous unittest command", retry)
        self.assertNotIn("private-target", retry)
        self.assertNotIn("previous unittest command",
                         project.build_prompt(4, "Transport", "Intermediate"))

    def test_validation_retry_prompt_uses_allowlisted_guidance_only(self):
        project.set_retry_feedback(project.ProjectValidationError(
            "Project guide validation failed: dataset URL rejected "
            "[dataset_url_host; source=unknown]; private-model-payload"
        ))
        try:
            prompt = project.build_prompt(1, "Sports", "Beginner")
        finally:
            project.clear_retry_feedback()

        self.assertIn("single bounded retry", prompt)
        self.assertIn("specific HTTPS URL", prompt)
        self.assertNotIn("Project guide validation failed:", prompt)
        self.assertNotIn("private-model-payload", prompt)


if __name__ == "__main__":
    unittest.main()
