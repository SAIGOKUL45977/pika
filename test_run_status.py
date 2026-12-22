"""Offline runner checks; sends are mocked and real file writes use temporary folders."""

import contextlib
from datetime import datetime, timezone
import importlib
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch


with patch.dict(os.environ, {
    "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch",
    "PIKA_PROFILE_CGPA": "8.0", "PIKA_PROFILE_CATEGORY": "General",
    "PIKA_PROFILE_INCOME": "500000", "PIKA_PROFILE_MARKS_12TH": "90.0",
    "PIKA_PROFILE_COLLEGE": "Example College",
}, clear=True), contextlib.redirect_stdout(io.StringIO()):
    pika = importlib.import_module("main")


from test_project_brief import fixture as project_fixture
from test_project_brief import project as project_generator


def example_project():
    return project_fixture(), {"week": 1, "domain": "Sports", "difficulty": "Beginner", "date": "25 Oct 2026"}


NO_DELIVERY = {"slack": False, "telegram": False, "overall": False}
FALLBACK = {"slack": False, "telegram": True, "overall": True}


def search_result(jobs=None, source_status="ok"):
    from scraper import InternshipSearchResult
    jobs = jobs or []
    return InternshipSearchResult(jobs, {
        "source_status": source_status, "cards_found": len(jobs),
        "cards_sampled": len(jobs), "parsed": len(jobs), "parse_errors": 0,
        "relevant": len(jobs), "not_relevant": 0, "needs_review": 0,
    })


class RunStatusTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = patch.object(pika, "PROJECT_GUIDE_DIR", Path(temporary.name))
        directory.start()
        self.addCleanup(directory.stop)
        pika._activity.clear()
        pika._persistence_failures.clear()
        self.preview = patch.object(pika, "IS_TESTING", True)
        self.preview.start()
        self.addCleanup(self.preview.stop)
        # Check after the run so caught delivery errors cannot hide unexpected sends.
        for name in ("send_to_slack", "send_to_telegram", "send_document_to_slack", "send_document_to_telegram"):
            guard = patch.object(pika, name, return_value=False)
            blocked = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(blocked.assert_not_called)

    def complete(self, name, found=1, delivered=False):
        def runner():
            pika.record_activity(name, found=found, delivered=delivered)
        return name, runner

    def run_features(self, features, output=None):
        output = output or io.StringIO()
        with patch.object(pika, "FEATURE_RUNNERS", features), contextlib.redirect_stdout(output):
            try:
                pika.run_pika()
            except SystemExit as error:
                return error.code
        return 0

    def test_successful_previews_do_not_require_delivery(self):
        with patch.object(pika, "save_activity_run") as save:
            self.assertEqual(self.run_features([self.complete("Example feature")]), 0)
        save.assert_not_called()
        self.assertEqual(pika._activity["Example feature"]["status"], "previewed")

    def test_only_failed_feature_is_retried_and_successful_features_are_not_resent(self):
        stable_names = [f"Stable feature {index}" for index in range(1, 6)]
        calls = {name: 0 for name in stable_names}
        calls["flaky"] = 0

        def stable(name):
            def runner():
                calls[name] += 1
                pika.record_activity(name, found=1)
            return runner

        def flaky():
            calls["flaky"] += 1
            if calls["flaky"] == 1:
                pika.record_activity("Flaky feature", found=None)
                pika.alert_failure("Flaky feature", "#pika-news", RuntimeError("private detail"))
                return
            pika.record_activity("Flaky feature", found=1)

        with patch.object(pika, "send_alert") as send:
            self.assertEqual(self.run_features([
                *((name, stable(name)) for name in stable_names),
                ("Flaky feature", flaky),
            ]), 0)

        self.assertEqual(calls, {**dict.fromkeys(stable_names, 1), "flaky": 2})
        self.assertTrue(all(pika._activity[name]["attempts"] == 1 for name in stable_names))
        self.assertEqual(pika._activity["Flaky feature"]["attempts"], 2)
        self.assertEqual(pika._activity["Flaky feature"]["retry_count"], 1)
        self.assertEqual(pika._activity["Flaky feature"]["status"], "previewed")
        send.assert_not_called()

    def test_feature_failure_after_retry_is_reported_once_with_safe_reason(self):
        calls = []
        output = io.StringIO()

        def broken():
            calls.append("called")
            pika.record_activity("Broken feature", found=None)
            pika.alert_failure(
                "Broken feature", "#pika-news",
                RuntimeError("private-provider-payload"),
            )

        with patch.object(pika, "send_alert") as send:
            self.assertEqual(self.run_features([("Broken feature", broken)], output=output), 1)

        self.assertEqual(len(calls), 2)
        self.assertEqual(pika._activity["Broken feature"]["attempts"], 2)
        self.assertEqual(pika._activity["Broken feature"]["retry_count"], 1)
        self.assertNotIn("private-provider-payload", pika._activity["Broken feature"]["failure_reason"])
        send.assert_called_once()
        alert = send.call_args.args[1]
        self.assertIn("failed after 2 attempts", alert)
        self.assertNotIn("private-provider-payload", alert)
        self.assertIn("Broken feature: failed (2 attempts, 1 retry)", output.getvalue())

    def test_caught_project_error_fails_run_after_other_features_finish(self):
        features = [self.complete(name) for name, _ in pika.FEATURE_RUNNERS if name != "Project Generator"]
        features.append(("Project Generator", pika.run_project_generator))
        with patch.object(pika, "generate_project_guide", side_effect=RuntimeError("503 UNAVAILABLE")), \
             patch.object(pika, "alert_failure"), patch.object(pika, "save_activity_run") as save:
            self.assertEqual(self.run_features(features), 1)
        save.assert_not_called()
        self.assertEqual(len(pika._activity), 6)
        self.assertEqual(pika._activity["Project Generator"]["status"], "failed")
        self.assertTrue(all(result["status"] == "previewed" for name, result in pika._activity.items()
                            if name != "Project Generator"))

    def test_complete_week_three_preview_creates_word_without_sending_or_consuming_history(self):
        from docx import Document
        history_path = pika.PROJECT_GUIDE_DIR / 'history.json'
        history_path.write_text('{"weeks":[{"week":1},{"week":2}]}')
        before = history_path.read_bytes()
        sentinel = pika.PROJECT_GUIDE_DIR / 'must-not-execute'
        guide = project_fixture()
        guide['title'] = 'Offline Finance Contract Fixture'
        guide['code_explanation'] = 'load_values supplies sample values; train_model computes their mean.'
        guide['files'] = [
            {'path': 'main.py', 'content': (
                'from data import load_values\nfrom model import train_model\n'
                'from pathlib import Path\n'
                f'Path({str(sentinel)!r}).write_text("must not execute")\n'
                'print(train_model(load_values()))\n')},
            {'path': 'data.py', 'content': 'def load_values():\n    return [1.0, 2.0, 3.0]\n'},
            {'path': 'model.py', 'content': 'def train_model(values):\n    return sum(values) / len(values)\n'},
        ]
        with patch.object(project_generator, 'HISTORY_FILE', str(history_path)), \
             patch.object(project_generator, 'call_gemini', return_value=json.dumps(guide)) as model, \
             patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')), \
             patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('No network')), \
             patch.object(pika, 'send_document_to_slack') as slack, \
             patch.object(pika, 'send_document_to_telegram') as telegram, \
             patch.object(pika, 'record_project_success') as record, \
             patch.object(pika, 'save_activity_run') as activity:
            self.assertEqual(self.run_features([('Project Generator', pika.run_project_generator)]), 0)
        model.assert_called_once()
        self.assertEqual(model.call_args.kwargs['difficulty'], 'Beginner')
        self.assertEqual(model.call_args.kwargs['request_stats'], {})
        for mock in (slack, telegram, record, activity): mock.assert_not_called()
        self.assertEqual(history_path.read_bytes(), before)
        self.assertFalse(sentinel.exists())
        self.assertEqual(pika._activity['Project Generator']['status'], 'previewed')
        path = pika.PROJECT_GUIDE_DIR / 'pika-week-03-finance.docx'
        document = Document(path)
        text = '\n'.join(p.text for p in document.paragraphs)
        self.assertIn(guide['title'], text)
        self.assertIn('Transport', text)
        self.assertEqual(len([p for p in document.paragraphs if p.style.name == 'Heading 1']), 13)
        for item in guide['files']:
            self.assertIn(item['path'], text)
            self.assertIn(item['content'].strip(), text)

    def test_bad_file_entries_stop_the_real_preview_before_word_or_history(self):
        cases = [
            ([{'path': 'src/private.py', 'content': 'pass'}], 'starter_file_name_unsafe'),
            ([{'path': 'main.py', 'content': ' '}], 'starter_file_source_empty'),
            ([{'path': 'main.py', 'content': 'def broken(:'}], 'starter_file_syntax'),
            ([{'path': 'main.py', 'content': 'import private_missing'}], 'starter_file_imports'),
        ]
        for files, code in cases:
            guide = project_fixture(); guide['files'] = files
            output = io.StringIO()
            with self.subTest(code=code), \
                 patch.object(project_generator, 'load_history', return_value=[{}, {}]), \
                 patch.object(project_generator, 'call_gemini', return_value=json.dumps(guide)) as model, \
                 patch.object(socket.socket, 'connect', side_effect=AssertionError('No network')), \
                 patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('No network')), \
                 patch.object(pika, 'write_project_document') as writer, \
                 patch.object(pika, 'send_alert') as alert, \
                 patch.object(pika, 'record_project_success') as record, \
                 patch.object(pika, 'save_activity_run') as activity:
                self.assertEqual(self.run_features([('Project Generator', pika.run_project_generator)], output), 1)
            self.assertIn(code, output.getvalue())
            self.assertEqual(model.call_count, 2)
            for mock in (writer, record, activity): mock.assert_not_called()
            alert.assert_called_once()
            self.assertIn('failed after 2 attempts', alert.call_args.args[1])
            self.assertIn('static validation', alert.call_args.args[1])
            self.assertEqual(pika._activity['Project Generator']['status'], 'failed')

    def test_each_real_feature_wrapper_marks_caught_exceptions(self):
        cases = [
            ("Internship Finder", pika.run_internship_finder, "search_internshala"),
            ("AI News", pika.run_ai_news, "fetch_ai_news"),
            ("GitHub Trending", pika.run_github_trending, "fetch_github_trending"),
            ("Scholarship Finder", pika.run_scholarship_finder, "scrape_buddy4study"),
            ("Hackathon Finder", pika.run_hackathon_finder, "scrape_devfolio"),
            ("Project Generator", pika.run_project_generator, "generate_project_guide"),
        ]
        for name, runner, source in cases:
            with self.subTest(feature=name), patch.object(pika, source, side_effect=RuntimeError("offline error")), \
                 patch.object(pika, "alert_failure"):
                self.assertEqual(self.run_features([(name, runner)]), 1)

    def test_unexpected_thread_exception_is_recorded(self):
        def broken():
            raise RuntimeError("unexpected error")
        self.assertEqual(self.run_features([("Broken", broken), self.complete("Other")]), 1)
        self.assertEqual(pika._activity["Broken"]["status"], "failed")
        self.assertEqual(pika._activity["Other"]["status"], "previewed")

    def test_missing_result_is_not_silently_successful(self):
        self.assertEqual(self.run_features([("No result", lambda: None)]), 1)

    def test_zero_results_preview_remains_a_warning(self):
        with patch.object(pika, "search_internshala", return_value=search_result()), \
             patch.object(pika, "send_alert", return_value=NO_DELIVERY):
            self.assertEqual(self.run_features([("Internship Finder", pika.run_internship_finder)]), 0)
        self.assertEqual(pika._activity["Internship Finder"]["found"], 0)

    def test_hackathon_runner_excludes_expired_before_formatting_and_counting(self):
        def listing(title, deadline, provenance="live"):
            return {"title": title, "description": "Build Python AI applications",
                    "deadline": deadline, "link": "https://example.org/" + title,
                    "source": "Test source", "provenance": provenance}

        expired = [listing(f"Expired AI event {i}", "09 Jan 2026") for i in range(9)]
        expired.append(listing("Expired saved AI event", "09 Jan 2026", "saved_lead"))
        retained = [
            listing("Open AI event", "25 Jan 2026"),
            listing("Closing AI event", "15 Jan 2026"),
            listing("Today AI event", "10 Jan 2026"),
            listing("Unknown AI event", "Check website"),
            listing("Recurring AI event", "Ongoing"),
            listing("Saved AI lead", "Check website", "saved_lead"),
        ]
        for preview in (True, False):
            for survivors in (retained, []):
                with self.subTest(preview=preview, all_expired=not survivors), \
                     patch.object(pika, "IS_TESTING", preview), \
                     patch("hackathon_finder.now_ist", return_value=datetime(2026, 1, 10, 12, tzinfo=timezone.utc)), \
                     patch.object(pika, "scrape_devfolio", return_value=expired), \
                     patch.object(pika, "scrape_hackerearth", return_value=survivors[:3]), \
                     patch.object(pika, "scrape_unstop", return_value=survivors[3:5]), \
                     patch.object(pika, "get_known_hackathons", return_value=survivors[5:]), \
                     patch.object(pika, "send_alert", return_value=NO_DELIVERY if preview else FALLBACK) as send, \
                     patch.object(pika, "save_activity_run", return_value=True):
                    self.assertEqual(self.run_features([("Hackathon Finder", pika.run_hackathon_finder)]), 0)
                    channel, report = send.call_args.args
                    self.assertEqual(channel, "#pika-hackathons")
                    self.assertNotIn("Expired", report)
                    self.assertNotIn("STATUS: EXPIRED", report)
                    for item in survivors:
                        self.assertIn(item["title"], report)
                    if not survivors:
                        self.assertIn("0 source listings + 0 saved discovery leads shown", report)
                    activity = pika._activity["Hackathon Finder"]
                    live_count, saved_count = (5, 1) if survivors else (0, 0)
                    self.assertEqual(activity["found"], live_count)
                    self.assertEqual(activity["diagnostics"], {
                        "collection_status": "unknown", "sources": {},
                        "source_listings": live_count, "saved_leads": saved_count,
                        "shown_source_listings": live_count, "shown_saved_leads": saved_count,
                    })
                    self.assertEqual(activity["status"], "previewed" if preview else "delivered")

    def test_real_delivery_failure_fails_even_for_empty_report(self):
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(pika, "save_activity_run", return_value=True) as save, \
             patch.object(pika, "search_internshala", return_value=search_result()), \
             patch.object(pika, "send_alert", return_value=NO_DELIVERY):
            self.assertEqual(self.run_features([("Internship Finder", pika.run_internship_finder)]), 1)
        save.assert_called_once()

    def test_telegram_fallback_preserves_delivered_internships_on_partial_failure(self):
        jobs = [{"link": "https://example.org/internship"}]
        features = [("Internship Finder", pika.run_internship_finder),
                    ("Project Generator", pika.run_project_generator)]
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(pika, "search_internshala", return_value=search_result(jobs)), \
             patch.object(pika, "compute_new", return_value=(jobs, [jobs[0]["link"]])), \
             patch.object(pika, "format_internship_message", return_value="Example report"), \
             patch.object(pika, "send_to_slack", return_value=False) as slack, \
             patch.object(pika, "send_to_telegram", return_value=True) as telegram, \
             patch.object(pika, "save_seen", return_value=True) as seen, \
             patch.object(pika, "generate_project_guide", side_effect=RuntimeError("503")), \
             patch.object(pika, "alert_failure"), \
             patch.object(pika, "save_activity_run", return_value=True) as activity:
            self.assertEqual(self.run_features(features), 1)
        slack.assert_called_once()
        telegram.assert_called_once()
        seen.assert_called_once_with([jobs[0]["link"]])
        activity.assert_called_once()
        self.assertEqual(pika._activity["Internship Finder"]["status"], "delivered")
        self.assertEqual(pika._activity["Internship Finder"]["channel"], "telegram")

    def test_source_problem_fails_even_if_warning_is_delivered(self):
        for status in ("fetch_failed", "no_cards", "parse_failed"):
            with self.subTest(source=status), \
                 patch.object(pika, "search_internshala", return_value=search_result(source_status=status)), \
                 patch.object(pika, "send_alert", return_value=FALLBACK) as send, \
                 patch.object(pika, "save_seen") as seen:
                self.assertEqual(self.run_features([("Internship Finder", pika.run_internship_finder)]), 1)
                activity = pika._activity["Internship Finder"]
                self.assertEqual(activity["diagnostics"]["source_status"], status)
                self.assertIsNone(activity["found"])
                self.assertTrue(activity["delivered"])
                self.assertEqual(activity["attempts"], 1)
                self.assertEqual(send.call_count, 2)
                self.assertIn("does not establish", send.call_args_list[0].args[1])
                seen.assert_not_called()

    def test_review_items_do_not_enter_permanent_seen_history(self):
        review = {"link": "https://example.org/review", "relevance": "needs_review"}
        relevant = {"link": "https://example.org/relevant", "relevance": "relevant"}
        with patch.object(pika, "load_seen", return_value=["https://example.org/old"]):
            new, seen = pika.compute_new([review, review, relevant])
        self.assertEqual(new, [review, relevant])
        self.assertEqual(seen, ["https://example.org/old", relevant["link"]])

    def test_review_only_delivery_remains_reviewable_next_run(self):
        jobs = [{"link": "https://example.org/review", "relevance": "needs_review"}]
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(pika, "search_internshala", return_value=search_result(jobs)), \
             patch.object(pika, "load_seen", return_value=[]), \
             patch.object(pika, "format_internship_message", return_value="Review report"), \
             patch.object(pika, "send_alert", return_value=FALLBACK) as send, \
             patch.object(pika, "save_seen", return_value=True) as seen, \
             patch.object(pika, "save_activity_run", return_value=True):
            self.assertEqual(self.run_features([("Internship Finder", pika.run_internship_finder)]), 0)
        seen.assert_called_once_with([])
        self.assertIn("may appear again", send.call_args.args[1])

    def test_failed_internship_delivery_does_not_save_seen(self):
        jobs = [{"link": "https://example.org/relevant", "relevance": "relevant"}]
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(pika, "search_internshala", return_value=search_result(jobs)), \
             patch.object(pika, "load_seen", return_value=[]), \
             patch.object(pika, "format_internship_message", return_value="Example report"), \
             patch.object(pika, "send_alert", return_value=NO_DELIVERY), \
             patch.object(pika, "save_seen") as seen, \
             patch.object(pika, "save_activity_run", return_value=True):
            self.assertEqual(self.run_features([("Internship Finder", pika.run_internship_finder)]), 1)
        seen.assert_not_called()

    def test_failed_project_delivery_does_not_advance_week(self):
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(pika, "send_alert", return_value=NO_DELIVERY) as alert, \
             patch.object(pika, "generate_project_guide", return_value=example_project()), \
             patch.object(pika, "send_project_document", return_value=NO_DELIVERY), \
             patch.object(pika, "record_project_success") as history, \
             patch.object(pika, "save_activity_run", return_value=True):
            self.assertEqual(self.run_features([("Project Generator", pika.run_project_generator)]), 1)
        alert.assert_called_once()
        history.assert_not_called()

    def test_real_project_validation_failure_suppresses_report_and_history(self):
        project = importlib.import_module("project_generator")
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(project, "load_history", return_value=[]), \
             patch.object(project, "call_gemini", return_value='{"title":"private-model-payload"}'), \
             patch.object(pika, "record_project_success") as history, \
             patch.object(pika, "send_alert") as send, \
             patch.object(pika, "save_activity_run", return_value=True), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_features([("Project Generator", pika.run_project_generator)]), 1)
        history.assert_not_called()
        send.assert_called_once()
        self.assertNotIn("private-model-payload", send.call_args.args[1])

    def test_project_validation_retry_is_targeted_and_delivers_only_valid_guide(self):
        project = importlib.import_module("project_generator")
        invalid = project_fixture()
        invalid["dataset_url"] = "https://example.com/not-a-dataset-page"
        valid = project_fixture()
        responses = [json.dumps(invalid), json.dumps(valid)]
        prompts = []

        def generate(prompt, *, difficulty, request_stats):
            prompts.append(prompt)
            return responses.pop(0)

        with patch.object(pika, "IS_TESTING", False), \
             patch.object(project, "load_history", return_value=[]), \
             patch.object(project, "call_gemini", side_effect=generate), \
             patch.object(pika, "write_project_document", return_value=Path("guide.docx")), \
             patch.object(pika, "send_project_document", return_value=FALLBACK) as send_document, \
             patch.object(pika, "record_project_success", return_value=True) as history, \
             patch.object(pika, "send_alert") as alert, \
             patch.object(pika, "save_activity_run", return_value=True), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_features([
                ("Project Generator", pika.run_project_generator),
            ]), 0)

        self.assertEqual(len(prompts), 2)
        self.assertIn("specific HTTPS URL", prompts[1])
        self.assertNotIn("not-a-dataset-page", prompts[1])
        send_document.assert_called_once()
        history.assert_called_once()
        alert.assert_not_called()
        self.assertEqual(pika._activity["Project Generator"]["attempts"], 2)
        self.assertEqual(pika._activity["Project Generator"]["retry_count"], 1)

    def test_week_four_validation_retry_is_specific_and_bounded(self):
        project = importlib.import_module("project_generator")
        swallowed = "try:\n    work()\nexcept Exception:\n    print('private-example')"
        weather = ("def predict(data):\n    current = data.get('current_weather', {})\n"
                   "    return current.get('temperature', 15.0)")
        missing = "rows = read(path) if path.exists() else get_fixture_csv()"
        for first, second, expected in (
                (swallowed, weather, "swallowed an exception"),
                (weather, None, "invented readings"),
                (missing, None, "substituted a fixture")):
            with self.subTest(expected=expected):
                responses = []
                for source in (first, second):
                    guide = project_fixture()
                    if source:
                        guide["files"][0]["content"] = source
                    responses.append(json.dumps(guide))
                with (patch.object(project, "load_history", return_value=[{}] * 3),
                      patch.object(project, "call_gemini", side_effect=responses) as provider,
                      patch.object(pika, "write_project_document", return_value=Path("guide.docx")) as write,
                      patch.object(pika, "send_project_document", return_value=NO_DELIVERY) as send,
                      patch.object(pika, "record_project_success") as history,
                      patch.object(pika, "send_alert")):
                    status = self.run_features([("Project Generator", pika.run_project_generator)])
                self.assertEqual(provider.call_count, 2)
                initial, retry = [call.args[0] for call in provider.call_args_list]
                self.assertIn("Week: 4. Domain: Transport", initial)
                self.assertIn("reject missing/null values", initial)
                self.assertNotIn(expected, initial)
                self.assertIn(expected, retry)
                self.assertNotIn(first, retry)
                self.assertNotIn("private-example", retry)
                self.assertEqual(status, int(second is not None))
                self.assertEqual(write.call_count, int(second is None))
                self.assertEqual(send.call_count, int(second is None))
                history.assert_not_called()

    def test_successful_preview_never_writes_project_history(self):
        with patch.object(pika, "generate_project_guide", return_value=example_project()), \
             patch.object(pika, "send_project_document", return_value=NO_DELIVERY), \
             patch.object(pika, "record_project_success") as history:
            self.assertEqual(self.run_features([("Project Generator", pika.run_project_generator)]), 0)
        history.assert_not_called()

    def test_news_delivery_failure_is_not_reported_as_sent(self):
        output = io.StringIO()
        with patch.object(pika, "IS_TESTING", False), \
             patch.object(pika, "fetch_ai_news", return_value=[{}]), \
             patch.object(pika, "format_news_message", return_value="Example news"), \
             patch.object(pika, "send_alert", return_value=NO_DELIVERY), contextlib.redirect_stdout(output):
            pika.run_ai_news()
        self.assertNotIn("News briefing sent!", output.getvalue())
        self.assertEqual(pika._activity["AI News"]["status"], "failed")

    def test_delivered_internship_write_failure_is_reported(self):
        job = {'title': 'AI learning internship', 'company': 'Example Company',
               'stipend': 'Not stated', 'location': 'Remote',
               'link': 'https://example.org/regression'}
        with patch.object(pika, 'IS_TESTING', False), \
             patch.object(pika, 'load_seen', return_value=[]), \
             patch.object(pika, 'search_internshala', return_value=search_result([job])), \
             patch.object(pika, 'send_alert', return_value=FALLBACK), \
             patch.object(pika, 'save_seen', return_value=False) as save, \
             patch.object(pika, 'save_activity_run', return_value=True):
            self.assertEqual(self.run_features([('Internship Finder', pika.run_internship_finder)]), 1)
        save.assert_called_once()
        self.assertEqual(len(pika._persistence_failures), 1)
        self.assertTrue(pika._activity['Internship Finder']['delivered'])
        self.assertEqual(pika._activity['Internship Finder']['status'], 'delivered')

    def test_persistence_error_still_fails_run(self):
        def persistence_problem():
            pika.record_activity("Example", found=1, delivered=True)
            pika.record_persistence_failure("Example store", "offline write error")
        self.assertEqual(self.run_features([("Example", persistence_problem)]), 1)

    def test_results_are_reset_between_invocations(self):
        def failed():
            pika.record_activity("Example", found=None)
            pika.record_persistence_failure("Example", "old failure")
        self.assertEqual(self.run_features([("Example", failed)]), 1)
        self.assertEqual(self.run_features([self.complete("Example")]), 0)
        self.assertEqual(pika._persistence_failures, [])


if __name__ == "__main__":
    unittest.main()
