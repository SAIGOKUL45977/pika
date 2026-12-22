"""Exercise real Groq SDK serialization and source parsing with no live services."""

import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from groq import Groq

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
import internship_relevance as relevance
import scraper

JOB = {"title": "Machine Learning Intern", "company": "Example Company",
       "stipend": "Not listed", "location": "Not listed", "description": "Role evidence."}


def payload(content, finish="stop"):
    return {"id": "offline-test", "object": "chat.completion", "created": 0,
            "model": "openai/gpt-oss-20b", "choices": [{"index": 0,
            "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 70, "total_tokens": 120}}


def card(index=1, title="Machine Learning Intern", link=None):
    link = link if link is not None else f"/internship/detail/example-{index}"
    return (f'<div class="individual_internship"><h3>{title}</h3>'
            '<p class="company-name">Example Company</p>'
            f'<a href="{link}">View</a></div>')


class RelevanceTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.status = 200
        self.body = payload(json.dumps({"decision": "relevant", "reason": "Role evidence."}))
        self.error = None
        for fixture in (
            patch.dict(os.environ, {}, clear=True),
            patch.object(socket.socket, "connect", side_effect=AssertionError("No network")),
            patch.object(socket.socket, "connect_ex", side_effect=AssertionError("No network")),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)
        http = httpx.Client(transport=httpx.MockTransport(self.respond))
        self.addCleanup(http.close)
        self.client = Groq(api_key="fictitious-key", http_client=http, max_retries=0)
        self.addCleanup(self.client.close)

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        if self.error:
            raise self.error
        return httpx.Response(self.status, json=self.body)

    def assess(self, job=None):
        with contextlib.redirect_stdout(io.StringIO()):
            return relevance.assess_internship(JOB if job is None else job, client=self.client, model="openai/gpt-oss-20b")

    def test_completed_decisions_are_validated_and_request_uses_schema(self):
        for decision in relevance.DECISIONS:
            with self.subTest(decision=decision):
                self.body = payload(json.dumps({"decision": decision, "reason": "Role evidence."}))
                result = self.assess()
                self.assertEqual(result.decision, decision)
                self.assertEqual(result.outcome, "valid")
                self.assertEqual(result.completion_tokens, 70)
        sent = self.requests[0]
        self.assertEqual(sent["max_completion_tokens"], 1024)
        self.assertNotIn("max_tokens", sent)
        self.assertEqual(sent["reasoning_effort"], "low")
        self.assertTrue(sent["response_format"]["json_schema"]["strict"])
        expected = {key: value for key, value in JOB.items() if key != 'description'}
        expected['role_evidence'] = JOB['description']
        self.assertEqual(json.loads(sent["messages"][1]["content"]), expected)
        self.assertEqual(sent["messages"][0]["role"], "system")

    def test_truncated_rejection_is_reviewed_even_when_json_is_parseable(self):
        self.body = payload(json.dumps({"decision": "not_relevant", "reason": "Sales role."}), "length")
        result = self.assess()
        self.assertEqual((result.decision, result.outcome), ("needs_review", "incomplete"))
        self.assertEqual(result.finish_reason, "length")

    def test_nonstop_completions_remain_reviewable(self):
        for finish in (None, "tool_calls", "content_filter"):
            self.body = payload('{}', finish)
            self.assertEqual(self.assess().outcome, "incomplete")

    def test_empty_content_remains_reviewable(self):
        for content in (None, "", "   "):
            self.body = payload(content)
            self.assertEqual(self.assess().outcome, "empty")

    def test_malformed_or_unexpected_json_never_becomes_a_rejection(self):
        invalid = ["NO - sales", "YES - ML", "{", "[]", "null", "true",
                   '{"decision":"NO","reason":"Sales"}',
                   '{"decision":"not_relevant","reason":""}',
                   '{"decision":"not_relevant","reason":42}',
                   '{"decision":"not_relevant","reason":null}',
                   '{"decision":"not_relevant","reason":"Sales","extra":1}',
                   '{"decision":"not_relevant"}']
        for content in invalid:
            with self.subTest(content=content):
                self.body = payload(content)
                result = self.assess()
                self.assertEqual((result.decision, result.outcome), ("needs_review", "invalid_response"))

    def test_long_explanations_do_not_invalidate_completed_decisions(self):
        for decision in relevance.DECISIONS:
            for length in (240, 241, 1200):
                with self.subTest(decision=decision, length=length):
                    reason = 'x' * length
                    self.body = payload(json.dumps({'decision': decision, 'reason': reason}))
                    result = self.assess({**JOB, 'description': reason})
                    self.assertEqual((result.decision, result.outcome), (decision, 'valid'))
                    self.assertLessEqual(len(result.reason), relevance.MAX_REASON_CHARS)
                    self.assertEqual(result.reason_truncated, length > relevance.MAX_REASON_CHARS)
                    self.assertEqual(result.validation_issue, '')
                    if result.reason_truncated:
                        self.assertTrue(result.reason.endswith('…'))
                    else:
                        self.assertEqual(result.reason, reason)

    def test_reason_whitespace_is_normalized_before_applying_display_limit(self):
        self.body = payload(json.dumps({'decision': 'relevant', 'reason':
                                       '  Explicit\nPython\tdevelopment.  '}))
        result = self.assess({**JOB, 'description': 'Explicit Python development.'})
        self.assertEqual(result.reason, 'Explicit Python development.')
        self.assertFalse(result.reason_truncated)

    def test_long_reason_is_shortened_at_a_word_boundary(self):
        reason = 'Builds Python APIs and tests software. ' * 20
        self.body = payload(json.dumps({'decision': 'relevant', 'reason': reason}))
        result = self.assess({**JOB, 'description': reason})
        self.assertEqual(result.outcome, 'valid')
        self.assertTrue(result.reason_truncated)
        self.assertTrue(reason.startswith(result.reason[:-1]))
        self.assertEqual(reason[len(result.reason[:-1])], ' ')

    def test_invalid_responses_have_fixed_diagnostic_codes(self):
        cases = [
            ('{private-provider-payload', 'invalid_json'),
            ('[]', 'not_object'),
            ('{"decision":"relevant"}', 'fields'),
            ('{"decision":"NO","reason":"Sales."}', 'decision'),
            ('{"decision":[],"reason":"Sales."}', 'decision'),
            ('{"decision":"relevant","reason":{"private":"payload"}}', 'reason_type'),
            ('{"decision":"relevant","reason":"  "}', 'empty_reason'),
            ('{"decision":"relevant","reason":"Python.","reason":"Sales."}', 'duplicate_fields'),
            ('{"decision":"relevant","decision":"not_relevant","reason":"Ambiguous."}', 'duplicate_fields'),
        ]
        for content, issue in cases:
            with self.subTest(issue=issue, content=content):
                self.body = payload(content)
                result = self.assess()
                self.assertEqual((result.decision, result.outcome), ('needs_review', 'invalid_response'))
                self.assertEqual(result.validation_issue, issue)
                self.assertFalse(result.reason_truncated)
                self.assertNotIn('private', repr(result))

    def test_long_incomplete_rejection_still_requires_review(self):
        self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': 'Sales. ' * 100}), 'length')
        result = self.assess()
        self.assertEqual((result.decision, result.outcome), ('needs_review', 'incomplete'))

    def test_real_sdk_long_response_survives_collection_and_is_counted(self):
        self.body = payload(json.dumps({'decision': 'relevant', 'reason': 'Builds Python applications. ' * 30}))
        with patch.object(scraper, 'fetch_with_retry', return_value=SimpleNamespace(text=card())), \
             patch.object(scraper, 'fetch_details', return_value={'details_checked': True, 'description': 'Builds Python applications. ' * 30}), \
             patch.object(relevance, 'get_groq_client', return_value=self.client), \
             contextlib.redirect_stdout(io.StringIO()):
            result = scraper.search_internshala()
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(result.jobs[0]['relevance'], 'relevant')
        self.assertLessEqual(len(result.jobs[0]['relevance_reason']), relevance.MAX_REASON_CHARS)
        self.assertEqual(result.diagnostics['ai_outcomes'], {'valid': 1})
        self.assertEqual(result.diagnostics['reasons_truncated'], 1)
        self.assertEqual(result.diagnostics['validation_issues'], {})
        sent_input = json.loads(self.requests[0]['messages'][1]['content'])
        self.assertEqual(result.assessments[0]['input'], sent_input)
        self.assertEqual(result.assessments[0]['evidence_source'], 'description')

    def test_failed_grounding_trace_does_not_store_raw_model_output(self):
        self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': 'private-generated-payload'}))
        output = io.StringIO()
        with patch.object(scraper, 'fetch_with_retry', return_value=SimpleNamespace(text=card())), \
             patch.object(scraper, 'fetch_details', return_value={'details_checked': True, 'description': 'Build Python applications.'}), \
             patch.object(relevance, 'get_groq_client', return_value=self.client), \
             contextlib.redirect_stdout(output):
            result = scraper.search_internshala()
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(result.assessments[0]['decision'], 'needs_review')
        self.assertEqual(result.assessments[0]['validation_issue'], 'reason_not_in_source')
        self.assertNotIn('private-generated-payload', json.dumps(result.assessments))
        self.assertNotIn('private-generated-payload', output.getvalue())
        self.assertNotIn('fictitious-key', output.getvalue())

    def test_unsupported_paraphrase_is_retained_for_review(self):
        self.body = payload(json.dumps({'decision': 'relevant', 'reason': 'Integrates advanced AI APIs.'}))
        result = self.assess({**JOB, 'description': 'Clean data and test basic ML models.'})
        self.assertEqual((result.decision, result.outcome), ('needs_review', 'invalid_response'))
        self.assertEqual(result.validation_issue, 'reason_not_in_source')
        self.assertNotIn('advanced AI APIs', result.reason)

    def test_invented_reason_cannot_exclude_an_opportunity(self):
        self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': 'Only sales duties.'}))
        result = self.assess({**JOB, 'description': 'Build Python services and test APIs.'})
        self.assertEqual(result.decision, 'needs_review')
        self.assertEqual(result.validation_issue, 'reason_not_in_source')

    def test_missing_responsibilities_skips_model_and_remains_reviewable(self):
        for description in ('', None, '   '):
            with self.subTest(description=description):
                result = self.assess({**JOB, 'description': description})
                self.assertEqual((result.decision, result.outcome), ('needs_review', 'insufficient_evidence'))
        self.assertEqual(self.requests, [])

    def test_observed_learning_role_exclusion_is_retained_with_quoted_evidence(self):
        source = (
            "Selected intern's day-to-day responsibilities include: "
            "1. Explore the fundamentals of artificial intelligence and machine learning through AI-guided learning resources. "
            "2. Learn about real-world applications of AI and machine learning across different industries. "
            "3. Complete simple AI-based learning activities, assignments, and mini projects. "
            "4. Document key learnings and submit assigned tasks within the given timeline. "
            "5. Attend team meetings whenever required and actively participate in discussions and group activities. "
            "6. Respond promptly to official communications and maintain regular engagement throughout the internship. "
            "AI & machine learning focuses more on understanding how AI systems learn from data, "
            "exploring ML concepts and applying AI tools and models to solve practical problems."
        )
        excerpt = 'Complete simple AI-based learning activities, assignments, and mini projects'
        self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': excerpt}))
        result = self.assess({**JOB, 'company': 'InAmigos Foundation', 'description': source})
        self.assertEqual((result.decision, result.outcome), ('needs_review', 'exclusion_needs_review'))
        self.assertEqual(result.validation_issue, 'learning_evidence_not_exclusion')
        self.assertEqual(result.reason, excerpt)
        self.assertEqual(result.evidence_source, 'description')
        self.assertEqual((result.finish_reason, result.completion_tokens), ('stop', 70))
        self.assertEqual(len(self.requests), 1)

    def test_learning_exclusions_are_reviewed_without_matching_an_employer_or_title(self):
        for excerpt in (
            'Study Python using guided tutorials.',
            'Complete mini-projects using APIs.',
            'Document key learnings and submit assignments.',
        ):
            with self.subTest(excerpt=excerpt):
                self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': excerpt}))
                result = self.assess({'title': 'Intern', 'company': 'Another employer',
                                      'description': 'Explore software development. ' + excerpt})
                self.assertEqual(result.decision, 'needs_review')
                self.assertEqual(result.outcome, 'exclusion_needs_review')

    def test_learning_safeguard_does_not_promote_or_reject_other_completed_decisions(self):
        cases = [
            ('relevant', 'Learn Python and build tested APIs.'),
            ('needs_review', 'Complete AI learning assignments.'),
            ('not_relevant', 'Make cold calls to sell AI courses.'),
            ('not_relevant', 'Study customer needs and sell products.'),
            ('not_relevant', 'Sell machine learning courses.'),
            ('not_relevant', 'Market deep-learning courses.'),
            ('not_relevant', 'Sell Python model training services.'),
        ]
        for decision, excerpt in cases:
            with self.subTest(decision=decision, excerpt=excerpt):
                self.body = payload(json.dumps({'decision': decision, 'reason': excerpt}))
                result = self.assess({**JOB, 'description': excerpt})
                self.assertEqual((result.decision, result.outcome), (decision, 'valid'))

    def test_quoted_hands_on_duties_are_retained_when_the_model_excludes_them(self):
        for excerpt in (
            'Assist in collecting, cleaning, and preparing data for analytics and AI/ML projects',
            'Develop, test and evaluate models for classification, prediction, customer segmentation and propensity analysis',
            'Build ETL pipelines for weekly imports',
        ):
            with self.subTest(excerpt=excerpt):
                self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': excerpt}))
                result = self.assess({**JOB, 'description': excerpt})
                self.assertEqual(result.decision, 'needs_review')
                self.assertEqual(result.validation_issue, 'technical_duty_not_exclusion')
                self.assertEqual(result.reason, excerpt)

    def test_interview_assessment_exclusion_survives_technical_keywords(self):
        excerpt = 'Assist in conducting technical and behavioral interviews for candidates'
        self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': excerpt}))
        result = self.assess({**JOB, 'description': excerpt + ". Evaluate candidates' coding skills."})
        self.assertEqual((result.decision, result.outcome), ('not_relevant', 'valid'))

    def test_learning_exclusion_guard_runs_after_source_validation(self):
        self.body = payload(json.dumps({'decision': 'not_relevant',
                                       'reason': 'Complete AI learning assignments.'}))
        result = self.assess({**JOB, 'description': 'Build Python applications.'})
        self.assertEqual((result.decision, result.outcome), ('needs_review', 'invalid_response'))
        self.assertEqual(result.validation_issue, 'reason_not_in_source')

    def test_learning_exclusion_survives_collection_report_and_review_trace(self):
        excerpt = 'Complete simple AI-based learning activities, assignments, and mini projects'
        self.body = payload(json.dumps({'decision': 'not_relevant', 'reason': excerpt}))
        output = io.StringIO()
        with patch.object(scraper, 'fetch_with_retry', return_value=SimpleNamespace(text=card())), \
             patch.object(scraper, 'fetch_details', return_value={'details_checked': True, 'description': excerpt}), \
             patch.object(relevance, 'get_groq_client', return_value=self.client), \
             contextlib.redirect_stdout(output):
            result = scraper.search_internshala()
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(result.jobs[0]['relevance'], 'needs_review')
        self.assertEqual(result.diagnostics['not_relevant'], 0)
        self.assertEqual(result.diagnostics['needs_review'], 1)
        self.assertEqual(result.diagnostics['ai_outcomes'], {'exclusion_needs_review': 1})
        self.assertEqual(result.diagnostics['validation_issues'], {'learning_evidence_not_exclusion': 1})
        self.assertEqual(result.assessments[0]['outcome'], 'exclusion_needs_review')
        self.assertEqual(result.assessments[0]['reason'], excerpt)
        self.assertIn('learning_evidence_not_exclusion', output.getvalue())
        self.assertIn('Needs review — listing excerpt: ' + excerpt,
                      scraper.format_internship_message(result.jobs))

    def test_verified_excerpt_is_explicitly_labelled_in_report(self):
        source = 'Collect datasets. Build and test basic machine learning models. Evaluate their performance.'
        excerpt = 'Build and test basic machine learning models.'
        self.body = payload(json.dumps({'decision': 'relevant', 'reason': excerpt}))
        result = self.assess({**JOB, 'description': source})
        self.assertEqual(result.evidence_source, 'description')
        job = {**JOB, 'relevance': result.decision, 'relevance_reason': result.reason,
               'relevance_evidence_source': result.evidence_source, 'link': 'https://example.com/job'}
        message = scraper.format_internship_message([job])
        self.assertIn('Role relevant — listing excerpt: ' + excerpt, message)

    def test_missing_choices_remain_reviewable(self):
        self.body = payload("{}")
        self.body["choices"] = []
        self.assertEqual(self.assess().outcome, "invalid_response")
        self.assertEqual(self.assess().validation_issue, "response_shape")

    def test_http_failures_are_retained_without_retry_or_payload_logging(self):
        for status in (400, 401, 429, 503):
            with self.subTest(status=status):
                self.requests.clear()
                self.status = status
                self.body = {"error": {"message": "private-provider-payload", "type": "example"}}
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    result = relevance.assess_internship(JOB, client=self.client)
                expected = "rate_limited" if status == 429 else "provider_error"
                self.assertEqual((result.decision, result.outcome), ("needs_review", expected))
                self.assertEqual(len(self.requests), 1)
                self.assertNotIn("private-provider-payload", output.getvalue())
                self.assertNotIn("fictitious-key", output.getvalue())

    def test_network_timeout_is_reviewable(self):
        self.error = httpx.ReadTimeout("private-provider-payload")
        self.assertEqual(self.assess().outcome, "provider_error")
        self.assertEqual(len(self.requests), 1)

    def test_missing_key_does_not_call_provider(self):
        with patch.object(relevance, "get_groq_client", return_value=None):
            self.assertEqual(relevance.assess_internship(JOB).outcome, "missing_key")
        self.assertEqual(self.requests, [])


class CollectionTests(unittest.TestCase):
    def collect(self, html, decisions=None):
        decisions = decisions or [relevance.RelevanceDecision("relevant", "Explicit ML role.")] * 5
        with patch.object(scraper, "fetch_with_retry", return_value=SimpleNamespace(text=html)), \
             patch.object(scraper, "assess_internship", side_effect=decisions), \
             contextlib.redirect_stdout(io.StringIO()):
            return scraper.search_internshala()

    def test_five_valid_rejections_are_not_reported_as_collection_failure(self):
        result = self.collect("".join(card(i) for i in range(5)),
                              [relevance.RelevanceDecision("not_relevant", "Sales role.")] * 5)
        self.assertTrue(result.source_ok)
        self.assertEqual(result.jobs, [])
        self.assertEqual(result.diagnostics["parsed"], 5)
        self.assertEqual(result.diagnostics["not_relevant"], 5)
        message = scraper.format_internship_message([], scraper.format_search_summary(result))
        self.assertIn("5 excluded", message)
        self.assertNotIn("blocked", message)
        self.assertNotIn("returned 0", message)

    def test_incomplete_ai_results_preserve_all_candidates_and_diagnostics(self):
        result = self.collect("".join(card(i) for i in range(5)),
                              [relevance.RelevanceDecision("needs_review", "Incomplete response.",
                                                           "incomplete", "length", 30)] * 5)
        self.assertEqual(len(result.jobs), 5)
        self.assertEqual(result.diagnostics["needs_review"], 5)
        self.assertEqual(result.diagnostics["ai_outcomes"], {"incomplete": 5})
        self.assertEqual(result.diagnostics["finish_reasons"], {"length": 5})
        self.assertEqual(result.diagnostics["completion_tokens"], 150)
        self.assertIn("Needs review", scraper.format_internship_message(result.jobs))

    def test_validation_diagnostics_count_fixed_codes_without_response_content(self):
        decisions = [
            relevance.RelevanceDecision('relevant', 'Python work…', reason_truncated=True),
            relevance.RelevanceDecision('needs_review', 'Review the role.', 'invalid_response',
                                        validation_issue='invalid_json'),
            relevance.RelevanceDecision('needs_review', 'Review the role.', 'invalid_response',
                                        validation_issue='reason_type'),
        ]
        result = self.collect(''.join(card(i) for i in range(3)), decisions)
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(result.diagnostics['validation_issues'], {'invalid_json': 1, 'reason_type': 1})
        self.assertEqual(result.diagnostics['reasons_truncated'], 1)
        self.assertEqual(result.diagnostics['ai_outcomes'], {'valid': 1, 'invalid_response': 2})
        self.assertIn('2 AI responses failed validation', scraper.format_search_summary(result))

    def test_valid_model_uncertainty_is_separate_from_validation_failure(self):
        result = self.collect(card(), [relevance.RelevanceDecision('needs_review', 'Duties unclear.')])
        self.assertEqual(result.diagnostics['ai_outcomes'], {'valid': 1})
        self.assertEqual(result.diagnostics['validation_issues'], {})
        self.assertNotIn('Assessment warning:', scraper.format_search_summary(result))

    def test_no_cards_is_an_unverified_collection_problem(self):
        for html in ("", "<html>Please verify you are human</html>"):
            result = self.collect(html)
            self.assertFalse(result.source_ok)
            self.assertEqual(result.diagnostics["source_status"], "no_cards")
            self.assertIn("does not establish", scraper.format_search_summary(result))

    def test_fetch_failure_is_distinct_and_error_payload_is_not_logged(self):
        output = io.StringIO()
        with patch.object(scraper, "fetch_with_retry", side_effect=RuntimeError("private-payload")), \
             contextlib.redirect_stdout(output):
            result = scraper.search_internshala()
        self.assertEqual(result.diagnostics["source_status"], "fetch_failed")
        self.assertEqual(result.diagnostics["parsed"], 0)
        self.assertNotIn("private-payload", output.getvalue())

    def test_missing_titles_or_unsafe_detail_links_are_counted_as_unreadable(self):
        html = '<div class="individual_internship"><a href="/internship/detail/x">View</a></div>'
        html += card(2, link="https://example.org/internship/detail/x")
        html += card(3, link="javascript:alert(1)")
        html += card(4, link="https://internshala.com")
        result = self.collect(html)
        self.assertEqual(result.diagnostics["parse_errors"], 4)
        self.assertEqual(result.diagnostics["source_status"], "parse_failed")
        self.assertEqual(result.jobs, [])

    def test_sample_limit_and_partial_parse_counts_are_visible(self):
        html = ''.join(card(i) for i in range(6))
        html = html.replace('<h3>Machine Learning Intern</h3>', '<h3></h3>', 1)
        decisions = [relevance.RelevanceDecision("relevant", "ML role."),
                     relevance.RelevanceDecision("needs_review", "Unclear role."),
                     relevance.RelevanceDecision("not_relevant", "Sales role."),
                     relevance.RelevanceDecision("relevant", "ML role."),
                     relevance.RelevanceDecision("relevant", "ML role.")]
        result = self.collect(html, decisions)
        self.assertEqual((result.diagnostics["cards_found"], result.diagnostics["cards_sampled"]), (6, 6))
        self.assertEqual((result.diagnostics["parsed"], result.diagnostics["parse_errors"]), (5, 1))
        self.assertEqual(len(result.jobs), 4)
        self.assertIn("1 unreadable", scraper.format_search_summary(result))

    def test_unknown_location_and_pay_are_not_invented(self):
        result = self.collect(card())
        self.assertEqual(result.jobs[0]["location"], "Not listed")
        self.assertEqual(result.jobs[0]["stipend"], "Not listed")
        self.assertTrue(result.jobs[0]["link"].startswith("https://internshala.com/internship/detail/"))

    def test_absolute_detail_links_and_explicit_remote_location_work(self):
        html = card(link="https://internshala.com/internship/detail/x").replace(
            '</h3>', '</h3><a class="location_link">Work from home</a>')
        result = self.collect(html)
        self.assertEqual(result.jobs[0]["location"], "Remote")
        self.assertEqual(result.jobs[0]["link"], "https://internshala.com/internship/detail/x")


class ListingTermsTests(unittest.TestCase):
    def page(self, *, location='Work from home', duration='3 Months', stipend='₹ 11,000 - 23,000 /month',
             eligibility='Available for the work from home internship for duration of 3 months.',
             status='', information='', attendance=''):
        return (
            '<div class="detail_view"><div class="individual_internship">'
            f'<div id="location_names">{location}{attendance}</div>'
            '<div class="internship_other_details_container">'
            f'<div class="other_detail_item"><div class="item_heading">Duration</div><div class="item_body">{duration}</div></div>'
            f'<div class="other_detail_item stipend_container"><span class="stipend">{stipend}</span></div></div>'
            f'<div class="status">{status}</div></div>'
            '<div class="internship_details"><div class="text-container">Build Python applications.</div>'
            f'<div class="who_can_apply">{eligibility}</div>'
            + ('<div class="section_heading">Additional information</div><div>' + information + '</div>' if information else '')
            + '</div></div>'
        )

    def detail(self, html, **job):
        job = {'title': 'Python Intern', 'company': 'Example Company', 'stipend': 'Not listed',
               'location': 'Not listed', 'link': 'https://internshala.com/internship/detail/example', **job}
        with patch.object(scraper, 'fetch_with_retry', return_value=SimpleNamespace(text=html)):
            detail = scraper.fetch_details(job)
        return {**job, **detail}

    def test_pay_components_are_separate_and_not_a_fixed_total(self):
        html = self.page(information='<b>Stipend Structure:</b><div><span>Fixed pay: </span>₹ 7,000 - 15,000 /month</div>'
                         '<div><span>Incentive pay: </span>₹ 4,000 - 8,000 /month</div>'
                         '<div><b>Job offer:</b> ₹ 360000/year on conversion</div>')
        job = self.detail(html)
        self.assertEqual(job['pay_headline'], '₹ 11,000 - 23,000 /month')
        self.assertEqual(job['pay_fixed'], '₹ 7,000 - 15,000 /month')
        self.assertEqual(job['pay_incentive'], '₹ 4,000 - 8,000 /month')
        message = scraper.format_internship_message([job])
        self.assertIn('Fixed pay: ₹ 7,000 - 15,000 /month', message)
        self.assertIn('Incentive/variable pay: ₹ 4,000 - 8,000 /month', message)
        self.assertIn('not a fixed-pay guarantee', message)
        self.assertNotIn('360000', message)

    def test_missing_components_do_not_turn_headline_pay_into_fixed_pay(self):
        job = self.detail(self.page())
        self.assertEqual(job['pay_fixed'], '')
        self.assertEqual(job['pay_incentive'], '')
        message = scraper.format_internship_message([job])
        self.assertIn('Pay listed: ₹ 11,000 - 23,000 /month', message)
        self.assertNotIn('Fixed pay:', message)

    def test_variable_only_does_not_invent_fixed_pay(self):
        job = self.detail(self.page(information='Variable pay: ₹ 4,000 /month'))
        self.assertEqual(job['pay_fixed'], '')
        self.assertEqual(job['pay_incentive'], '₹ 4,000 /month')
        self.assertIn('Fixed pay: Not stated', scraper.format_internship_message([job]))

    def test_hybrid_and_office_eligibility_are_both_visible(self):
        job = self.detail(self.page(location='Bangalore (Hybrid)', duration='6 Months',
                          eligibility='Available for full time (in-office) internship for duration of 6 months.',
                          attendance='<i class="office_days_popover" data-popover_content="3 day(s) in-office in a week"></i>'))
        self.assertEqual(job['work_mode'], 'Hybrid')
        self.assertEqual(job['eligibility_work_mode'], 'In-office')
        self.assertEqual(job['commitment'], 'Full-time')
        self.assertEqual(job['duration'], '6 Months')
        self.assertIn('Confirm required attendance', job['work_mode_note'])
        job['fit_notes'] = scraper.fit_notes(job)
        message = scraper.format_internship_message([job])
        self.assertIn('Hybrid (header/location); In-office (eligibility)', message)
        self.assertIn('3 day(s) in-office in a week', message)
        self.assertIn('Work-mode wording differs', message)
        self.assertNotIn('not eligible', message.lower())

    def test_remote_part_time_is_not_assumed_full_time(self):
        job = self.detail(self.page(stipend='Unpaid', status='Part time'))
        self.assertEqual(job['work_mode'], 'Remote')
        self.assertEqual(job['commitment'], 'Part-time')
        self.assertEqual(job['work_mode_note'], '')
        self.assertTrue(any('Unpaid' in note for note in scraper.fit_notes(job)))

    def test_remote_header_and_office_eligibility_get_a_confirmation_note(self):
        job = self.detail(self.page(eligibility='Available full-time in office.'))
        self.assertEqual(job['work_mode'], 'Remote')
        self.assertEqual(job['eligibility_work_mode'], 'In-office')
        self.assertIn('wording differs', job['work_mode_note'])

    def test_differing_time_commitments_are_not_silently_resolved(self):
        job = self.detail(self.page(status='Part time', eligibility='Available for full-time work.'))
        self.assertEqual(job['commitment'], 'Part-time (header); Full-time (eligibility) — confirm')

    def test_negated_remote_and_full_time_are_not_positive_claims(self):
        job = self.detail(self.page(location='Office location', eligibility='In office, not remote; part time, not full time.'))
        self.assertEqual(job['eligibility_work_mode'], 'In-office')
        self.assertEqual(job['commitment'], 'Part-time')

    def test_explicit_mode_alternatives_remain_visible(self):
        job = self.detail(self.page(location='Remote or in-office', eligibility='Remote or in-office.'))
        self.assertEqual(job['work_mode'], 'Remote / In-office')
        self.assertEqual(job['work_mode_note'], '')

    def test_related_jobs_cannot_supply_primary_terms(self):
        html = self.page(location='Unknown', duration='', stipend='', eligibility='Current students.')
        html += ('<div class="individual_internship"><div id="location_names">Remote</div>'
                 '<span class="stipend">₹ 99999/month</span><div class="status">Full time</div>'
                 '<div class="other_detail_item"><div class="item_heading">Duration</div>'
                 '<div class="item_body">12 Months</div></div></div>')
        job = self.detail(html)
        self.assertEqual(job['pay_headline'], '')
        self.assertEqual(job['duration'], '')
        self.assertEqual(job['work_mode'], '')
        self.assertEqual(job['commitment'], '')
        message = scraper.format_internship_message([job])
        self.assertIn('Work mode: Not stated', message)
        self.assertIn('Duration: Not stated | Commitment: Not stated', message)
        self.assertNotIn('99999', message)

    def test_missing_header_uses_card_and_eligibility_without_reading_other_roles(self):
        html = ('<div class="internship_details"><div class="text-container">Build APIs.</div>'
                '<div class="who_can_apply">Available part time for duration of 2 months.</div></div>')
        job = self.detail(html, location='Remote', stipend='₹ 5000/month')
        self.assertEqual(job['work_mode'], 'Remote')
        self.assertEqual(job['duration'], '2 months')
        self.assertEqual(job['commitment'], 'Part-time')
        self.assertIn('Pay listed: ₹ 5000/month', scraper.format_internship_message([job]))

    def test_company_description_does_not_supply_pay_components(self):
        html = self.page()
        html = html.rsplit('</div></div>', 1)[0] + '<h3>About Company</h3><div>Fixed pay: ₹ 99999/month</div></div></div>'
        job = self.detail(html)
        self.assertEqual(job['pay_fixed'], '')

    def test_unrelated_location_tooltip_is_not_office_attendance(self):
        job = self.detail(self.page(attendance='<i data-popover_content="Office map"></i>'))
        self.assertEqual(job['office_attendance'], '')

    def test_collection_keeps_terms_without_changing_role_assessment(self):
        detail = self.detail(self.page(status='Part time'))
        with patch.object(scraper, 'fetch_with_retry', return_value=SimpleNamespace(text=card())), \
             patch.object(scraper, 'fetch_details', return_value=detail), \
             patch.object(scraper, 'assess_internship', return_value=relevance.RelevanceDecision('relevant', 'Builds Python.')) as assess, \
             contextlib.redirect_stdout(io.StringIO()):
            result = scraper.search_internshala()
        self.assertEqual(result.jobs[0]['commitment'], 'Part-time')
        self.assertEqual(result.diagnostics['relevant'], 1)
        self.assertEqual(assess.call_count, 1)


class AssessmentTraceTests(unittest.TestCase):
    def test_excluded_and_retained_candidates_are_both_traceable(self):
        decisions = [relevance.RelevanceDecision('relevant', 'Build Python APIs.', evidence_source='description'),
                     relevance.RelevanceDecision('not_relevant', 'Sell training courses.', evidence_source='description')]
        details = [{'details_checked': True, 'description': 'Build Python APIs.'},
                   {'details_checked': True, 'description': 'Sell training courses.'}]
        output = io.StringIO()
        with patch.object(scraper, 'fetch_with_retry', return_value=SimpleNamespace(text=card(1)+card(2))), \
             patch.object(scraper, 'fetch_details', side_effect=details), \
             patch.object(scraper, 'assess_internship', side_effect=decisions), \
             contextlib.redirect_stdout(output):
            result = scraper.search_internshala()
        records = [json.loads(line.split('Internship assessment review: ', 1)[1])
                   for line in output.getvalue().splitlines() if line.startswith('Internship assessment review: ')]
        self.assertEqual(records, result.assessments)
        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]['decision'], 'not_relevant')
        self.assertTrue(records[1]['listing_url'].endswith('example-2'))
        self.assertEqual(records[1]['input']['role_evidence'], 'Sell training courses.')
        self.assertEqual(records[1]['reason'], 'Sell training courses.')
        self.assertEqual(records[1]['model'], relevance.GROQ_MODEL)

    def test_trace_input_whitelist_excludes_private_profile_and_credentials(self):
        job = {**JOB, 'link': 'https://internshala.com/internship/detail/example',
               'private_profile': {'name': 'private-person'}, 'GROQ_API_KEY': 'private-key',
               'raw_model_response': 'private-raw-response'}
        with patch.dict(os.environ, {'PIKA_PROFILE_NAME': 'private-person', 'GROQ_API_KEY': 'private-key'}):
            record = scraper._assessment_record(job, relevance.RelevanceDecision('needs_review', 'Review the listing.'))
        serialized = json.dumps(record)
        for value in ('private-person', 'private-key', 'private-raw-response', 'private_profile'):
            self.assertNotIn(value, serialized)
        self.assertEqual(record['input'], relevance.assessment_input(job))


if __name__ == "__main__":
    unittest.main()
