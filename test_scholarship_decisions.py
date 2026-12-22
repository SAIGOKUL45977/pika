"""Offline regression cases for evidence, privacy and application cycles."""
import os
from unittest import TestCase
from unittest.mock import patch
from test_scholarship_review import TODAY, finder
from tools.scholarship_decisions import application_key, load_applications


class ScholarshipDecisions(TestCase):
    def setUp(self):
        for guard in (patch.dict(os.environ, {'PIKA_SCHOLARSHIP_APPLICATIONS': ''}),
                      patch.object(finder, 'now_ist', return_value=TODAY),
                      patch.object(finder, 'PROFILE', {'degree': 'B.Tech', 'income': 250000})):
            guard.start()
            self.addCleanup(guard.stop)

    def programme(self, cycle='2026-27', course='BTech', limit='less than or equal to'):
        return finder.parse_ecss(f"""<section class="accordion-item">
        <h2>Undergraduate {cycle}</h2><h3>Eligibility</h3>
        <p>Courses include {course}. Annual family income must be {limit} INR 2.5 Lakh.</p>
        <h3>Deadline</h3><div>15 December 2026</div></section>""")[0]

    def test_no_padding_with_unverified_candidates(self):
        titles = ['JRF and SRF', 'Free Coaching', 'Scholarship for Students with Disabilities',
                  'Post Matric for Students with Disabilities', 'National Means Cum Merit Scholarship']
        items = [finder._item(t, 'https://example.org/', 'NSP') for t in titles]
        report = finder.format_scholarship_message(items)
        self.assertIn('review (0 shown)', report)
        self.assertIn('1 listing lacks course evidence', report)
        report = finder.format_scholarship_message(items + [self.programme()])
        self.assertIn('review (1 shown)', report)
        self.assertIn('URGENT — due tomorrow', report)
        self.assertNotIn('250000', report)

    def test_applied_cycle_only_and_no_status_leak(self):
        os.environ['PIKA_SCHOLARSHIP_APPLICATIONS'] = '{"hdfc-ecss-ug:2026-27":"submitted"}'
        for cycle in ('2026-27', '2026–2027', '2026/27'):
            report = finder.format_scholarship_message([self.programme(cycle)])
            for fragment in ('URGENT', 'submitted', '2026-27', 'hdfc-ecss-ug'):
                self.assertNotIn(fragment, report)
        self.assertIn('review (1 shown)', finder.format_scholarship_message([self.programme('2027-28')]))
        self.assertNotIn('HDFC Bank', finder.format_scholarship_message(finder.get_known_scholarships()))

    def test_tracker_cannot_hide_renewals_or_infer_unknown_cycle(self):
        os.environ['PIKA_SCHOLARSHIP_APPLICATIONS'] = '{"hdfc-ecss-ug:2026-27":"verification"}'
        item = self.programme()
        item['application_kind'] = 'Renewal only'
        self.assertIn('Existing award required'.lower(), finder.format_scholarship_message([item]).lower())
        self.assertIsNone(application_key(self.programme('')))
        self.assertIsNone(application_key(self.programme('2026-27 and 2027-28')))

    def test_malformed_tracker_does_not_leak_or_suppress(self):
        for raw in ('private-content', '[]', '{"example:2026-30":"submitted"}',
                    '{"example:2026-27":"private-content"}'):
            self.assertIsNone(load_applications(raw))
            os.environ['PIKA_SCHOLARSHIP_APPLICATIONS'] = raw
            report = finder.format_scholarship_message([self.programme()])
            self.assertIn('configuration invalid', report)
            self.assertIn('review (1 shown)', report)
            self.assertNotIn('private-content', report)

    def test_course_and_income_must_have_support(self):
        for item in (self.programme(course='BSc'), self.programme(course='except B.Tech'),
                     self.programme(limit='below'), self.programme(limit='unverified')):
            self.assertIn('review (0 shown)', finder.format_scholarship_message([item]))
