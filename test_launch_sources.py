"""Offline regressions from the two 17 December previews."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import json

from test_run_status import pika  # noqa: F401 - initialize offline runner imports
from test_project_brief import fixture, gate
from tools.project_stages import repair_spec
import hackathon_finder as events
import scholarship_finder as funding
import scraper


class SourceChecks(TestCase):
    def test_promo_and_index_do_not_count(self):
        for link in ('/challenges/hackathon/', '#top', 'https://example.org/other'):
            body = ('<article><h3>Host your own hackathon</h3><a href="/host">Go</a></article>'
                    f'<article><h3>AI Challenge</h3><a href="{link}">Go</a></article>')
            with patch.object(events, 'fetch_with_retry', return_value=SimpleNamespace(text=body)):
                rows = events.scrape_hackerearth()
            self.assertFalse(rows)
            self.assertEqual(rows.diagnostics['HackerEarth'], 'no_readable_listings')

    def test_duplicate_diagnostics_preserve_better_card(self):
        row = dict(title='Winter Sprint', description='Sprint', link='https://example.org/winter')
        accepted = dict(row, topic_text='AI')
        for rows in ([accepted, row], [row, accepted]):
            rejected = []
            self.assertEqual(events.filter_ai_relevant(rows, rejected), [accepted])
            self.assertEqual(rejected, [])

    def test_team_size_requires_evidence(self):
        self.assertEqual(events._team_size('Team size: 2 to 4 members'), '2–4')
        self.assertEqual(events._team_size('10 days left'), 'Not stated')

    def test_coverage_does_not_count_guides_as_live(self):
        statuses = {'Buddy4Study/' + key: 'app_markup_no_listings' for key in ['ews', 'engineering', 'merit']}
        statuses.update({'NSP': 'ok', 'Parivartan ECSS': 'ok'})
        msg = funding.format_scholarship_message([], statuses)
        for part in ['2/5 live', '2/3 providers', 'Search incomplete', 'General leads: 0']:
            self.assertIn(part, msg)

    def test_pay_only_breaks_ties(self):
        jobs = [dict(title='Python', stipend=s) for s in ('Unpaid','Not listed','₹ 5,000/month')]
        self.assertEqual([scraper.compensation_rank(j) for j in jobs], [0, 1, 2])
        self.assertEqual(scraper.compensation_rank(dict(jobs[-1], pay_headline='Unpaid')), 0)

    def test_missing_hours_trigger_targeted_repair(self):
        data = fixture()
        data['dataset_url'] = 'https://archive.ics.uci.edu/dataset/492/metro+interstate+traffic+volume'
        data['files'][0]['content'] += '\n\ndef feature(df):\n    return df["traffic_volume"].shift(1)\n'
        with self.assertRaisesRegex(gate.StarterFileError, 'starter_file_traffic_lag') as caught:
            gate.parse_project_brief(json.dumps(data), difficulty='Intermediate', allowed_models=())
        path, _, hint = repair_spec(caught.exception, data, 'Intermediate')
        self.assertEqual(path, data['files'][0]['path'])
        self.assertIn('exact timestamp', hint)

    def test_structured_programmes_are_unverified_and_same_host_only(self):
        url = 'https://www.buddy4study.com/scholarships/engineering-scholarships'
        rows = [{'name': 'Example Engineering Scholarship', 'url': link} for link in
                ['/page/example?x=1', '/page/example', 'https://example.org/page/private', '/article/guide']]
        markup = json.dumps({'@graph': [{'@type': 'ItemList', 'itemListElement': rows}]})
        data, status = funding.parse_buddy('<script type="application/ld+json">' + markup + '</script>', url)
        self.assertEqual(status, 'ok')
        self.assertEqual([i['link'] for i in data], ['https://www.buddy4study.com/page/example'])
        self.assertFalse(data[0].get('criteria'))

    def test_invalid_markup_does_not_claim_coverage(self):
        html = '<div id="root"></div><script type="application/ld+json">{broken</script>'
        self.assertEqual(funding.parse_buddy(html, 'https://www.buddy4study.com/'),
                         ([], 'app_markup_no_listings'))

    def test_expired_and_unknown_are_distinct(self):
        rows = [funding._item('Sample Scholarship', 'https://example.org/', 'sample', deadline='2000-01-01'),
                funding._item('Other Scholarship', 'https://example.org/other', 'sample', deadline='2099-01-01')]
        msg = funding.format_scholarship_message(rows)
        self.assertIn('Expired: 1', msg)
        self.assertIn('Missing course evidence: 1', msg)
