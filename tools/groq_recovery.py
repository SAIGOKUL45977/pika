"""Bounded sequential Groq requests with allowlisted diagnostics only."""

from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime
import math
import re
import time

from groq import APIStatusError, RateLimitError


ASSESSMENT_SECONDS = 90.0
MAX_WAIT_SECONDS = 60.0
REQUEST_SECONDS = 20.0
_ERROR_CODES = frozenset({"rate_limit_exceeded", "rate_limit_error", "insufficient_quota"})


def _number(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,12}(?:\.\d{1,6})?", value.strip()):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _duration(value):
    if not isinstance(value, str) or len(value) > 80:
        return None
    match = re.fullmatch(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?"
                         r"(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?", value.strip())
    if not match or not any(match.groups()):
        return None
    result = sum(float(part or 0) * scale for part, scale in zip(match.groups(), (3600, 60, 1, .001)))
    return result if math.isfinite(result) and result <= 1e12 else None


def _retry_after(value):
    seconds = _number(value)
    if seconds is not None:
        return seconds
    if not isinstance(value, str) or len(value) > 100:
        return None
    try:
        target = parsedate_to_datetime(value)
        if target.tzinfo is None:
            return None
        # Compare with local time; a stale provider Date header must not shorten a wait.
        seconds = max(0.0, target.astimezone(timezone.utc).timestamp() - time.time())
        return seconds if math.isfinite(seconds) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _snapshot(status, headers, body=None):
    """Never copy arbitrary headers, provider text or request identifiers."""
    result = {"status": status}
    for name in ("limit-requests", "remaining-requests", "limit-tokens", "remaining-tokens"):
        value = _number(headers.get("x-ratelimit-" + name))
        if value is not None:
            result[name.replace("-", "_")] = value
    for name in ("reset-requests", "reset-tokens"):
        value = _duration(headers.get("x-ratelimit-" + name))
        if value is not None:
            result[name.replace("-", "_") + "_seconds"] = value
    value = _retry_after(headers.get("retry-after"))
    if value is not None:
        result["retry_after_seconds"] = value
    error = body.get("error", body) if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and code in _ERROR_CODES:
        result["error_code"] = code
    return result


def _usage(completion):
    usage = getattr(completion, "usage", None)
    return {name: value for name in ("prompt_tokens", "completion_tokens", "total_tokens")
            if isinstance(value := getattr(usage, name, None), int)
            and not isinstance(value, bool) and 0 <= value <= 10**12}


@dataclass
class RequestResult:
    completion: object = None
    outcome: str = ""
    diagnostics: dict = field(default_factory=dict)


class AssessmentBudget:
    """One batch deadline for request admission/waits; HTTP calls get remaining timeouts.

    SDK network timeouts are per operation, not a process-killing wall-clock timer.
    No further call or wait is admitted after the monotonic deadline.
    """

    def __init__(self, *, seconds=ASSESSMENT_SECONDS, clock=None, sleep=None):
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.deadline = self.clock() + seconds
        self.ready_at = self.clock()
        self.deferred = ""

    def complete(self, client, kwargs):
        diagnostics = {"attempts": 0, "retries": 0, "wait_seconds": 0.0, "responses": [], "usage": {}}

        def defer(outcome, reason):
            self.deferred = reason
            diagnostics["deferred_reason"] = reason
            return RequestResult(outcome=outcome, diagnostics=diagnostics)

        if self.deferred:
            return defer("rate_limited" if self.deferred != "time_budget" else "budget_deferred", self.deferred)
        for attempt in range(2):
            remaining = self.deadline - self.clock()
            if remaining <= 0:
                return defer("budget_deferred", "time_budget")
            wait = max(0.0, self.ready_at - self.clock())
            if wait:
                if wait > MAX_WAIT_SECONDS or wait >= remaining:
                    return defer("rate_limited", "delay_exceeds_budget")
                self.sleep(wait)
                diagnostics["wait_seconds"] += wait
                if self.clock() < self.ready_at:
                    return defer("rate_limited", "wait_interrupted")
            remaining = self.deadline - self.clock()
            if remaining <= 0:
                return defer("budget_deferred", "time_budget")
            diagnostics["attempts"] += 1
            diagnostics["retries"] = attempt
            try:
                # Explicitly disable hidden SDK retries even for injected clients.
                request_client = client.with_options(max_retries=0, timeout=min(REQUEST_SECONDS, remaining))
                response = request_client.chat.completions.with_raw_response.create(**kwargs)
                snapshot = _snapshot(response.status_code, response.headers)
                diagnostics["responses"].append(snapshot)
                completion = response.parse()
                diagnostics["usage"] = _usage(completion)
                if snapshot.get("remaining_requests") == 0:
                    self.deferred = "request_quota_exhausted"
                elif snapshot.get("remaining_tokens") == 0:
                    delay = snapshot.get("reset_tokens_seconds")
                    if delay is None:
                        self.deferred = "reset_unknown"
                    else:
                        self.ready_at = self.clock() + delay
                return RequestResult(completion=completion, diagnostics=diagnostics)
            except RateLimitError as error:
                snapshot = _snapshot(429, error.response.headers, error.body)
                diagnostics["responses"].append(snapshot)
                if snapshot.get("error_code") == "insufficient_quota":
                    return defer("rate_limited", "provider_quota_exhausted")
                if attempt:
                    return defer("rate_limited", "retry_exhausted")
                if snapshot.get("remaining_requests") == 0:
                    return defer("rate_limited", "request_quota_exhausted")
                delay = snapshot.get("retry_after_seconds")
                if delay is None and snapshot.get("remaining_tokens") == 0:
                    delay = snapshot.get("reset_tokens_seconds")
                if delay is None:
                    return defer("rate_limited", "reset_unknown")
                if delay > MAX_WAIT_SECONDS or delay >= self.deadline - self.clock():
                    return defer("rate_limited", "delay_exceeds_budget")
                self.ready_at = self.clock() + delay
            except Exception as error:
                if isinstance(error, APIStatusError):
                    diagnostics["responses"].append(_snapshot(error.status_code, error.response.headers, error.body))
                diagnostics["failure"] = "http_error" if isinstance(error, APIStatusError) else "request_error"
                return RequestResult(outcome="provider_error", diagnostics=diagnostics)
