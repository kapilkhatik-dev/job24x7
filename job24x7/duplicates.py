"""Reconcile stable posting identities and label near duplicates for review."""

import hashlib
import re
from collections import defaultdict
from urllib.parse import urlsplit

from .eligibility import availability, employer_geography, work_mode
from .fit import overall_minimum
from .geography import EU_SCOPE, WORLDWIDE, country_code

ATS = {"ashby", "greenhouse", "lever", "smartrecruiters", "workable"}
IDENTITY_PART = re.compile(r"[A-Za-z0-9_-]{1,140}")
HOSTS = {
    "boards.greenhouse.io": ("greenhouse", ""),
    "job-boards.greenhouse.io": ("greenhouse", ""),
    "boards.eu.greenhouse.io": ("greenhouse", "eu"),
    "job-boards.eu.greenhouse.io": ("greenhouse", "eu"),
    "jobs.lever.co": ("lever", ""),
    "jobs.eu.lever.co": ("lever", "eu"),
    "jobs.ashbyhq.com": ("ashby", ""),
    "jobs.smartrecruiters.com": ("smartrecruiters", ""),
    "apply.workable.com": ("workable", ""),
}


def ats_identity(adapter, board, posting_id, region=""):
    if adapter not in ATS or not all(IDENTITY_PART.fullmatch(value) for value in (board, posting_id)):
        return ""
    namespace = f"{region.casefold()}/{board.casefold()}" if region else board.casefold()
    return f"{adapter}:{namespace}:{posting_id}"


def identity_from_url(url):
    try:
        parts = urlsplit(url)
        adapter, region = HOSTS.get(parts.hostname, ("", ""))
    except ValueError:
        return ""
    path = [part for part in parts.path.split("/") if part]
    if adapter in {"greenhouse", "workable"}:
        segment = "jobs" if adapter == "greenhouse" else "j"
        if len(path) != 3 or path[1] != segment:
            return ""
        return ats_identity(adapter, path[0], path[2], region)
    if adapter and (len(path) == 2 or (len(path) == 3 and path[2] in {"application", "apply"})):
        return ats_identity(adapter, *path[:2], region)
    return ""


def posting_identity(record):
    return record.get("_ats_identity") or identity_from_url(record.get("application_url") or "")


def normalize_words(value):
    return " ".join(re.findall(r"[\w+#]+", (value or "").casefold()))


def group_title(title):
    """Strip an unambiguous geographic or work-mode suffix."""
    chunks = re.split(r"\s[\u2013\u2014-]\s|\s+\((?=[^()]+$)", title or "")
    tail = chunks[-1].rstrip(")").strip()
    if len(chunks) > 1 and (country_code(tail) or WORLDWIDE.search(tail) or EU_SCOPE.fullmatch(tail)
                            or work_mode(tail) and re.fullmatch(r"(?:remote|hybrid|on[- ]site)", tail, re.IGNORECASE)):
        chunks.pop()
    return normalize_words(" ".join(chunks))


def variant_fields(record):
    description = record.get("_description") or ""
    mode, countries, scope, _ = employer_geography(record, description)
    sponsor, _ = availability(description[:16000], "visa", record.get("visa_sponsorship"))
    minimum, _ = overall_minimum(description)
    return {
        "work_mode": mode or "",
        "hiring_countries": tuple(countries),
        "remote_scope": "" if scope == "unknown" else scope,
        "requisition_id": normalize_words(record.get("requisition_id")),
        "employment_type": normalize_words(record.get("employment_type")),
        "sponsorship": "" if sponsor == "unknown" else sponsor,
        "minimum_years": record.get("minimum_relevant_years") or minimum,
    }


def conflicting_alias(current, previous):
    """Protect separate postings if an employer reuses an application URL."""
    own, other = posting_identity(current), posting_identity(previous)
    if own and other:
        if own == other:
            return False
        if own.split(":", 1)[0] == other.split(":", 1)[0]:
            return True
    if current.get("_adapter") == "alerts" or previous.get("_adapter") == "alerts":
        return False
    return any(value and other_value and value != other_value
               for value, other_value in zip(variant_fields(current).values(), variant_fields(previous).values()))


def distinct_id(record):
    key = posting_identity(record) or repr(sorted(variant_fields(record).items()))
    identity_data = f"{record['job_id']}:{key}"
    return "job_" + hashlib.sha256(identity_data.encode()).hexdigest()[:20]


def description_overlap(group):
    # The first 200 terms and five records are enough to add a supporting signal.
    terms = [set(normalize_words(job.get("_description")).split()[:200]) for job in group[:5]]
    if len(terms) < 2 or any(len(words) < 12 for words in terms):
        return False
    reference, *others = terms
    return all(len(reference & item) / len(reference | item) >= .75 for item in others)


def duplicate_groups(records):
    buckets = defaultdict(list)
    for record in records:
        employer = normalize_words(record.get("company"))
        title = group_title(record.get("title"))
        if employer and title and record.get("_adapter") != "alerts":
            buckets[employer, title].append(record)
    metadata = {}
    for key, group in buckets.items():
        if len(group) < 2:
            continue
        signatures = [variant_fields(record) for record in group]
        fields = [name for name in signatures[0] if len({row[name] for row in signatures if row[name]}) > 1]
        locations = {
            normalize_words(record.get("location")) for record in group
            if normalize_words(record.get("location")) not in {"", "not stated", "not stated verify", "unknown"}
        }
        if len(locations) > 1:
            fields.append("location")
        posting_ids = {key for record in group if (key := posting_identity(record))}
        if len(posting_ids) > 1:
            fields.append("ats_posting_id")
        signals = ["employer", "normalized_title"]
        if len(locations) == 1:
            signals.append("location")
        if description_overlap(sorted(group, key=lambda record: record["job_id"])):
            signals.append("description_overlap")
        group_id = "group_" + hashlib.sha256("\n".join(key).encode()).hexdigest()[:16]
        for record in group:
            metadata[record["job_id"]] = {
                "id": group_id, "size": len(group), "kind": "variants" if fields else "possible_duplicates",
                "signals": signals, "different_fields": fields,
            }
    return metadata
