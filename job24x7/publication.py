"""Recognize original publication evidence produced by supported public adapters."""

import re

GREENHOUSE_PREFIX = "https://boards-api.greenhouse.io/v1/boards/"
DATE_EVIDENCE_FIELDS = ("posted_at", "posted_basis", "published_date", "date_evidence_url", "date_evidence_source")


def greenhouse_evidence_url(slug, posting_id):
    return f"{GREENHOUSE_PREFIX}{slug}/jobs/{posting_id}"


def has_original_evidence(record):
    url = record.get("date_evidence_url") or ""
    return (
        record.get("posted_basis") == "employer_first_published"
        and record.get("date_evidence_source") == "greenhouse_api"
        and isinstance(url, str)
        and re.fullmatch(re.escape(GREENHOUSE_PREFIX) + r"[A-Za-z0-9_-]+/jobs/[0-9]+", url) is not None
    )


def clear_original_evidence(record):
    if record.get("posted_basis") == "employer_first_published":
        record["posted_basis"] = "caller_reported"
    record.pop("date_evidence_url", None)
    record.pop("date_evidence_source", None)
