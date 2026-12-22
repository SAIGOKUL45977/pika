"""Offline regression checks for source failures, report selection and observed content errors."""
import base64
import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent / 'tools'))
from tools import news, github_trending as github, hackathon_finder as hack
import scraper
import internship_relevance as relevance
import project_brief as gate
from test_project_brief import fixture
from test_internship_filter import card
with patch.dict(os.environ, {'GITHUB_ACTIONS':'true', 'PIKA_PROFILE_CGPA':'8.0',
                            'PIKA_PROFILE_CATEGORY':'General', 'PIKA_PROFILE_INCOME':'500000',
                            'PIKA_PROFILE_MARKS_12TH':'90', 'PIKA_PROFILE_COLLEGE':'Example College'}, clear=True), \
        contextlib.redirect_stdout(io.StringIO()):
    from tools import scholarship_finder as scholarships

NOW = datetime(2026, 10, 26, 8, tzinfo=timezone.utc)

def rss(title='Useful AI engineering news', date='Sun, 25 Oct 2026 10:00:00 GMT', link='https://example.com/article', summary='A short publisher summary.'):
    return f'<rss><channel><item><title>{title}</title><link>{link}</link><pubDate>{date}</pubDate><description>{summary}</description></item></channel></rss>'.encode()

class Offline(unittest.TestCase):
    def setUp(self):
        for method in ('connect', 'connect_ex'):
            blocker = patch.object(socket.socket, method, side_effect=AssertionError('No network allowed'))
            blocker.start()
            self.addCleanup(blocker.stop)

class NewsTests(Offline):
    def test_stale_missing_future_and_unsafe_links_are_not_current_news(self):
        for date, link in [('Sun, 23 Aug 2026 10:00:00 GMT','https://example.com/article'),
                           ('','https://example.com/article'),
                           ('Tue, 27 Oct 2026 10:00:00 GMT','https://example.com/article'),
                           ('Sun, 25 Oct 2026 10:00:00 GMT','http://example.com/article'),
                           ('Sun, 25 Oct 2026 10:00:00 GMT','https://example.com.evil/article')]:
            with self.subTest(date=date, link=link):
                self.assertEqual(news.parse_feed(rss(date=date,link=link),'Example','example.com',now=NOW), [])

    def test_current_feed_preserves_publication_and_short_summary(self):
        item = news.parse_feed(rss(),'Example','example.com',now=NOW)[0]
        self.assertTrue(item['published_at'].startswith('2026-10-25'))
        self.assertEqual(item['summary'], 'A short publisher summary.')
        self.assertTrue(item['learning_angle'])

    def test_learning_angle_uses_words_not_substrings_in_storage_or_research(self):
        self.assertIn('engineering',news._angle('Scaling storage for AI applications'))
        self.assertNotIn('retrieval',news._angle('Developing research ideas'))

    def test_engineering_topic_preferred_within_a_source_without_sacrificing_diversity(self):
        items=[{'title':'AI and democracy discussion','source':'MIT','published_at':'2026-10-25','link':'https://example.com/a'},
               {'title':'Testing software agents and model inference','source':'MIT','published_at':'2026-10-24','link':'https://example.com/b'},
               {'title':'Other source news','source':'Other','published_at':'2026-10-25','link':'https://example.com/c'}]
        selected=news.select_news(items,limit=2)
        self.assertEqual({x['source'] for x in selected},{'MIT','Other'})
        self.assertTrue(any(x['link'].endswith('/b') for x in selected))

    def test_xml_html_and_empty_feed_are_failures(self):
        for xml in (b'<html>challenge</html>', b'<rss><channel/></rss>', b'broken xml'):
            with self.subTest(xml=xml), self.assertRaises((ValueError, news.ET.ParseError)):
                news.parse_feed(xml,'Example','example.com',now=NOW)

    def test_many_first_source_articles_do_not_crowd_out_other_sources(self):
        items = []
        for source, count in [('A',10),('B',2),('C',2),('D',2)]:
            for index in range(count):
                items.append({'title':f'{source} item {index}', 'source':source,
                              'published_at':NOW.isoformat(), 'link':f'https://example.com/{source}{index}'})
        selected = news.select_news(items)
        self.assertEqual(len(selected),5)
        self.assertEqual({i['source'] for i in selected}, {'A','B','C','D'})
        self.assertLessEqual(sum(i['source']=='A' for i in selected),2)

    def test_title_or_url_duplicate_is_removed_across_sources(self):
        item = {'title':'Same title','source':'A','published_at':NOW.isoformat(),'link':'https://example.com/a'}
        self.assertEqual(len(news.select_news([item,{**item,'source':'B'}, {**item,'title':'Another title'}])),1)

    def test_partial_source_failure_is_visible_but_other_news_survives(self):
        def fetch(session,url,**kwargs):
            if 'bad' in url: raise requests.HTTPError('private failure payload')
            return SimpleNamespace(content=rss())
        with patch.object(news,'FEEDS',(('Good','https://example.com/rss','example.com'),('Bad','https://bad.example/rss','bad.example'))), \
             patch.object(news,'fetch_with_retry',side_effect=fetch), patch.object(news,'now_ist',return_value=NOW), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            items = news.fetch_ai_news()
        self.assertEqual(len(items),1)
        self.assertIn('Bad: unavailable',news.format_news_message(items))
        self.assertNotIn('private failure payload',output.getvalue())

    def test_total_feed_failure_is_not_successful_zero_results(self):
        with patch.object(news,'fetch_with_retry',side_effect=requests.Timeout('payload')), \
             contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError,'All AI-news'):
            news.fetch_ai_news()

    def test_venturebeat_is_not_requested_and_remaining_feeds_still_produce_news(self):
        requested = []
        def fetch(session, url, **kwargs):
            requested.append(url)
            host = news.urlsplit(url).netloc
            return SimpleNamespace(content=rss(title='Useful AI update from ' + host,
                                              link='https://' + host + '/article'))
        with patch.object(news, 'fetch_with_retry', side_effect=fetch), \
             patch.object(news, 'now_ist', return_value=NOW), \
             contextlib.redirect_stdout(io.StringIO()):
            items = news.fetch_ai_news()
        self.assertEqual(len(requested), 3)
        self.assertTrue(all('venturebeat.com' not in url for url in requested))
        self.assertEqual({item['source'] for item in items}, {'Hugging Face', 'MIT News', 'OpenAI News'})
        self.assertTrue(all(state['status'] == 'ok' for state in items.diagnostics['sources'].values()))

class InternshipTests(Offline):
    def test_internshala_apply_by_dates_are_parsed_without_guessing_missing_year(self):
        self.assertEqual(scraper.parse_deadline("APPLY BY 18 Nov' 26"),'2026-11-18')
        self.assertIsNone(scraper.parse_deadline('18 Nov'))

    def test_explicitly_closed_listing_is_not_sent_to_role_assessment(self):
        with patch.object(scraper,'fetch_with_retry',return_value=SimpleNamespace(text=card())), \
             patch.object(scraper,'fetch_details',return_value={'details_checked':True,'deadline_date':'2026-10-20'}), \
             patch.object(scraper,'now_ist',return_value=NOW), patch.object(scraper,'assess_internship') as assess, \
             contextlib.redirect_stdout(io.StringIO()):
            result = scraper.search_internshala()
        self.assertEqual(result.jobs,[])
        self.assertEqual(result.diagnostics['expired'],1)
        assess.assert_not_called()

    def test_all_fifty_cards_are_parsed_before_ten_assessments(self):
        html = ''.join(card(i, title='Sales Intern') for i in range(45))
        html += ''.join(card(i+45, title='Software Engineering Intern') for i in range(5))
        with patch.object(scraper,'fetch_with_retry',return_value=SimpleNamespace(text=html)), \
             patch.object(scraper,'fetch_details',return_value={'details_checked':False}), \
             patch.object(scraper,'assess_internship',return_value=relevance.RelevanceDecision('needs_review','Review role.')) as assess, \
             contextlib.redirect_stdout(io.StringIO()):
            result = scraper.search_internshala()
        self.assertEqual(result.diagnostics['parsed'],50)
        self.assertEqual(result.diagnostics['assessed'],10)
        self.assertEqual(assess.call_count,10)
        self.assertEqual(assess.call_args_list[0].args[0]['title'],'Software Engineering Intern')
        self.assertIn('up to 10',scraper.format_search_summary(result))

    def test_detail_failure_retains_candidate_and_explains_uncertainty(self):
        with patch.object(scraper,'fetch_with_retry',side_effect=requests.Timeout()):
            details = scraper.fetch_details({'link':'https://internshala.com/internship/detail/example'})
        notes = scraper.fit_notes({'title':'Business Analytics','stipend':'Unpaid',**details})
        self.assertTrue(any('unavailable' in n for n in notes))
        self.assertTrue(any('Adjacent' in n for n in notes))
        self.assertTrue(any('Unpaid' in n for n in notes))
        self.assertTrue(any('not established' in n for n in notes))

    def test_delivered_links_do_not_consume_the_front_of_the_assessment_budget(self):
        html = ''.join(card(i) for i in range(12))
        seen = [f'https://internshala.com/internship/detail/example-{i}' for i in range(10)]
        with patch.object(scraper,'fetch_with_retry',return_value=SimpleNamespace(text=html)), \
             patch.object(scraper,'fetch_details',return_value={'details_checked':False}), \
             patch.object(scraper,'assess_internship',return_value=relevance.RelevanceDecision('needs_review','Review.')), \
             contextlib.redirect_stdout(io.StringIO()):
            result = scraper.search_internshala(seen_links=seen)
        self.assertTrue(result.jobs[0]['link'].endswith('example-10'))
        self.assertTrue(result.jobs[1]['link'].endswith('example-11'))

    def test_detail_fields_are_grounded_in_page(self):
        html = '<div class="apply_by">Apply by 30 Oct 2026</div><div class="internship_details"><div class="text-container">Build Python APIs.</div><h3 class="skills_heading">Skill(s) required</h3><div><span class="round_tabs">Python</span></div><h3>Perks</h3><div><span class="round_tabs">Certificate</span></div><div class="who_can_apply">Current students; full time.</div></div>'
        with patch.object(scraper,'fetch_with_retry',return_value=SimpleNamespace(text=html)):
            detail = scraper.fetch_details({'link':'https://internshala.com/internship/detail/example'})
        self.assertEqual(detail['description'],'Build Python APIs.')
        self.assertEqual(detail['skills'],'Python')
        self.assertIn('Current students',detail['eligibility_text'])
        self.assertIn('30 Oct',detail['deadline'])

class GithubTests(Offline):
    def test_readme_evidence_supplies_prerequisites_not_a_verified_endorsement(self):
        project = {'link':'https://github.com/example/repo','description':'A retrieval app'}
        payload = {'encoding':'base64','content':base64.b64encode(b'# Example\nRequires Python and Docker. Set OPENAI_API_KEY.').decode()}
        responses = [SimpleNamespace(json=lambda:{'license':{'spdx_id':'MIT'},'pushed_at':'2026-10-24T00:00:00Z'}),
                     SimpleNamespace(json=lambda:payload)]
        with patch.object(github,'fetch_with_retry',side_effect=responses):
            result = github.enrich_repository(project)
        self.assertEqual(result['readme_status'],'read')
        self.assertIn('Docker',result['prerequisites'])
        self.assertIn('charges may apply',result['cost_note'])
        self.assertEqual(result['updated'],'2026-10-24')

    def test_metadata_failure_does_not_invent_license_or_cost(self):
        with patch.object(github,'fetch_with_retry',side_effect=requests.HTTPError()):
            result = github.enrich_repository({'link':'https://github.com/example/repo','description':'An example'})
        self.assertEqual(result['license'],'Not verified')
        self.assertEqual(result['readme_status'],'unavailable')
        self.assertIn('not verified',result['cost_note'])

class HackathonTests(Offline):
    def test_saved_leads_are_not_counted_as_live_open_events(self):
        saved = hack.get_known_hackathons()
        text = hack.format_hackathon_message(saved)
        self.assertIn('0 source listings',text)
        self.assertIn('Saved discovery leads',text)
        self.assertNotIn('found for you',text)
        self.assertNotIn('Expected Jan',text)

    def test_near_deadline_prioritized_even_when_urgent_flag_is_false(self):
        def item(title,deadline):
            return {'title':title,'description':'AI','deadline':deadline,'link':'https://example.com/x','prize':'','source':'Example'}
        text = hack.format_hackathon_message([item('Unknown',''),item('Soon','2 days left')])
        self.assertLess(text.index('*Soon*'),text.index('*Unknown*'))
        self.assertIn('inferred from source',text)

class ScholarshipTests(Offline):
    def test_income_or_merit_words_never_prove_eligibility(self):
        for text in ('EWS scholarship','merit income engineering','Girls only','Disability scholarship'):
            note = scholarships.check_eligibility(text,profile={})
            self.assertIn('Needs verification',note)
            self.assertNotIn('qualif',note)

    def test_first_year_conflict_and_missing_year_are_distinct(self):
        rule = 'First-year undergraduate students'
        self.assertIn('Not applicable',scholarships.check_eligibility(rule,profile={'year':3}))
        self.assertIn('Needs verification',scholarships.check_eligibility(rule,profile={}))

    def test_gender_is_not_assumed_from_missing_profile_field(self):
        self.assertIn('Not applicable',scholarships.check_eligibility('Girls only',profile={'gender':'male'}))
        self.assertIn('Needs verification',scholarships.check_eligibility('Girls only',profile={}))

    def test_nsp_uses_student_deadline_and_keeps_renewal_distinct(self):
        html = '<div><h6>Example technical scholarship</h6><span>Student Application Open till (for Renewal): 31-10-2026</span><span>Institute Verification Open till:15-11-2026</span><a href="/scheme.pdf">Specifications</a></div>'
        items = scholarships.parse_nsp(html)
        self.assertEqual(items[0]['deadline'],'2026-10-31')
        self.assertEqual(items[0]['application_kind'],'Renewal only')
        self.assertIn('not a fresh application',items[0]['eligibility'])
        self.assertEqual(items[0]['link'],'https://scholarships.gov.in/scheme.pdf')

    def test_ecss_extracts_ug_section_not_other_award_amount(self):
        html = '<div class="accordion-item"><h2>Postgraduate 2026-27</h2><h3>Benefits</h3><ul><li>INR 75,000</li></ul></div><div class="accordion-item"><h2>Undergraduate 2026-27</h2><h3>Eligibility</h3><ul><li>Income less than INR 2.5 Lakh</li></ul><h3>Benefits</h3><ul><li>Professional INR 50,000</li></ul><h3>Deadline</h3><b>31st October 2026</b></div>'
        with patch.object(scholarships,'PROFILE',{'income':500000}):
            items = scholarships.parse_ecss(html)
        self.assertEqual(len(items),1)
        self.assertIn('50,000',items[0]['amount'])
        self.assertNotIn('75,000',items[0]['amount'])
        self.assertEqual(items[0]['deadline'],'2026-10-31')
        self.assertIn('Not applicable',items[0]['eligibility'])

    def test_saved_leads_have_no_fabricated_check_time_or_match_claim(self):
        leads = scholarships.get_known_scholarships()
        self.assertTrue(all(s['checked_at'] is None for s in leads))
        with patch.object(scholarships,'PROFILE',{'cgpa':8,'income':100000,'category':'General','marks_12th':90}):
            text = scholarships.format_scholarship_message(leads,{'NSP':'unavailable'})
        self.assertIn('0 source listings',text)
        self.assertIn('current status unverified',text)
        self.assertIn('NSP: unavailable',text)
        self.assertNotIn('APPLY THESE FIRST',text)
        self.assertNotIn('EWS Certificate 2025',text)

    def test_current_programme_replaces_same_saved_lead(self):
        saved = {'canonical_id':'same','title':'Old title','provenance':'saved_lead'}
        live = {'canonical_id':'same','title':'New title','provenance':'source_listing'}
        self.assertEqual(scholarships.deduplicate([saved,live]),[live])

class ProjectRegressionTests(Offline):
    def check_bad(self, data, message):
        with self.assertRaisesRegex(gate.ProjectValidationError,message):
            gate.parse_project_brief(json.dumps(data),difficulty='Beginner',allowed_models=())

    def test_function_name_mismatch_from_delivered_guide_is_rejected(self):
        data = fixture(); data['files'][0]['content']='def load_and_preprocess():\n    return 1\n'
        data['code_explanation']='load_and_preprocess_data reads the file.'
        self.check_bad(data,'function absent')

    def test_labelencoder_for_beginner_inputs_is_rejected(self):
        data=fixture();data['requirements']=['scikit-learn'];data['files'][0]['content']='from sklearn.preprocessing import LabelEncoder\n'
        self.check_bad(data,'categorical inputs')

    def test_wrong_default_multiclass_answer_is_rejected(self):
        data=fixture();data['requirements']=['scikit-learn'];data['files'][0]['content']='from sklearn.linear_model import LogisticRegression\n'
        data['interview_qa'][0]='LogisticRegression automatically applies one-vs-rest (OvR).'
        self.check_bad(data,'multiclass explanation')

    def test_dropna_does_not_fix_unknown_categories(self):
        data=fixture();data['common_errors'][0]='y contains new labels: fix using dropna.'
        self.check_bad(data,'unseen categories')

    def test_nonportable_echo_command_is_rejected(self):
        data=fixture();data['git_commands']='echo "data.csv\\n*.png" > .gitignore'
        self.check_bad(data,'backslash-n')

    def test_broad_error_print_without_failure_status_is_rejected(self):
        data=fixture();data['files'][0]['content']='try:\n    raise ValueError()\nexcept Exception as error:\n    print(error)\n'
        self.check_bad(data,'propagate failure')

    def test_failure_propagation_is_allowed(self):
        data=fixture();data['files'][0]['content']='try:\n    raise ValueError()\nexcept Exception:\n    raise\n'
        gate.parse_project_brief(json.dumps(data),difficulty='Beginner',allowed_models=())

    def test_correct_multinomial_explanation_can_explicitly_reject_ovr(self):
        data=fixture();data['requirements']=['scikit-learn'];data['files'][0]['content']='from sklearn.linear_model import LogisticRegression\n'
        data['interview_qa'][0]='Default lbfgs uses multinomial behavior, not automatic OvR.'
        gate.parse_project_brief(json.dumps(data),difficulty='Beginner',allowed_models=())

if __name__=='__main__':
    unittest.main()
