# Pika — Shared HTTP utility
# Retry with exponential backoff for transient errors (429/503/504)
# Used by all scraper files so the retry logic lives in one place
# instead of being duplicated five times.

import time
import requests

RETRYABLE_STATUS_CODES = (429, 503, 504)
BACKOFF_DELAYS = (1, 2, 4)  # seconds — max 3 retries


def fetch_with_retry(session, url, headers=None, timeout=15, max_retries=3):
    """
    GET a URL using the given requests.Session, retrying with
    exponential backoff (1s, 2s, 4s) if the response status is
    429 (Too Many Requests), 503 (Service Unavailable), or
    504 (Gateway Timeout), connection errors and timeouts. Other
    HTTP failures (such as 404) raise immediately. max_retries
    counts retries after the initial request.
    """
    last_exception = None

    for attempt in range(max_retries + 1):
        try:
            response = session.get(url, headers=headers, timeout=timeout)

            if response.status_code in RETRYABLE_STATUS_CODES:
                if attempt < max_retries:
                    delay = BACKOFF_DELAYS[attempt]
                    print(
                        f"⚠️ {response.status_code} from {url} — "
                        f"retrying in {delay}s "
                        f"(attempt {attempt + 1}/{max_retries})"
                    )
                    time.sleep(delay)
                    continue
                else:
                    response.raise_for_status()

            response.raise_for_status()
            return response

        except requests.exceptions.HTTPError as e:
            last_exception = e
            status = e.response.status_code if e.response is not None else None
            if status in RETRYABLE_STATUS_CODES and attempt < max_retries:
                delay = BACKOFF_DELAYS[attempt]
                print(
                    f"⚠️ {status} from {url} — retrying in {delay}s "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(delay)
                continue
            raise

        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            # Not in the retryable-status-code list, but worth one
            # retries too since these are often transient network blips
            last_exception = e
            if attempt < max_retries:
                delay = BACKOFF_DELAYS[attempt]
                print(
                    f"⚠️ Connection issue with {url} — retrying in {delay}s "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(delay)
                continue
            raise

    if last_exception:
        raise last_exception
