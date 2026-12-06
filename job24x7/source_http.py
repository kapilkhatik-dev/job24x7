"""Read limited JSON responses from public job feeds."""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_RESPONSE_BYTES = 10 * 1024 * 1024
USER_AGENT = "Job24x7 (+https://github.com/kapilkhatik-dev/job24x7)"


class SourceError(Exception):
    """A failed source must never look like a healthy empty response."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def source_request(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise ValueError("Use an HTTPS public job-feed endpoint.")
    return Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})



def open_source(request, timeout):
    return build_opener(NoRedirect).open(request, timeout=timeout)


def read_bounded_json(response):
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise ValueError("Source response exceeds 10 MiB.")
    return json.loads(data)


def read_bounded_cache(path):
    # Storing parsed JSON with metadata can expand it compared with the wire document.
    with path.open("rb") as stream:
        data = stream.read(4 * MAX_RESPONSE_BYTES + 1)
    if len(data) > 4 * MAX_RESPONSE_BYTES:
        raise ValueError("Source cache exceeds 40 MiB.")
    return json.loads(data)


def greenhouse_posting(url):
    # Only the caller's fixed Greenhouse endpoint is contacted. No redirects or cache.
    try:
        with open_source(source_request(url), timeout=25) as response:
            return read_bounded_json(response)
    except (OSError, ValueError, RecursionError) as error:
        raise SourceError("Could not read the live Greenhouse posting.") from error


class Fetcher:
    def __init__(self, cache_dir, ttl_hours=24, timeout=25):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl = timedelta(hours=max(0.25, min(float(ttl_hours), 24)))
        self.timeout = min(25, timeout)

    def get(self, url):
        path = self.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".json")
        saved = None
        if path.exists():
            try:
                saved = read_bounded_cache(path)
                fetched_at = datetime.fromisoformat(saved["fetched_at"])
                if datetime.now(UTC) - fetched_at < self.ttl:
                    return saved["data"], "cached", saved["fetched_at"], "Source cache"
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                saved = None
        failure = ""
        for attempt in range(2):
            try:
                request = source_request(url)
                with open_source(request, timeout=self.timeout) as response:
                    data = read_bounded_json(response)
                timestamp = datetime.now(UTC).isoformat()
                path.write_text(json.dumps({"fetched_at": timestamp, "url": url, "data": data}, ensure_ascii=False), encoding="utf-8")
                return data, "live", timestamp, ""
            except HTTPError as error:
                failure = f"HTTP {error.code}: {error.reason}"
                if error.code == 429 and attempt == 0:
                    try:
                        wait = float(error.headers.get("Retry-After", "5"))
                    except ValueError:
                        wait = 5
                    if 0 <= wait <= 10:
                        time.sleep(wait)
                        continue
                    failure += "; server backoff exceeds 10 seconds, stopped this source"
                break
            except (URLError, TimeoutError, OSError, ValueError, RecursionError) as error:
                failure = f"{type(error).__name__}: {error}"
                break
        if saved:
            return saved["data"], "stale-cache", saved["fetched_at"], failure
        raise SourceError(failure or "Unknown request failure")
