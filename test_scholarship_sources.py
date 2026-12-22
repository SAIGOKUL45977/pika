"""No network, personal data or delivery required."""
import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, call

import requests
from test_run_status import pika  # noqa: F401 - initialize runner imports before loading finders
import scholarship_finder as finder
from tools import scholarship_sources as sources


def response(url, html, status=200):
    return SimpleNamespace(url=url, content=html.encode(), text=html, status_code=status, headers={})


class SourceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = io.StringIO()
        stack.enter_context(redirect_stdout(self.output))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        self.sleep = stack.enter_context(patch.object(sources.time, 'sleep'))
        self.get = stack.enter_context(patch.object(finder.SESSION, 'get'))
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / 'snapshot.json'
        self.today = sources.now_ist().date()

    def test_retry_and_alternate_deadline(self):
        html = '<div><h6>University award</h6>Student Application Open till: 31-12-2099</div>'
        self.get.side_effect = [requests.Timeout('private'), response(finder.NSP_URL, '', 503),
                                requests.ConnectionError('private'),
                                response('https://scholarships.gov.in/alternate', html)]
        batch = finder.scrape_nsp()
        self.assertEqual(batch.diagnostics, {'NSP': 'ok'})
        self.assertIn('fresh1819', batch[0]['link'])
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
        self.assertNotIn('private', self.output.getvalue())
        self.assertIn('"alternate": true', self.output.getvalue())

    def test_outdated_alternate(self):
        html = '<div><h6>University award</h6>Student Application Open till: 31-12-2000</div>'
        self.get.side_effect = lambda url, **kw: response(url, html if 'fresh1819' in url else 'empty')
        batch = finder.scrape_nsp()
        self.assertFalse(batch)
        self.assertEqual(batch.diagnostics['NSP'], 'no_student_dates')

    def test_permanent_errors_stop(self):
        for code in (403, 429):
            self.get.return_value = response(finder.NSP_URL, 'private', code)
            self.assertEqual(finder.scrape_nsp().diagnostics['NSP'], f'http_{code}')
        self.get.side_effect = requests.exceptions.SSLError('private')
        self.assertEqual(finder.scrape_nsp().diagnostics['NSP'], 'tls')
        self.assertEqual(self.get.call_count, 3)
        self.sleep.assert_not_called()
        self.assertNotIn('private', self.output.getvalue())

    def test_dns(self):
        error = requests.ConnectionError()
        error.__cause__ = socket.gaierror()
        self.assertEqual(sources.failure_kind(error), 'dns')

    def test_guides_cannot_rescue_live_health(self):
        def get(url, **kw):
            if '/article/' in url:
                topic = next(k for k, v in sources.GUIDES.items() if v in url)
                return response(url, f'<h1>Scholarships for {topic}</h1>' + 'Details ' * 45)
            return response(url, '<main>Loading</main>')
        self.get.side_effect = get
        batch = finder.scrape_buddy4study()
        self.assertEqual(len(batch.discovery), 3)
        self.assertFalse(batch)
        msg = finder.format_scholarship_message(batch, batch.diagnostics, discovery=batch.discovery)
        self.assertIn('Failed — 0/3', msg)
        self.assertIn('discovery only', msg)
        self.assertEqual(msg.count('/article/'), 3)

    def test_programme_detail_cards_and_guide_tables_are_distinct(self):
        base = 'https://www.buddy4study.com/scholarships/engineering-scholarships'
        html = '''<article><h3>Engineering Scholarship</h3>
        <a href="/page/example?tracking=private">View</a></article>
        <aside><a href="/page/sidebar">Sidebar Scholarship</a></aside>
        <a href="/page/footer">General scholarship</a>'''
        rows, status = finder.parse_buddy(html, base)
        self.assertEqual(status, 'ok')
        self.assertEqual([r['link'] for r in rows], ['https://www.buddy4study.com/page/example'])
        self.assertEqual(finder.parse_buddy('<div id="root"></div>', base)[1], 'app_markup_no_listings')

    def test_guide_links_never_create_eligible_matches_or_hide_failures(self):
        def get(url, **kw):
            if '/article/' not in url:
                return response(url, '<div id="__next"></div>')
            topic = next(k for k, v in sources.GUIDES.items() if v in url)
            return response(url, f'<h1>Scholarships for {topic}</h1>' + 'Details ' * 45 + '''
                <table><tr><td><a href="/page/example?tracking=private">Example Engineering Scholarship</a>
                <a href="/scholarship/other">Other Scholarship</a>
                <a href="/page/fake">Girls only scholarship</a>
                <a href="//other.invalid/page/fund">Foreign Scholarship</a></td></tr></table>''')
        self.get.side_effect = get
        batch = finder.scrape_buddy4study()
        with patch.object(finder, 'PROFILE', {'gender':'male', 'degree':'B.Tech'}):
            msg = finder.format_scholarship_message(batch, batch.diagnostics, discovery=batch.discovery)
        self.assertFalse(batch)
        self.assertIn('Failed — 0/3', msg)
        self.assertIn('review (0 shown)', msg)
        self.assertEqual(msg.count('/page/example'), 1)
        self.assertEqual(msg.count('/scholarship/other'), 1)
        for value in ('private', 'other.invalid', '/page/fake'):
            self.assertNotIn(value, msg.replace('private verification',''))
        self.assertEqual(self.get.call_count, 6)

    def test_detail_anchors(self):
        html = """<a href="/scholarship/award?private">Science scholarship</a>
        <a href="//other.invalid/scholarship/test">External scholarship</a>
        <article><h3>Engineering fellowship</h3><a href="/scholarship/fund">View</a></article>"""
        rows, status = finder.parse_buddy(html, 'https://www.buddy4study.com/list')
        self.assertEqual(status, 'ok')
        self.assertEqual(len(rows), 2)
        self.assertNotIn('private', rows[0]['link'])

    def test_snapshot_is_public_and_preview_read_only(self):
        os.environ.update(PIKA_SCHOLARSHIP_CACHE=str(self.path), GITHUB_EVENT_NAME='schedule')
        row = dict(title='Public scholarship', deadline=self.today.isoformat(),
                   origin='NSP', description='private', link='private')
        good = finder.Scholarships([row], {'NSP': 'ok'})
        failed = finder.Scholarships([], {'NSP': 'timeout'})
        sources.snapshot([good], scheduled=True)
        original = self.path.read_text()
        self.assertNotIn('private', original)
        os.environ['GITHUB_EVENT_NAME'] = 'workflow_dispatch'
        stale = sources.snapshot([failed], scheduled=False)
        self.assertEqual(len(stale), 1)
        msg = finder.format_scholarship_message([], failed.diagnostics, stale=stale)
        self.assertIn('Stale references', msg)
        self.assertIn('0 source listings', msg)
        self.assertNotIn('Due today', msg)
        sources.snapshot([finder.Scholarships([], {'NSP': 'ok'})], scheduled=True)
        self.assertEqual(self.path.read_text(), original)
        data = json.loads(original)
        data['NSP']['day'] = (self.today - timedelta(days=15)).isoformat()
        self.path.write_text(json.dumps(data))
        self.assertFalse(sources.snapshot([failed], scheduled=False))
        self.path.write_text('invalid')
        self.assertFalse(sources.snapshot([failed], scheduled=False))

    def test_step_summary(self):
        os.environ.update(GITHUB_STEP_SUMMARY=str(self.path), GITHUB_EVENT_NAME='workflow_dispatch')
        sources.write_summary({'NSP': 'timeout', 'Parivartan ECSS': 'ok'})
        self.assertIn('Degraded — 1/2', self.path.read_text())
        self.assertIn('::warning::', self.output.getvalue())
        self.assertIn('Healthy', sources.coverage({'NSP': 'ok'}))
