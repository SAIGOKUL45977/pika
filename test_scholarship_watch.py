from datetime import date
import os
import unittest
from unittest.mock import patch, MagicMock

from test_run_status import pika
from tools import scholarship_watch as watch
from tools.collection_health import CollectionItems

TODAY = date(2026, 12, 18)


class ProgrammeTests(unittest.TestCase):
    def test_official_signals_do_not_imply_open_applications(self):
        samples = [
            (watch.IET, 'IET Applications for the 2026 scholarship awards has ended.', 'closed'),
            (watch.RELIANCE, 'Reliance Foundation Currently enrolled in the 1st year (academic year 2026-27)', 'restricted'),
            (watch.JINDAL, 'Eligible Courses: Graduation, Engineering. Apply for the scholarship only once during the course.', 'verify'),
            (watch.IET, 'IET Applications open soon.', 'unknown'),
            (watch.JINDAL, '<script>Eligible Courses Engineering Apply only once per course</script>', 'unknown'),
            (watch.RELIANCE, 'Reliance Foundation Currently enrolled in the 1st year 2026-29', 'unknown')]
        for url, html, expected in samples:
            self.assertEqual(watch.classify(url, html, TODAY)[0], expected)

    def test_large_jindal_page_has_separate_bound_and_requires_visible_terms(self):
        response = MagicMock(status_code=200, headers={'Content-Type': 'text/html'})
        response.__enter__.return_value = response
        terms = b'Eligible Courses Engineering. Apply only once per course.'
        padding = [b'x' * 32768] * 65
        with patch.object(watch.requests, 'get', return_value=response):
            response.iter_content.return_value = [b'<script>', *padding, terms, b'</script>']
            self.assertEqual(watch._read_page(watch.JINDAL, TODAY)[0], 'unknown')
            response.iter_content.return_value.append(terms)
            self.assertEqual(watch._read_page(watch.JINDAL, TODAY)[0], 'verify')
            self.assertEqual(watch._read_page(watch.IET, TODAY)[0], 'unavailable')
            response.iter_content.return_value = [terms] + padding * 3
            self.assertEqual(watch._read_page(watch.JINDAL, TODAY)[0], 'unavailable')

    def test_failures_do_not_hide_other_pages(self):
        ok = MagicMock(status_code=200, headers={'Content-Type': 'text/html'})
        ok.iter_content.return_value = [b'IET Applications for the 2026 scholarship awards has ended.']
        ok.__enter__.return_value = ok
        redirect = MagicMock(status_code=302)
        redirect.__enter__.return_value = redirect
        with patch.object(watch.requests, 'get', side_effect=[watch.requests.Timeout(), ok, redirect]) as get:
            results = watch.check_programmes(TODAY)
        self.assertEqual([r[0] for r in results.values()], ['unavailable', 'closed', 'unavailable'])
        for call in get.call_args_list:
            self.assertFalse(call.kwargs['allow_redirects'])
            self.assertNotIn('data', call.kwargs)

    def test_new_checks_cannot_make_failed_listing_feeds_healthy(self):
        failed = CollectionItems([], {'NSP': 'unavailable'})
        checks = {'IET India': ('closed', '2026 applications ended.')}
        with (patch.dict(os.environ, GITHUB_ACTIONS='true', GITHUB_EVENT_NAME='workflow_dispatch'),
              patch.object(pika, '_activity', {}),
              patch.object(pika, 'IS_TESTING', True),
              patch.object(pika, 'scrape_ecss', return_value=[]),
              patch.object(pika, 'scrape_nsp', return_value=failed),
              patch.object(pika, 'scrape_buddy4study', return_value=[]),
              patch.object(watch, 'check_programmes', return_value=checks),
              patch.object(pika, 'send_alert', return_value={'overall': False, 'slack': False, 'telegram': False}) as send):
            pika.run_scholarship_finder()
            report = send.call_args.args[1]
            self.assertIn('IET India [closed]', report)
            self.assertIn('Failed — 0/1', report)
            self.assertIsNone(pika._activity['Scholarship Finder']['found'])

    def test_same_host_redirect_and_safe_diagnostics(self):
        redirect = MagicMock(status_code=302, headers={'Location': '/public/updated'})
        ok = MagicMock(status_code=200, headers={'Content-Type': 'text/html'})
        ok.iter_content.return_value = [b'IET Applications for the 2026 scholarship awards have ended.']
        for response in (redirect, ok):
            response.__enter__.return_value = response
        with patch.object(watch.requests, 'get', side_effect=[redirect, ok]) as get:
            self.assertEqual(watch._read_page(watch.IET, TODAY)[0], 'closed')
            self.assertEqual(get.call_count, 2)
        redirect.headers['Location'] = 'https://example.org/secret-link'
        with patch.object(watch.requests, 'get', return_value=redirect) as get:
            status, note = watch._read_page(watch.IET, TODAY)
            self.assertEqual(status, 'unavailable')
            self.assertNotIn('secret-link', note)
            get.assert_called_once()

    def test_http_and_timeout_are_distinct_and_sanitized(self):
        blocked = MagicMock(status_code=403)
        blocked.__enter__.return_value = blocked
        with patch.object(watch.requests, 'get', side_effect=[
                blocked, watch.requests.Timeout('private-url'), watch.requests.ConnectionError('private-url')]):
            report = watch.render(watch.check_programmes(TODAY))
        self.assertIn('HTTP 403', report)
        self.assertIn('timed out', report)
        self.assertIn('Network request failed', report)
        self.assertNotIn('private-url', report)

    def test_public_listing_state_is_scoped_and_deduplicated(self):
        import json
        import scholarship_finder as finder
        good = {'scholarshipName': 'Example Engineering Scholarship', 'scholarshipUrl': '/page/eng?private=1'}
        bad = dict(good, scholarshipUrl='https://other.example/page/eng')
        state = {'props': {'pageProps': {'scholarshipList': {'content': [good, bad, good]},
                                        'profile': [dict(good, scholarshipUrl='/page/private')]}}}
        html = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(state) + '</script>'
        rows, status = finder.parse_buddy(html, 'https://www.buddy4study.com/scholarships/engineering-scholarships')
        self.assertEqual(status, 'ok')
        self.assertEqual([row['link'] for row in rows], ['https://www.buddy4study.com/page/eng'])
        self.assertFalse(rows[0].get('criteria'))
        self.assertIsNone(rows[0]['deadline'])
