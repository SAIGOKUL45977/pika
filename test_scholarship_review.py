"""Regression cases from the first scholarship-only preview, with synthetic profile data."""
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

from test_run_status import pika
import scholarship_finder as finder

TODAY = datetime(2026, 12, 14, 0, 16)


class ReviewTests(TestCase):
    def setUp(self):
        for attr, value in [('PROFILE', {'degree': 'B.Tech', 'state': 'Example State', 'year': 3, 'income': 100000}),
                            ('now_ist', lambda: TODAY)]:
            mock = patch.object(finder, attr, value)
            mock.start()
            self.addCleanup(mock.stop)

    def item(self, title, deadline='2026-12-31', **extra):
        extra.setdefault('criteria', {'degrees': ('btech',), 'income_ceiling': 250000})
        return finder._item(title, 'https://example.org/', 'sample', deadline=deadline, **extra)

    def test_first_six_run_90_titles(self):
        items = [self.item(title) for title in (
            'PM-USP – Central Sector Scheme Of Scholarship For College And University Students (CSSS)',
            "Prime Minister'S Scholarship Scheme For Central Armed Police Forces And Assam Rifles",
            'PM USP Special Scholarship Scheme For Jammu Kashmir And Ladakh',
            'Ishan Uday Special Scholarship Scheme For NER',
            'PM YASASVI Central Sector Scheme Of Top Class Education In Schools For OBC, EBC And DNT Students')]
        items.append(self.item('Parivartan ECSS Programme for Undergraduate Courses', '2026-12-15'))
        report = finder.format_scholarship_message(items)
        general, rest = report.split('*Specific conditions')
        restricted, closed = rest.split('*Closed /')
        self.assertIn('review (1 shown)', general)
        self.assertIn('URGENT — due tomorrow', general)
        self.assertIn('PM-USP', restricted)
        self.assertIn('beyond first year', restricted)
        self.assertNotIn('Assam Rifles', general)
        self.assertEqual(restricted.count('regional domicile'), 2)
        self.assertIn('family or service', restricted)
        self.assertIn('school education', closed)
        self.assertNotIn('Example State', report)

    def test_geography_cannot_prove_or_disprove_eligibility(self):
        for name, state in [('NER scholarship', 'Assam'), ('Jammu & Kashmir scholarship', 'Ladakh')]:
            self.assertIn('domicile', finder.separate_review_reason(name, {}))
            self.assertIsNone(finder.separate_review_reason(name, {'state': state}))
            self.assertIn('Needs verification', finder.check_eligibility(name, {'state': state}))
        self.assertIsNone(finder.separate_review_reason('Engineering scholarship', {}))

    def test_first_year_with_other_years_is_not_an_automatic_exclusion(self):
        self.assertIn('Needs verification', finder.check_eligibility('First-year students and third-year students'))
        self.assertIn('Not applicable', finder.check_eligibility('First-year students only'))

    def test_mixed_school_and_ug_and_missing_degree(self):
        self.assertIn('Needs verification', finder.check_eligibility('For school students and undergraduates'))
        self.assertIn('Needs verification', finder.check_eligibility('For school students', {}))

    def test_urgency_before_cap_and_closed_suppression(self):
        items = [self.item('Unknown date', None)] + [self.item(f'Later {i}') for i in range(7)]
        items += [self.item('Closed', '2026-12-13'), self.item('Soon', '2026-12-21'),
                  self.item('Final day', '2026-12-14')]
        report = finder.format_scholarship_message(items)
        self.assertIn('URGENT — due today', report)
        self.assertIn('Due in 7 days', report)
        self.assertNotIn('Unknown date', report.split('*Specific conditions')[0])
        self.assertIn('Deadline unknown — Unknown date', report)
        self.assertIn('review (6 shown)', report)
        self.assertIn('Closed — Listed deadline passed', report)
        self.assertEqual(report.count('URGENT'), 1)

    def test_renewals_and_unknown_dates(self):
        report = finder.format_scholarship_message([
            self.item('Existing', '2026-12-15', application_kind='Renewal only'),
            self.item('Other', None)])
        self.assertIn('Deadline unknown — Other', report)
        self.assertLess(report.index('Renewal only'), report.index('URGENT'))

    def test_ecss_preserves_income_requirement_and_encodes_nsp_spaces(self):
        html = ('<div class="accordion-item"><h2>Undergraduate</h2><h3>Eligibility</h3><p>'
                + 'Conditions. ' * 34 + 'B.Tech. Annual family income must be below INR 2.5 Lakh.</p>'
                + '<h3>Deadline</h3><b>31 December 2026</b></div>')
        self.assertIn('below INR 2.5 Lakh.', finder.format_scholarship_message(finder.parse_ecss(html)))
        nsp = '<div><h6>Test</h6>Student Application Open till: 31-12-2026<a href="/two words.pdf">Specifications</a></div>'
        self.assertIn('two%20words.pdf', finder.parse_nsp(nsp)[0]['link'])

    def test_coverage_appears_once_in_runner(self):
        batch = finder.Scholarships([self.item('Example')], {'NSP':'ok', 'Buddy4Study/ews':'no_readable_listings'})
        with patch.object(pika, 'scrape_buddy4study', return_value=batch), \
                patch.object(pika, 'scrape_nsp', return_value=[]), patch.object(pika, 'scrape_ecss', return_value=[]), \
                patch.object(pika, 'send_alert', return_value={'overall':False, 'slack':False, 'telegram':False}) as send, \
                patch.object(pika, 'record_activity'):
            pika.run_scholarship_finder()
        self.assertEqual(send.call_args.args[1].count('Buddy4Study/ews'), 1)

    def test_placeholder_and_unsafe_specifications_never_enter_shortlist(self):
        for href in ('', '#', 'null', '/NULL?x=1', '/%6Eull', 'undefined', 'javascript:void(0)',
                     '//example.org/test.pdf', 'http://scholarships.gov.in/test.pdf', 'https://[bad'):
            with self.subTest(href=href):
                html = ('<div><h6>Energy Fellowship</h6>Student Application Open till: 31-12-2026'
                        f'<a href="{href}">Specifications</a></div>')
                items = finder.parse_nsp(html)
                self.assertEqual(items[0]['link'], finder.NSP_URL)
                report = finder.format_scholarship_message(items)
                self.assertIn('review (0 shown)', report)
                self.assertIn('Search the NSP directory', report)

    def test_no_unverified_degree_exclusions(self):
        for title in ('ICAR National Talent Scholarship (NTS-PG)', 'Diploma only', 'PhD only'):
            self.assertIn('Not applicable', finder.check_eligibility(title))
            self.assertIn('Needs verification', finder.check_eligibility(title, {}))
        for title in ('UG/PG students', 'B.Tech or diploma only', 'U.G. and P.G. students'):
            self.assertIn('Needs verification', finder.check_eligibility(title))
            self.assertIsNone(finder.scheme_review_reason(self.item(title), finder.PROFILE))

    def test_isi_enrolment_check(self):
        item = self.item('Stipend for UG and PG Studies in Indian Statistical Institute-Kolkata')
        for college in ('', 'Example Engineering College'):
            self.assertIn('enrolment', finder.scheme_review_reason(item, {'college': college}))
        self.assertIsNone(finder.scheme_review_reason(item, {'college': 'Indian Statistical Institute, Kolkata'}))

    def test_icar_and_csss_require_targeted_checks(self):
        item = self.item('ICAR National Talent Scholarship (NTS-UG)')
        self.assertIn('eligible agricultural', finder.scheme_review_reason(item, {'branch': 'AI'}))
        self.assertIn('domicile', finder.scheme_review_reason(item, {'branch': 'Agricultural Engineering'}))
        self.assertIn('percentile', finder.scheme_review_reason(self.item('PM-USP CSSS'), {'year': 1}))

    def test_renewal_with_no_guide_stays_separate(self):
        report = finder.format_scholarship_message([self.item('Existing', application_kind='Renewal only',
                                                              missing_guide=True)])
        self.assertIn('Renewal only', report)
        self.assertIn('specification unavailable', report)
        self.assertNotIn('Specific conditions', report)
