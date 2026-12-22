"""Offline examples for scholarship preview 102 and hackathon discovery."""
from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from test_run_status import pika  # noqa: F401 - initialize runner imports before loading finders
import scholarship_finder as scholarships
import hackathon_finder as events


class DiscoveryTests(TestCase):
    def test_preview_102(self):
        live = [
            {'title': 'PM-USP – Central Sector Scheme Of Scholarship For College And University Students (CSSS) (Merit Based Scheme)', 'link': 'https://example.org/csss'},
            {'title': 'Financial Support To The Students Of NER For Higher Professional Courses(NEC Merit Scholarship) (Merit Based Scheme)', 'link': 'https://example.org/nec'},
        ]
        guides = [(name, f'https://www.buddy4study.com/page/example-{i}')
                  for i, name in enumerate([
                      'Central Sector Scheme of Scholarship for College and University Students',
                      'Nagaland State Merit Scholarship', 'NEC Merit Scholarship',
                      'Bharti Airtel Scholarship Program'])]
        with patch.object(scholarships, 'PROFILE', {'state': 'Example State'}):
            self.assertEqual(scholarships.guide_candidates(guides, live, {}, date(2026, 12, 16)), guides[-1:])
        with patch.object(scholarships, 'PROFILE', {'state': 'Nagaland'}):
            self.assertEqual(scholarships.guide_candidates(guides, live, {}, date(2026, 12, 16)), [guides[1], guides[3]])

    def test_prefer_official_but_preserve_other_cycles_and_schemes(self):
        official = {'title': 'Support for NER (NEC Merit Scholarship) 2026-27', 'source': 'NSP official scheme listing'}
        alias = {'title': 'NEC Merit Scholarship 2026–2027', 'source': 'Buddy4Study'}
        other = {'title': 'NEC Merit Scholarship 2027-28'}
        distinct = {'title': 'Central Sector Scheme for Higher Education'}
        self.assertEqual(scholarships.deduplicate([alias, official, other, distinct]), [official, other, distinct])

    def test_unstop_inline_split_and_unverified_deadlines(self):
        html = """
        <a href="/hackathons/one"><span>₹20,000</span><b>GenAI Sprint</b><i>5 days left</i></a>
        <a href="/hackathons/two"><b>LLM Challenge</b><i>12</i><i>days left</i></a>
        <a href="/hackathons/three"><b>Full-stack Sprint</b><i>2</i><i>days</i></a>
        <a href="/hackathons/four"><b>AI Build</b><i>1</i><i>day</i><i>left</i></a>
        """
        with patch.object(events, 'fetch_with_retry', return_value=SimpleNamespace(text=html)):
            rows = events.filter_ai_relevant(events.scrape_unstop())
        self.assertEqual([r['title'] for r in rows], ['GenAI Sprint', 'LLM Challenge', 'Full-stack Sprint', 'AI Build'])
        self.assertEqual(rows[0]['prize'], '₹20,000')
        self.assertEqual([events.classify_hackathon_status(r) for r in rows],
                         ['CLOSING_SOON', 'OPEN', 'DATE_UNKNOWN', 'CLOSING_SOON'])

    def test_long_shared_prefix_keeps_distinct_events(self):
        prefix = 'National Software Development Challenge for Students '
        rows = [{'title': prefix + t, 'description': ''} for t in ['West', 'East', 'EAST', 'Host your own']]
        self.assertEqual(events.filter_ai_relevant(events.deduplicate(rows)), rows[:2])

    def test_ecss_reports_keep_cycles_and_renewals(self):
        official = dict(title='HDFC Bank Parivartan ECSS Undergraduate 2026-27',
                        canonical_id='hdfc-ecss-ug')
        alias = dict(title='Parivartan ECSS for UG 2026/2027', source='Buddy4Study')
        other = dict(official, title='Parivartan ECSS UG 2027-28')
        renewal = dict(official, application_kind='Renewal only')
        self.assertEqual(scholarships.deduplicate([alias, official, other, renewal]),
                         [official, other, renewal])

    def test_guide_review_before_limit(self):
        guides = [(title, f'https://www.buddy4study.com/page/sample-{i}')
                  for i, title in enumerate(['Kotak Kanya Scholarship', 'Scholarship First Year Only',
                                             'Engineering Scholarship', 'JRF Scholarship'])]
        with patch.object(scholarships, 'PROFILE', {'year': 3, 'degree': 'B.Tech', 'gender': 'male'}):
            self.assertEqual(scholarships.guide_candidates(guides, [], {}, date(2026, 12, 16)),
                             guides[2:3])

    def test_event_deadline_and_edition(self):
        unknown = dict(title='AI Sprint – 2026', deadline='TBA')
        dated = dict(title='AI Sprint: 2026', deadline='3 days left')
        next_year = dict(title='AI Sprint 2027', deadline='TBA')
        expired = dict(unknown, deadline='01 Jan 2020')
        saved = dict(dated, provenance='saved_lead')
        for first in (unknown, expired, saved):
            self.assertEqual(events.deduplicate([first, dated, next_year]), [dated, next_year])
            self.assertEqual(events.deduplicate([dated, first]), [dated])

    def test_secondary_topics_and_non_matches(self):
        html = '<article><h3>Winter Sprint</h3><a href="/event">Details</a><span class="tag">Machine-Learning</span></article>'
        for scrape in (events.scrape_devfolio, events.scrape_hackerearth):
            with patch.object(events, "fetch_with_retry", return_value=SimpleNamespace(text=html)):
                rows = events.filter_ai_relevant(scrape())
                self.assertEqual([r["title"] for r in rows], ["Winter Sprint"])
        html = ('<a href="/hackathons/a"><b>Winter Sprint</b><i>Computer Vision</i></a>'
                '<a href="/hackathons/b">Retail Challenge</a>'
                '<a href="/hackathons/c">Host your own AI event</a>')
        with patch.object(events, "fetch_with_retry", return_value=SimpleNamespace(text=html)):
            rejected = []
            rows = events.filter_ai_relevant(events.scrape_unstop(), rejected)
            self.assertEqual([r["title"] for r in rows], ["Winter Sprint"])
            self.assertEqual([reason for _, reason in rejected], ["no topic match", "promotional text"])

    def test_preview_separates_rejected_events(self):
        rejected = [({"source": "Devfolio", "title": f"Retail {i}"}, "no topic match") for i in range(16)]
        preview = events.format_hackathon_message([], collected=16, rejected=rejected)
        self.assertIn("16 collected, 0 unique matches", preview)
        self.assertNotIn("No listings collected", preview)
        self.assertEqual(preview.count("Retail"), 2)
        self.assertNotIn("Retail", events.format_hackathon_message([], collected=16))

    def test_wrapper_does_not_mix_topics(self):
        html = '<div><h3>Retail</h3><h3>Other</h3><span class="tag">AI</span></div>'
        self.assertEqual(events._card_topics(events.BeautifulSoup(html, "html.parser").div), "")
