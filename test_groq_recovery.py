"""Exercise real SDK response/error handling with fake time and no live services."""

import contextlib
from email.utils import formatdate
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from groq import Groq

from test_internship_filter import JOB, card, payload, relevance, scraper
from tools.groq_recovery import AssessmentBudget


class Clock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


class GroqRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.budget = AssessmentBudget(clock=self.clock, sleep=self.clock.sleep)
        self.responses = []
        self.requests = []
        self.output = io.StringIO()
        for fixture in (patch.dict(os.environ, {}, clear=True),
                        patch.object(socket.socket, "connect", side_effect=AssertionError("No network")),
                        patch.object(socket.socket, "connect_ex", side_effect=AssertionError("No network"))):
            fixture.start()
            self.addCleanup(fixture.stop)
        http = httpx.Client(transport=httpx.MockTransport(self.respond))
        self.addCleanup(http.close)
        # Deliberately enable SDK retries here: the implementation must override them.
        self.client = Groq(api_key="fictitious-key", http_client=http, max_retries=2)
        self.addCleanup(self.client.close)

    def respond(self, request):
        self.requests.append(request)
        status, headers, body, elapsed = self.responses.pop(0)
        self.clock.now += elapsed
        if isinstance(body, Exception):
            raise body
        return httpx.Response(status, headers=headers, json=body)

    def success(self, headers=None, elapsed=0, content=None):
        content = content or json.dumps({"decision": "relevant", "reason": "Role evidence."})
        return (200, headers or {}, payload(content), elapsed)

    def limited(self, headers=None, elapsed=0):
        return (429, headers or {}, {"error": {"message": "private-provider-payload",
                                               "code": "rate_limit_exceeded"}}, elapsed)

    def assess(self, job=None):
        with contextlib.redirect_stdout(self.output):
            return relevance.assess_internship(JOB if job is None else job,
                                               client=self.client, budget=self.budget)

    def test_retry_after_then_success_preserves_validation_usage_and_request(self):
        self.responses = [self.limited({"retry-after": "2"}), self.success({
            "x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "450",
        })]
        result = self.assess()
        self.assertEqual((result.decision, result.outcome), ("relevant", "valid"))
        self.assertEqual(self.clock.waits, [2])
        data = result.request_diagnostics
        self.assertEqual((data["attempts"], data["retries"]), (2, 1))
        self.assertEqual([r["status"] for r in data["responses"]], [429, 200])
        self.assertEqual(data["responses"][0]["error_code"], "rate_limit_exceeded")
        self.assertEqual(data["usage"], {"prompt_tokens": 50, "completion_tokens": 70, "total_tokens": 120})
        self.assertEqual(json.loads(self.requests[0].content), json.loads(self.requests[1].content))
        self.assertEqual(data["responses"][1]["remaining_tokens"], 450)

    def test_second_429_defers_rest_of_batch_without_more_calls(self):
        self.responses = [self.limited({"retry-after": "1"}), self.limited({"retry-after": "1"})]
        first, second = self.assess(), self.assess()
        self.assertEqual((first.decision, first.outcome), ("needs_review", "rate_limited"))
        self.assertEqual(second.outcome, "rate_limited")
        self.assertEqual(second.request_diagnostics["attempts"], 0)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.clock.waits, [1])

    def test_absent_or_invalid_retry_hint_defers_without_guessing(self):
        for value in (None, "-1", "nan", "inf", "private-header-text", "1e3"):
            with self.subTest(value=value):
                self.budget = AssessmentBudget(clock=self.clock, sleep=self.clock.sleep)
                self.responses = [self.limited({} if value is None else {"retry-after": value})]
                result = self.assess()
                self.assertEqual(result.outcome, "rate_limited")
                self.assertEqual(result.request_diagnostics["attempts"], 1)
                self.assertEqual(result.request_diagnostics["deferred_reason"], "reset_unknown")
        self.assertEqual(self.clock.waits, [])

    def test_long_server_delay_is_never_shortened_to_the_cap(self):
        for delay in ("61", "3600"):
            with self.subTest(delay=delay):
                self.budget = AssessmentBudget(clock=self.clock, sleep=self.clock.sleep)
                self.responses = [self.limited({"retry-after": delay})]
                result = self.assess()
                self.assertEqual(result.request_diagnostics["deferred_reason"], "delay_exceeds_budget")
                self.assertEqual(result.request_diagnostics["responses"][0]["retry_after_seconds"], float(delay))
        self.assertEqual(self.clock.waits, [])

    def test_token_reset_hint_can_recover_when_retry_after_is_unavailable(self):
        self.responses = [self.limited({"x-ratelimit-remaining-tokens": "0",
                                        "x-ratelimit-reset-tokens": "2500ms"}), self.success()]
        self.assertEqual(self.assess().outcome, "valid")
        self.assertEqual(self.clock.waits, [2.5])

    def test_http_date_retry_after_is_supported(self):
        wall = 1793606400
        self.responses = [self.limited({"retry-after": formatdate(wall + 5, usegmt=True)}), self.success()]
        with patch("tools.groq_recovery.time.time", return_value=wall):
            self.assertEqual(self.assess().outcome, "valid")
        self.assertEqual(self.clock.waits, [5])

    def test_elapsed_requests_and_waits_share_one_batch_budget(self):
        self.responses = [self.success(elapsed=40), self.limited({"retry-after": "50"})]
        self.assertEqual(self.assess().outcome, "valid")
        result = self.assess()
        self.assertEqual(result.outcome, "rate_limited")
        self.assertEqual(result.request_diagnostics["deferred_reason"], "delay_exceeds_budget")
        self.assertEqual(self.clock.waits, [])

    def test_no_request_starts_after_the_deadline(self):
        self.clock.now = 90
        result = self.assess()
        self.assertEqual((result.decision, result.outcome), ("needs_review", "budget_deferred"))
        self.assertEqual(self.requests, [])
        self.assertEqual(result.request_diagnostics["attempts"], 0)

    def test_request_timeout_is_clipped_to_remaining_batch_time(self):
        self.responses = [self.success(elapsed=85), self.success()]
        self.assess()
        self.assess()
        self.assertEqual(set(self.requests[0].extensions["timeout"].values()), {20})
        self.assertEqual(set(self.requests[1].extensions["timeout"].values()), {5})

    def test_oversleep_does_not_start_an_expired_retry(self):
        def oversleep(seconds):
            self.clock.now += 91
        self.budget.sleep = oversleep
        self.responses = [self.limited({"retry-after": "2"})]
        self.assertEqual(self.assess().outcome, "budget_deferred")
        self.assertEqual(len(self.requests), 1)

    def test_interrupted_sleep_does_not_retry_early(self):
        self.budget.sleep = lambda seconds: None
        self.responses = [self.limited({"retry-after": "2"})]
        result = self.assess()
        self.assertEqual(result.request_diagnostics["deferred_reason"], "wait_interrupted")
        self.assertEqual(len(self.requests), 1)

    def test_non429_errors_get_no_application_or_hidden_sdk_retries(self):
        for status in (400, 401, 403, 422, 503):
            with self.subTest(status=status):
                self.responses = [(status, {"retry-after": "1"},
                                   {"error": {"message": "private-provider-payload"}}, 0)]
                result = self.assess()
                self.assertEqual(result.outcome, "provider_error")
                self.assertEqual(result.request_diagnostics["attempts"], 1)
                self.assertEqual(result.request_diagnostics["responses"][0]["status"], status)
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(self.clock.waits, [])

    def test_network_errors_are_reviewable_without_retry(self):
        self.responses = [(200, {}, httpx.ReadTimeout("private-provider-payload"), 0)]
        result = self.assess()
        self.assertEqual((result.decision, result.outcome), ("needs_review", "provider_error"))
        self.assertEqual(len(self.requests), 1)

    def test_success_headers_pace_next_call_when_token_balance_is_zero(self):
        self.responses = [self.success({"x-ratelimit-remaining-tokens": "0",
                                        "x-ratelimit-reset-tokens": "2s"}), self.success()]
        self.assess()
        second = self.assess()
        self.assertEqual(second.outcome, "valid")
        self.assertEqual(second.request_diagnostics["retries"], 0)
        self.assertEqual(self.clock.waits, [2])

    def test_daily_request_balance_zero_defers_even_with_a_short_retry_hint(self):
        self.responses = [self.limited({"retry-after": "1", "x-ratelimit-remaining-requests": "0"})]
        first, second = self.assess(), self.assess()
        self.assertEqual(first.outcome, "rate_limited")
        self.assertEqual(second.request_diagnostics["deferred_reason"], "request_quota_exhausted")
        self.assertEqual(len(self.requests), 1)

    def test_insufficient_quota_requires_deferral_instead_of_retry(self):
        self.responses = [(429, {"retry-after": "1"},
                           {"error": {"code": "insufficient_quota", "message": "private-provider-payload"}}, 0)]
        result = self.assess()
        self.assertEqual(result.request_diagnostics["deferred_reason"], "provider_quota_exhausted")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.clock.waits, [])

    def test_raw_headers_error_text_and_unrecognized_codes_never_enter_trace(self):
        self.responses = [(429, {"authorization": "private-header-text", "x-request-id": "private-header-text",
                                "retry-after": "private-header-text", "x-ratelimit-limit-tokens": "private-header-text"},
                           {"error": {"code": "private-provider-payload", "message": "private-provider-payload"}}, 0)]
        result = self.assess()
        trace = json.dumps(scraper._assessment_record({**JOB, "link": "https://example.org/role"}, result)) + self.output.getvalue()
        for secret in ("private-header-text", "private-provider-payload", "fictitious-key"):
            self.assertNotIn(secret, trace)
        self.assertEqual(result.request_diagnostics["responses"], [{"status": 429}])

    def test_recovered_response_still_requires_a_source_matched_excerpt(self):
        self.responses = [self.limited({"retry-after": "0"}),
                          self.success(content=json.dumps({"decision": "not_relevant", "reason": "Made-up duties"}))]
        result = self.assess()
        self.assertEqual((result.decision, result.outcome), ("needs_review", "invalid_response"))
        self.assertEqual(result.validation_issue, "reason_not_in_source")

    def test_learning_exclusion_safeguard_also_runs_after_recovery(self):
        excerpt = "Complete AI learning assignments."
        self.responses = [self.limited({"retry-after": "0"}),
                          self.success(content=json.dumps({"decision": "not_relevant", "reason": excerpt}))]
        result = self.assess({**JOB, "description": excerpt})
        self.assertEqual((result.decision, result.outcome), ("needs_review", "exclusion_needs_review"))

    def test_collection_keeps_deferred_listings_and_reports_safe_usage(self):
        self.responses = [self.success(), self.limited({"retry-after": "61"})]
        with patch.object(scraper, "fetch_with_retry", return_value=SimpleNamespace(text="".join(card(i) for i in range(3)))), \
             patch.object(scraper, "fetch_details", return_value={"details_checked": True, "description": "Role evidence."}), \
             patch.object(relevance, "get_groq_client", return_value=self.client), \
             patch.object(scraper, "AssessmentBudget", return_value=self.budget), \
             contextlib.redirect_stdout(self.output):
            result = scraper.search_internshala()
        self.assertEqual(len(result.jobs), 3)
        self.assertEqual(result.diagnostics["ai_outcomes"], {"valid": 1, "rate_limited": 2})
        self.assertEqual(result.diagnostics["api_attempts"], 2)
        self.assertEqual(result.diagnostics["rate_limit_responses"], 1)
        self.assertEqual(result.diagnostics["prompt_tokens"], 50)
        self.assertEqual(result.diagnostics["total_tokens"], 120)
        self.assertEqual(result.assessments[-1]["request_diagnostics"]["attempts"], 0)
        self.assertIn("2 deferred after Groq rate limiting", scraper.format_search_summary(result))
        self.assertEqual(len(self.requests), 2)

    def test_observed_eight_successes_then_throttle_can_finish_the_batch(self):
        self.responses = ([self.success()] * 8 + [self.limited({"retry-after": "2"}),
                                                   self.success(), self.success()])
        with patch.object(scraper, "fetch_with_retry", return_value=SimpleNamespace(text="".join(card(i) for i in range(10)))), \
             patch.object(scraper, "fetch_details", return_value={"details_checked": True, "description": "Role evidence."}), \
             patch.object(relevance, "get_groq_client", return_value=self.client), \
             patch.object(scraper, "AssessmentBudget", return_value=self.budget), \
             contextlib.redirect_stdout(self.output):
            result = scraper.search_internshala()
        self.assertEqual(result.diagnostics["ai_outcomes"], {"valid": 10})
        self.assertEqual(result.diagnostics["api_attempts"], 11)
        self.assertEqual(result.diagnostics["rate_limit_recoveries"], 1)
        self.assertEqual(result.diagnostics["prompt_tokens"], 500)
        self.assertEqual(result.diagnostics["completion_tokens"], 700)
        self.assertEqual(result.diagnostics["total_tokens"], 1200)
        self.assertEqual(self.clock.waits, [2])
        self.assertIn("1 recovered after waiting", scraper.format_search_summary(result))


class ScraperEntrypointTests(unittest.TestCase):
    """Exercise fresh Python startup without inheriting the test runner's paths."""

    def run_preview(self, *, module=False, outside_repo=False):
        root = Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            # Python loads this before the target. No credentials, .env loading,
            # live sockets, website requests or provider calls are needed.
            (folder / "sitecustomize.py").write_text(textwrap.dedent('''\
                import socket
                import sys

                def deny_network(*args, **kwargs):
                    raise AssertionError("Live network is forbidden in startup tests")

                socket.socket.connect = deny_network
                socket.socket.connect_ex = deny_network

                import dotenv
                import requests
                dotenv.load_dotenv = lambda *args, **kwargs: False

                def offline_request(self, method, url, *args, **kwargs):
                    if method.upper() != "GET" or url != (
                        "https://internshala.com/internships/"
                        "machine-learning,artificial-intelligence,data-science-internship"
                    ):
                        raise AssertionError("Unexpected request in startup test")
                    response = requests.Response()
                    response.status_code = 200
                    response.url = url
                    response._content = b"<html><body>No cards in offline fixture</body></html>"
                    print("offline source fixture used", file=sys.stderr)
                    return response

                requests.sessions.Session.request = offline_request
                print("offline startup guards active", file=sys.stderr)
            '''), encoding="utf-8")
            env = {name: os.environ[name] for name in
                   ("PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH") if name in os.environ}
            # Preserve external dependency locations used by isolated test
            # environments, but never supply the repo as an accidental fix.
            paths = [str(folder)]
            for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep):
                if entry and Path(entry).resolve() not in (root, root / "tools"):
                    paths.append(entry)
            env["PYTHONPATH"] = os.pathsep.join(paths)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            command = ([sys.executable, "-m", "tools.scraper"] if module else
                       [sys.executable, str(root / "tools" / "scraper.py")])
            result = subprocess.run(command, cwd=folder if outside_repo else root,
                                    env=env, capture_output=True, text=True,
                                    encoding="utf-8", timeout=20)
        self.assertIn("offline startup guards active", result.stderr)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("offline source fixture used", result.stderr)
        self.assertIn("Pika Internship Report", result.stdout)
        self.assertIn("No new candidates in this sample.", result.stdout)

    def test_direct_script_from_repo_root(self):
        self.run_preview()

    def test_direct_script_from_another_directory(self):
        self.run_preview(outside_repo=True)

    def test_module_entrypoint_from_repo_root(self):
        self.run_preview(module=True)


if __name__ == "__main__":
    unittest.main()
