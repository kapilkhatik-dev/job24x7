#!/usr/bin/env python3
"""Discover job listings from public feeds and privately supplied alerts."""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import html
from importlib.resources import files
import json
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import xml.etree.ElementTree as ET
import zipfile

from .alerts import PLATFORMS, collect_alerts
from .matching import match_listing, review_match, shortlist_match
from .profile import posting_hours

EXPORT_FIELDS = [
    "job_id", "company", "title", "location", "work_mode", "eligibility",
    "application_url", "first_found", "date_applied", "followup_due",
    "application_status", "followup_status", "last_seen", "job_family",
    "priority", "matched_skills", "relevance", "country_restrictions",
    "timezone_restrictions", "relocation", "visa_sponsorship", "source",
    "source_url", "published_date", "posted_at", "posted_basis", "platform", "last_checked", "notes",
    "date_evidence_url", "title_match", "experience_level", "experience_fit", "minimum_relevant_years", "experience_reason",
    "relevance_reason", "source_credit",
]
HUMAN_FIELDS = {"application_status", "followup_status", "date_applied", "followup_due", "notes"}
APPLICATION_STATUSES = ["New", "Shortlisted", "Applied", "Interviewing", "Offer", "Rejected", "Withdrawn", "Closed"]
FOLLOWUP_STATUSES = ["Not due", "Due", "Sent", "No response", "Not needed"]
UTC = timezone.utc
SKILL_PATTERNS = {
    "Python": r"\bpython\b", "SQL": r"\bsql\b", "FastAPI": r"\bfastapi\b",
    "Flask": r"\bflask\b", "PostgreSQL": r"\b(postgres|postgresql)\b",
    "Redis": r"\bredis\b", "Docker": r"\bdocker\b", "AWS": r"\b(aws|amazon web services)\b",
    "RAG": r"\b(rag|retrieval.augmented generation)\b", "LLM": r"\b(llms?|large language models?)\b",
    "LangChain": r"\blangchain\b", "LangGraph": r"\blanggraph\b",
    "MCP": r"\b(mcp|model context protocol)\b", "Scrapy": r"\bscrapy\b",
    "Playwright": r"\bplaywright\b", "Pandas": r"\bpandas\b",
    "Hugging Face": r"\bhugging\s?face\b",
}
TARGET = re.compile(r"\b(python|back.?end|software engineer|software developer|applied ai|ai engineer|ai platform|ai application|ai developer|ai software|ai/ml|ml engineer|ml platform|machine learning engineer|generative ai|llm|data engineer|agentic)\b", re.I)
NON_TARGET = re.compile(r"\b(intern(ship)?|sales|recruiter|marketing|account executive|ai trainer|data annotator|subject matter expert|aerodynamics|accountant|nurse)\b", re.I)
WORLDWIDE = re.compile(r"\b(worldwide|world.?wide|anywhere in the world|global remote|remote / global|remote global)\b", re.I)
COUNTRY_NAMES = {
    "india": "India", "in": "India", "us": "United States", "usa": "United States",
    "united states": "United States", "united states of america": "United States",
    "uk": "United Kingdom", "gb": "United Kingdom", "united kingdom": "United Kingdom",
    "de": "Germany", "germany": "Germany", "ca": "Canada", "canada": "Canada",
    "nl": "Netherlands", "netherlands": "Netherlands", "au": "Australia", "australia": "Australia",
}


class SourceError(Exception):
    """A failed source must never look like a healthy empty response."""


def now_utc():
    return datetime.now(UTC)


def iso_day(value=None):
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000 if value > 10**11 else value, UTC).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    text = str(value).strip()
    if not text:
        return ""
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return text[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", text) else ""


def iso_instant(value):
    """Preserve a timezone-aware instant. A date alone cannot prove freshness."""
    if isinstance(value, bool) or value is None:
        return ""
    try:
        if isinstance(value, (int, float)):
            parsed = datetime.fromtimestamp(value / 1000 if value > 10**11 else value, UTC)
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(UTC).isoformat() if parsed.utcoffset() is not None else ""
    except (ValueError, TypeError, OSError, OverflowError):
        return ""


def is_fresh(record, hours=24, now=None):
    if record.get("posted_basis") != "employer_first_published":
        return False
    instant = iso_instant(record.get("posted_at"))
    if not instant:
        return False
    now = now or now_utc()
    age_hours = (now - datetime.fromisoformat(instant)).total_seconds() / 3600
    return 0 <= age_hours < hours


def plain(value):
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def values_list(value):
    """Tolerate arrays, scalar strings/numbers and common API dictionary shapes."""
    if value is None or value == "":
        return []
    if isinstance(value, dict):
        for key in ("name", "label", "country", "code", "value", "offset", "utcOffset"):
            if key in value:
                return values_list(value[key])
        return [item for sub in value.values() for item in values_list(sub)]
    if isinstance(value, (list, tuple, set)):
        return [item for sub in value for item in values_list(sub)]
    if isinstance(value, str):
        return [part.strip() for part in re.split(r"[,;|]", value) if part.strip()]
    return [value]


def utc_offset(value):
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().upper().replace("UTC", "").replace("GMT", "")
    if text in ("Z", ""):
        return 0.0 if text == "Z" else None
    try:
        if ":" in text:
            hours, minutes = text.split(":", 1)
            sign = -1 if text.startswith("-") else 1
            return sign * (abs(float(hours)) + float(minutes) / 60)
        return float(text)
    except ValueError:
        return None


def offset_label(value):
    sign = "+" if value >= 0 else "-"
    minutes = round(abs(value) * 60)
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"


def location_countries(location):
    text = plain(location)
    matches = []
    for pattern, country in [
        (r"\bindia\b", "India"), (r"\b(united states(?: of america)?|usa|us)\b", "United States"),
        (r"\b(united kingdom|uk)\b", "United Kingdom"), (r"\bcanada\b", "Canada"),
        (r"\bgermany\b", "Germany"), (r"\bnetherlands\b", "Netherlands"),
        (r"\baustralia\b", "Australia"), (r"\bfrance\b", "France"),
        (r"\bsingapore\b", "Singapore"), (r"\bjapan\b", "Japan"),
    ]:
        if re.search(pattern, text, re.I):
            matches.append(country)
    return matches


def canonical_url(url):
    parts = urlsplit(str(url).strip())
    path = re.sub(r"/+$", "", parts.path)
    if "lever.co" in parts.netloc and path.endswith("/apply"):
        path = path[:-6]
    if "ashbyhq.com" in parts.netloc and path.endswith("/application"):
        path = path[:-12]
    query = sorted((key, value) for key, value in parse_qsl(parts.query) if not key.lower().startswith("utm_") and key.lower() not in {"source", "ref", "referrer", "sourceid"})
    return urlunsplit((parts.scheme.lower() or "https", parts.netloc.lower(), path, urlencode(query), ""))


def stable_id(application_url, source, source_id):
    identity = canonical_url(application_url) if application_url else f"{source}:{source_id}"
    return "job_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def evidence_flag(text, subject):
    """Only direct text evidence enables a Yes; negative evidence takes priority."""
    lowered = plain(text).lower()
    if subject == "visa":
        negative = r"(?:no|without|not available|unavailable)\s+(?:employment\s+|work\s+)?(?:visa\s+)?sponsorship|(?:cannot|can.t|unable to|will not|do not|does not|don.t|won.t)\s+(?:provide\s+|offer\s+)?(?:visa\s+)?sponsor|(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:not available|not provided|not offered|unavailable)|not\s+(?:provide|offer)\s+(?:any\s+)?(?:visa\s+)?sponsorship"
        positive = r"(?:visa|work permit)\s+(?:sponsorship|support|assistance)\s+(?:is\s+)?(?:available|provided|offered)|(?:provide|offer|provides|offers|providing)\s+(?:full\s+)?(?:support with visa|visa sponsorship|visa support|visa assistance)|(?:can|will|do)\s+sponsor\s+(?:a\s+|your\s+)?(?:work\s+)?visa|sponsor\s+(?:work\s+)?visas"
    else:
        negative = r"no\s+relocation|relocation\s+(?:assistance\s+|support\s+)?(?:is\s+)?(?:not available|not provided|not offered|unavailable)|(?:do not|does not|cannot|will not)\s+(?:provide|offer)\s+relocation"
        positive = r"relocation\s+(?:assistance|support|package|provided)|(?:provide|offer|provides|offers)\s+(?:comprehensive\s+)?relocation"
    if re.search(negative, lowered):
        return "No"
    return "Yes (listing text; verify)" if re.search(positive, lowered) else "Unknown"


def assess_eligibility(location, work_mode, countries=None, timezones=None, structured=False, country="India", offset=5.5):
    countries_raw = values_list(countries)
    country_values = [COUNTRY_NAMES.get(str(x).strip().lower(), plain(x)) for x in countries_raw]
    parsed_offsets = [utc_offset(x) for x in values_list(timezones)]
    parsed_offsets = list(dict.fromkeys(x for x in parsed_offsets if x is not None))
    country_text = "; ".join(country_values) if country_values else ("Worldwide (feed field)" if structured and countries is not None else "Not stated")
    tz_text = "; ".join(offset_label(x) for x in parsed_offsets) if parsed_offsets else ("Unrestricted (feed field)" if structured and timezones is not None else "Not stated")
    location_text = plain(location)
    if parsed_offsets and (offset is None or not any(abs(x - offset) < .01 for x in parsed_offsets)):
        eligibility = "Timezone restricted; review"
    elif country_values and not any(x.casefold() == country.casefold() for x in country_values):
        eligibility = "Location restricted; review relocation"
    elif any(x.casefold() == country.casefold() for x in country_values) or (country and re.search(r"\b" + re.escape(country) + r"\b", location_text, re.I)):
        eligibility = country + " location allowed; verify employer"
    elif (structured and countries is not None and not country_values) or WORLDWIDE.search(location_text):
        eligibility = "Worldwide signal; verify employer"
    else:
        eligibility = "Unknown; review employer"
    return country_text, tz_text, eligibility


def classify(title, description, eligibility):
    combined = plain(title) + " " + plain(description)
    matched = [skill for skill, pattern in SKILL_PATTERNS.items() if re.search(pattern, combined, re.I)]
    title_lower = title.lower()
    relevant = bool(TARGET.search(title)) and not bool(NON_TARGET.search(title))
    if re.search(r"\b(applied ai|ai engineer|ai platform|ai application|ai developer|ai software|ai/ml|generative ai|llm|agentic)\b", title_lower):
        family = "Applied AI"
    elif re.search(r"\b(ml engineer|machine learning engineer)\b", title_lower):
        family = "ML Engineering"
    elif re.search(r"\bdata engineer", title_lower):
        family = "Data Engineering"
    elif relevant:
        family = "Python/Backend"
    else:
        family = "Other"
    reasons = []
    if not relevant:
        priority = "Excluded"
        reasons.append("Title outside configured engineering families or non-target role")
    else:
        reasons.append("Target engineering title")
        if family == "Applied AI" and ("Python" in matched or any(x in matched for x in ("RAG", "LLM", "LangGraph", "MCP"))):
            priority = "High"
            reasons.append("Applied AI integration signals in the listing")
        elif family == "Python/Backend" and "Python" in matched:
            priority = "High"
            reasons.append("Python/back-end match")
        else:
            priority = "Medium"
            reasons.append("Review actual stack and responsibility requirements")
        if family == "ML Engineering" or re.search(r"\b(training models from scratch|train models from scratch|research scientist|phd required|ph\.d\.? required)\b", combined, re.I):
            priority = "Review"
            reasons.append("Check the employer's training and research requirements")
        if "restricted" in eligibility.lower() or eligibility.startswith("Unknown"):
            priority = "Review"
            reasons.append("Location, authorization or timezone needs employer review")
        if re.search(r"\b(staff|principal|director|head of|engineering manager)\b", title, re.I):
            priority = "Review"
            reasons.append("Check the seniority or management scope")
        if re.search(r"\b(junior|graduate|entry.level|lead)\b", title, re.I):
            priority = "Review"
            reasons.append("Junior/graduate or lead scope needs review against the candidate experience profile")
        senior_years = re.findall(r"\b(\d{1,2})\s*\+?\s*(?:years|yrs)\b", plain(description).lower())
        if any(int(x) >= 7 for x in senior_years):
            priority = "Review"
            reasons.append("Listing mentions 7+ years; verify required versus preferred experience")
    return family, priority, "; ".join(matched), "Relevant" if relevant else "Excluded", "; ".join(reasons)


def normalize(source, item, checked_at):
    adapter = source["adapter"]
    name = source["name"]
    countries = timezones = None
    structured = False
    timestamp_field, posted_basis = {
        "himalayas": ("pubDate", "feed_updated"),
        "remotive": ("publication_date", "source_reported"),
        "arbeitnow": ("created_at", "ats_created"),
        "greenhouse": ("first_published", "employer_first_published"),
        "lever": ("createdAt", "ats_created"),
        "workable": ("published_on", "source_published"),
        "smartrecruiters": ("releasedDate", "source_released"),
        "ashby": ("publishedAt", "last_published"),
    }.get(adapter, ("", "unknown"))
    posted_at = iso_instant(item.get(timestamp_field))
    if adapter == "alerts":
        application = source_url = item["url"]
        title, company = item.get("title") or "Review employer listing", ""
        location, work_mode, description, published = "Not stated", "Not stated", "", ""
        source_id = application
    elif adapter == "himalayas":
        title, company = item.get("title", ""), item.get("companyName", "")
        application = item.get("applicationLink", "")
        source_url = item.get("guid", "")
        countries, timezones = item.get("locationRestrictions"), item.get("timezoneRestrictions")
        structured = True
        location = "; ".join(str(x) for x in values_list(countries)) or ("Worldwide (feed field)" if countries is not None else "Not stated")
        work_mode = "Remote"
        description = item.get("description", item.get("excerpt", ""))
        published = iso_day(item.get("pubDate"))
        source_id = item.get("guid", application)
    elif adapter == "remotive":
        title, company = item.get("title", ""), item.get("company_name", "")
        application = source_url = item.get("url", "")
        location = item.get("candidate_required_location", "Not stated")
        work_mode, description = "Remote", item.get("description", "")
        published, source_id = iso_day(item.get("publication_date")), item.get("id", application)
        if not WORLDWIDE.search(str(location)):
            countries = [x for x in values_list(location) if str(x).lower() in COUNTRY_NAMES]
    elif adapter == "arbeitnow":
        title, company = item.get("title", ""), item.get("company_name", "")
        application = source_url = item.get("url", "")
        location = item.get("location", "Not stated")
        work_mode = "Remote" if item.get("remote") is True else "On-site/Hybrid; verify"
        description = item.get("description", "")
        published, source_id = iso_day(item.get("created_at")), item.get("slug", application)
    elif adapter == "greenhouse":
        title, company = item.get("title", ""), item.get("company_name", source.get("company", ""))
        application = source_url = item.get("absolute_url", "")
        location = item.get("location", {})
        location = location.get("name", "Not stated") if isinstance(location, dict) else location
        description = item.get("content", "")
        work_mode = infer_work_mode(location)
        published = iso_day(item.get("first_published"))
        source_id = str(item.get("id", application))
    elif adapter == "lever":
        title, company = item.get("text", ""), source.get("company", "")
        application, source_url = item.get("applyUrl", ""), item.get("hostedUrl", "")
        categories = item.get("categories", {}) or {}
        location = categories.get("location", "Not stated")
        description = plain(item.get("descriptionPlain", item.get("description", ""))) + " " + " ".join(plain(part.get("content", "")) for part in item.get("lists", []) if isinstance(part, dict))
        work_mode = item.get("workplaceType", "") or infer_work_mode(location)
        published, source_id = iso_day(item.get("createdAt")), item.get("id", application)
    elif adapter == "workable":
        if item.get("state") not in (None, "published"):
            return None
        title, company = item.get("title", ""), source.get("company", "")
        source_url = item.get("url") or item.get("shortlink") or ""
        application = item.get("application_url") or source_url
        location = ", ".join(plain(item.get(field)) for field in ("city", "country") if item.get(field)) or "Not stated"
        work_mode = "Remote" if item.get("telecommuting") is True else infer_work_mode(location)
        description = item.get("description", "")
        published, source_id = iso_day(item.get("published_on")), item.get("shortcode", application)
    elif adapter == "smartrecruiters":
        if item.get("visibility") not in (None, "PUBLIC"):
            return None
        title = item.get("name", "")
        company_data = item.get("company") or {}
        company = company_data.get("name") or source.get("company", "")
        slug, source_id = valid_slug(source["slug"]), valid_slug(str(item.get("id") or ""))
        application = source_url = f"https://jobs.smartrecruiters.com/{slug}/{source_id}"
        location_data = item.get("location") or {}
        location = (plain(location_data.get("fullLocation")) or
                    ", ".join(plain(location_data.get(field)) for field in ("city", "country") if location_data.get(field))
                    or "Not stated")
        work_mode = "Remote" if location_data.get("remote") is True else infer_work_mode(location)
        description, published = "", iso_day(item.get("releasedDate"))
    elif adapter == "ashby":
        if item.get("isListed") is False:
            return None
        title, company = item.get("title", ""), source.get("company", "")
        application, source_url = item.get("applyUrl", ""), item.get("jobUrl", "")
        locations = [item.get("location", "Not stated")]
        locations.extend(value.get("location", "") for value in item.get("secondaryLocations", []) or [] if isinstance(value, dict))
        location = "; ".join(dict.fromkeys(value for value in locations if value))
        description = item.get("descriptionPlain", item.get("descriptionHtml", ""))
        work_mode = "Remote" if item.get("isRemote") is True else item.get("workplaceType", "") or infer_work_mode(location)
        published = iso_day(item.get("publishedAt"))
        source_id = item.get("id", application)
    else:
        raise SourceError(f"Unsupported adapter {adapter}")
    application = str(application or source_url)
    if not title or not application.startswith(("https://", "http://")):
        raise SourceError("Listing missing required title or http(s) application URL")
    if not structured and not countries:
        countries = location_countries(location) or None
    country_text, tz_text, eligibility = assess_eligibility(
        location, work_mode, countries, timezones, structured,
        source.get("country_name", ""), source.get("timezone_offset"),
    )
    family, priority, skills, relevance, reason = classify(plain(title), description, eligibility)
    target_terms = source.get("role_terms", [])
    if target_terms and adapter != "alerts":
        matches = any(str(term).casefold() in plain(title).casefold() for term in target_terms)
        if not matches:
            relevance, priority, reason = "Excluded", "Excluded", "Title outside candidate targets"
        elif relevance == "Excluded" and not NON_TARGET.search(plain(title)):
            relevance, priority, reason = "Relevant", "Review", "Configured candidate target"
    excludes = source.get("exclude_terms", [])
    if any(str(term).casefold() in plain(title).casefold() for term in excludes):
        relevance, priority, reason = "Excluded", "Excluded", "Title matches the candidate exclusions"
    if adapter == "alerts":
        relevance, priority, reason = "Needs review", "Review", "Alert link; verify the employer listing and posting time"
    listing_text = plain(title) + " " + plain(description)
    record = {
        "job_id": stable_id(application, name, source_id), "company": plain(company),
        "title": plain(title), "location": plain(location), "work_mode": plain(work_mode),
        "eligibility": eligibility, "application_url": application, "first_found": "",
        "date_applied": "", "followup_due": "", "application_status": "New",
        "followup_status": "Not due", "last_seen": iso_day(checked_at), "job_family": family,
        "priority": priority, "matched_skills": skills, "relevance": relevance,
        "country_restrictions": country_text, "timezone_restrictions": tz_text,
        "relocation": evidence_flag(listing_text, "relocation"),
        "visa_sponsorship": evidence_flag(listing_text, "visa"), "source": name,
        "source_url": str(source_url), "published_date": published, "posted_at": posted_at,
        "posted_basis": posted_basis if posted_at else "unknown",
        "platform": source.get("platform", adapter),
        "last_observed_at": iso_instant(checked_at),
        "last_checked": iso_day(checked_at), "notes": "", "relevance_reason": reason,
        "source_credit": source.get("credit", name),
        "_description": plain(description), "_source_id": str(source_id), "_adapter": adapter,
        "_attributions": [{"source": name, "source_url": str(source_url), "application_url": application, "credit": source.get("credit", name)}],
    }
    if adapter == "greenhouse" and posted_at and source.get("slug") and str(source_id).isdigit():
        slug = valid_slug(source["slug"])
        record["date_evidence_url"] = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{source_id}"
    record["_expiry_date"] = iso_day(item.get("expiryDate")) if adapter == "himalayas" else ""
    return record


def infer_work_mode(location):
    location = plain(location)
    if re.search(r"\b(remote|home.based|worldwide)\b", location, re.I):
        return "Remote"
    return "Hybrid" if re.search(r"\bhybrid\b", location, re.I) else "Not stated; verify"


def open_database(path):
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE IF NOT EXISTS opportunities (job_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    connection.execute("CREATE TABLE IF NOT EXISTS url_aliases (url TEXT PRIMARY KEY, job_id TEXT NOT NULL)")
    for identity, payload in connection.execute("SELECT job_id,payload FROM opportunities").fetchall():
        record = json.loads(payload)
        for url in record_aliases(record):
            connection.execute("INSERT OR IGNORE INTO url_aliases(url,job_id) VALUES (?,?)", (url, identity))
    return connection


def record_aliases(record):
    urls = [record.get("application_url", "")]
    for attribution in record.get("_attributions", []):
        urls.extend([attribution.get("application_url", ""), attribution.get("source_url", "")])
    return list(dict.fromkeys(canonical_url(url) for url in urls if url.startswith(("https://", "http://"))))


def upsert_record(connection, incoming, discovered_on):
    record = dict(incoming)
    for alias in record_aliases(record):
        known = connection.execute("SELECT job_id FROM url_aliases WHERE url=?", (alias,)).fetchone()
        if known:
            record["job_id"] = known[0]
            break
    previous = connection.execute("SELECT payload FROM opportunities WHERE job_id=?", (record["job_id"],)).fetchone()
    if previous:
        old = json.loads(previous[0])
        if record.get("_adapter") == "alerts" and old.get("_adapter") not in (None, "alerts"):
            record = {**old, "_attributions": record["_attributions"]}
        if old.get("posted_basis") == "employer_first_published":
            if record.get("posted_basis") != "employer_first_published" or old.get("posted_verified_url"):
                for key in ("posted_at", "posted_basis", "published_date", "posted_verified_url", "date_evidence_url"):
                    if key in old:
                        record[key] = old[key]
        record["first_found"] = old["first_found"]
        for key in HUMAN_FIELDS:
            record[key] = old.get(key, record.get(key, ""))
        record["last_seen"] = max(old.get("last_seen", ""), record.get("last_seen", ""))
        attributions = {entry["source_url"]: entry for entry in old.get("_attributions", []) + record.get("_attributions", [])}
        record["_attributions"] = list(attributions.values())
        record["source"] = "; ".join(dict.fromkeys(entry["source"] for entry in attributions.values()))
        record["source_url"] = "; ".join(attributions)
        record["source_credit"] = "; ".join(dict.fromkeys(entry.get("credit", entry["source"]) for entry in attributions.values()))
    else:
        record["first_found"] = iso_day(discovered_on)
    connection.execute("INSERT OR REPLACE INTO opportunities(job_id,payload) VALUES (?,?)", (record["job_id"], json.dumps(record, ensure_ascii=False)))
    for alias in record_aliases(record):
        connection.execute("INSERT OR IGNORE INTO url_aliases(url,job_id) VALUES (?,?)", (alias, record["job_id"]))
    return record


def import_manual_statuses(connection, rows):
    imported = 0
    for row in rows:
        found = connection.execute("SELECT payload FROM opportunities WHERE job_id=?", (row.get("job_id"),)).fetchone()
        if not found:
            continue
        record = json.loads(found[0])
        for key in HUMAN_FIELDS:
            if key in row:
                record[key] = str(row[key] or "")
        record["application_status"] = record["application_status"] or "New"
        record["followup_status"] = record["followup_status"] or "Not due"
        connection.execute("UPDATE opportunities SET payload=? WHERE job_id=?", (json.dumps(record, ensure_ascii=False), record["job_id"]))
        imported += 1
    return imported


def import_seeds(connection, path):
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    seeds = document.get("jobs", []) if isinstance(document, dict) else document
    count = 0
    for seed in seeds:
        application = seed.get("application_url", "")
        if not application.startswith(("https://", "http://")):
            continue
        identity = stable_id(application, seed.get("source", "Reviewed employer listing"), seed.get("source_job_id", ""))
        for url in (application, seed.get("source_url", "")):
            if not url:
                continue
            alias = connection.execute("SELECT job_id FROM url_aliases WHERE url=?", (canonical_url(url),)).fetchone()
            if alias:
                identity = alias[0]
                break
        previous = connection.execute("SELECT payload FROM opportunities WHERE job_id=?", (identity,)).fetchone()
        existing = json.loads(previous[0]) if previous else {}
        family, priority, skills, relevance, reason = classify(seed["job_title"], seed.get("skills_match", ""), seed.get("geographic_eligibility", "Unknown; review employer"))
        editorial_priority = seed.get("fit_priority", "")
        if relevance == "Excluded":
            priority = "Excluded"
        elif editorial_priority.lower().startswith("stretch") or "gap" in editorial_priority.lower():
            priority = "Review"
        elif "relocation" in editorial_priority.lower():
            priority = "Review"
        elif editorial_priority.lower().startswith("good match"):
            priority = "High"
        visa_text = seed.get("visa_sponsorship", "")
        visa = "Yes (employer text; verify)" if visa_text.startswith("Yes") else "No (US sponsorship; outside-US EOR may apply)" if "not available" in visa_text.lower() else "Unknown"
        relocation_text = seed.get("relocation_support", "")
        relocation = "Yes (employer text; verify)" if relocation_text.startswith("Yes") else "No" if relocation_text.startswith("No") else "Unknown"
        seed_note = "Reviewed " + seed.get("date_verified", document.get("verified_on", "") if isinstance(document, dict) else "") + ". " + seed.get("gaps_or_checks", "") + " " + seed.get("notes", "") + " Evidence: " + seed.get("eligibility_evidence", "")
        source_url = seed.get("source_url", application)
        incoming = {
            **{key: "" for key in EXPORT_FIELDS}, **existing,
            "job_id": identity, "company": seed["company_name"], "title": seed["job_title"],
            "location": seed.get("location", "Not stated"), "work_mode": seed.get("work_mode", "Not stated; verify"),
            "eligibility": seed.get("geographic_eligibility", "Unknown; review employer"),
            "application_url": application, "application_status": "New", "followup_status": "Not due",
            "first_found": seed.get("date_found", ""), "last_seen": seed.get("date_verified", ""),
            "job_family": family, "priority": priority, "matched_skills": skills,
            "relevance": relevance, "country_restrictions": seed.get("geographic_eligibility", "Not stated"),
            "timezone_restrictions": "10:00-14:00 US Eastern core hours; verify DST overlap" if seed.get("company_name") == "Enveritas" else existing.get("timezone_restrictions", "Not stated"),
            "relocation": relocation, "visa_sponsorship": visa,
            "source": seed.get("source", "Reviewed employer listing"), "source_url": source_url,
            "published_date": seed.get("date_posted", "") or existing.get("published_date", ""),
            "last_checked": max(seed.get("date_verified", ""), existing.get("last_checked", "")), "notes": existing.get("notes", "") or seed_note.strip(),
            "relevance_reason": "Manually researched example: " + editorial_priority + "; " + seed.get("gaps_or_checks", ""),
            "source_credit": seed.get("source", "Reviewed employer listing"),
            "_seed_evidence": seed, "_description": existing.get("_description", ""),
            "_attributions": [{"source": seed.get("source", "Reviewed employer listing"), "source_url": source_url, "application_url": application, "credit": seed.get("source", "Reviewed employer listing")}],
        }
        saved = upsert_record(connection, incoming, seed.get("date_found") or now_utc().date().isoformat())
        if not saved.get("notes"):
            saved["notes"] = seed_note.strip()
            connection.execute("UPDATE opportunities SET payload=? WHERE job_id=?", (json.dumps(saved, ensure_ascii=False), saved["job_id"]))
        count += 1
    return count


def workbook_rows(path):
    """Read saved OOXML values only. Does not launch Excel or execute formulas."""
    if Path(path).suffix.lower() == ".csv":
        with Path(path).open(encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    with zipfile.ZipFile(path) as archive:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {item.attrib["Id"]: item.attrib["Target"] for item in relationships}
        selected = next((sheet for sheet in workbook.findall("s:sheets/s:sheet", ns) if sheet.attrib["name"].lower() in {"opportunities", "applications"}), None)
        if selected is None:
            raise ValueError("Tracker needs an Opportunities or Applications worksheet")
        target = targets[selected.attrib[rel_ns]]
        sheet_path = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(item.itertext()) for item in shared_root.findall("s:si", ns)]
        rows = []
        for row in ET.fromstring(archive.read(sheet_path)).findall("s:sheetData/s:row", ns):
            cells = {}
            for cell in row.findall("s:c", ns):
                column = re.sub(r"\d", "", cell.attrib.get("r", ""))
                value_node = cell.find("s:v", ns)
                value = value_node.text if value_node is not None else ""
                if cell.attrib.get("t") == "s":
                    value = shared[int(value)] if value else ""
                elif cell.attrib.get("t") == "inlineStr":
                    inline = cell.find("s:is", ns)
                    value = "".join(inline.itertext()) if inline is not None else ""
                cells[column] = value or ""
            rows.append(cells)
        headers = None
        result = []
        aliases = {re.sub(r"[^a-z0-9]", "", key): key for key in EXPORT_FIELDS}
        aliases.update({"id": "job_id", "datefound": "first_found", "applicationdate": "date_applied", "followupdate": "followup_due"})
        workbook_props = workbook.find("s:workbookPr", ns)
        epoch = datetime(1904, 1, 1) if workbook_props is not None and workbook_props.attrib.get("date1904") in {"1", "true"} else datetime(1899, 12, 30)
        for cells in rows:
            mapped = {column: aliases.get(re.sub(r"[^a-z0-9]", "", value.lower())) for column, value in cells.items()}
            if "job_id" in mapped.values() and ("company" in mapped.values() or "title" in mapped.values()):
                headers = mapped
                continue
            if headers is None:
                continue
            data = {headers[col]: value for col, value in cells.items() if headers.get(col)}
            if not data.get("job_id", "").startswith("job_"):
                continue
            for key in ("date_applied", "followup_due"):
                if data.get(key) and re.fullmatch(r"\d+(\.\d+)?", str(data[key])):
                    data[key] = (epoch + timedelta(days=float(data[key]))).date().isoformat()
            # Present but blank editable fields deliberately clear a previous input.
            for key in HUMAN_FIELDS:
                if key in headers.values():
                    data.setdefault(key, "")
            result.append(data)
        if headers is None:
            raise ValueError("Tracker header containing Job ID and Company/Title was not found")
        return result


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
                saved = json.loads(path.read_text(encoding="utf-8"))
                fetched_at = datetime.fromisoformat(saved["fetched_at"])
                if now_utc() - fetched_at < self.ttl:
                    return saved["data"], "cached", saved["fetched_at"], "Source cache"
            except (ValueError, KeyError, TypeError):
                saved = None
        failure = ""
        for attempt in range(2):
            try:
                request = Request(url, headers={"User-Agent": "PersonalCareerDiscovery/1.0 (low-volume public API reader)", "Accept": "application/json"})
                with urlopen(request, timeout=self.timeout) as response:
                    data = json.load(response)
                timestamp = now_utc().isoformat()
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
            except (URLError, TimeoutError, OSError, ValueError) as error:
                failure = f"{type(error).__name__}: {error}"
                break
        if saved:
            return saved["data"], "stale-cache", saved["fetched_at"], failure
        raise SourceError(failure or "Unknown request failure")


def load_source_config(path):
    config = json.loads(path.read_text(encoding="utf-8-sig"))
    if config.get("include_default_boards", True):
        boards = json.loads(files("job24x7").joinpath("employer_boards.json").read_text(encoding="utf-8"))
        existing = {(source["adapter"], source.get("slug")) for source in config["sources"]}
        config["sources"].extend(
            board for board in boards if (board["adapter"], board["slug"]) not in existing
        )
    return config


def endpoint_urls(source):
    """Only documented fixed endpoints; no arbitrary next-link following."""
    adapter = source["adapter"]
    if adapter == "himalayas":
        for query in source.get("queries", ["python"]):
            for page in range(1, min(int(source.get("max_pages", 1)), 3) + 1):
                params = {"q": query, "sort": "recent", "page": page}
                if source.get("country_code"):
                    params["country"] = source["country_code"]
                yield "https://himalayas.app/jobs/api/search?" + urlencode(params)
    elif adapter == "remotive":
        yield "https://remotive.com/api/remote-jobs?category=software-dev"
    elif adapter == "arbeitnow":
        domain = "www.arbeitnow.co.uk" if source.get("country") == "UK" else "www.arbeitnow.com"
        for page in range(1, min(int(source.get("max_pages", 1)), 3) + 1):
            yield f"https://{domain}/api/job-board-api?page={page}"
    elif adapter == "greenhouse":
        slug = valid_slug(source["slug"])
        content = "?content=true" if source.get("include_content", True) else ""
        yield f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs{content}"
    elif adapter == "lever":
        slug = valid_slug(source["slug"])
        domain = "api.eu.lever.co" if source.get("region") == "EU" else "api.lever.co"
        yield f"https://{domain}/v0/postings/{slug}?mode=json"
    elif adapter == "workable":
        slug = valid_slug(source["slug"])
        yield f"https://www.workable.com/api/accounts/{slug}?details=true"
    elif adapter == "smartrecruiters":
        slug = valid_slug(source["slug"])
        page_size = 50
        for page in range(min(max(int(source.get("max_pages", 1)), 1), 3)):
            query = urlencode({"limit": page_size, "offset": page * page_size})
            yield f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?{query}"
    elif adapter == "ashby":
        slug = valid_slug(source["slug"])
        yield f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    else:
        raise SourceError(f"Unknown adapter {adapter}")


def valid_slug(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise SourceError("ATS slug must contain letters, numbers, underscore or hyphen")
    return value


def extract_items(adapter, data):
    if adapter == "lever":
        if not isinstance(data, list):
            raise SourceError("Expected Lever JSON list")
        return data
    key = {"arbeitnow": "data", "smartrecruiters": "content"}.get(adapter, "jobs")
    if not isinstance(data, dict) or key not in data or not isinstance(data[key], list):
        raise SourceError(f"Expected JSON object with {key} list; source/schema failure")
    return data[key]


def csv_safe(value):
    text = str(value if value is not None else "")
    return "'" + text if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@")) else text


def export_records(output_dir, stem, records):
    output_dir = Path(output_dir)
    public_rows = [{key: row.get(key, "") for key in EXPORT_FIELDS} for row in records]
    (output_dir / f"{stem}.json").write_text(json.dumps(public_rows, indent=2, ensure_ascii=False), encoding="utf-8")
    with (output_dir / f"{stem}.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=EXPORT_FIELDS)
        writer.writeheader()
        writer.writerows({key: csv_safe(value) for key, value in row.items()} for row in public_rows)


def offline_sources():
    return [({"name": "OFFLINE example", "adapter": "himalayas", "credit": "Synthetic offline test data; not actual vacancies"}, [
        {"title": "Python Backend Engineer", "companyName": "Example Company", "guid": "https://example.invalid/jobs/python", "applicationLink": "https://example.invalid/jobs/python?utm_source=demo", "locationRestrictions": [], "timezoneRestrictions": [5.5], "description": "Python FastAPI PostgreSQL Docker. Visa sponsorship is not available."},
        {"title": "Machine Learning Engineer", "companyName": "Example ML Company", "guid": "https://example.invalid/jobs/ml", "applicationLink": "https://example.invalid/jobs/ml", "locationRestrictions": ["United States"], "timezoneRestrictions": [-5], "description": "Python and model training from scratch. No relocation support."},
        {"title": "Sales Executive", "companyName": "Example Sales", "guid": "https://example.invalid/jobs/sales", "applicationLink": "https://example.invalid/jobs/sales", "locationRestrictions": [], "timezoneRestrictions": [], "description": "Sell Python training products."},
    ])]


def collect(config, output_dir, offline=False, tracker_path=None, seed_jobs=None, inbox=None, include_mail=True):
    """Fetch configured sources and preserve the provenance of publication dates."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    marker = output_dir / ".offline-data"
    if offline:
        if (output_dir / "state.sqlite3").exists() and not marker.exists():
            raise ValueError("Offline mode refuses to overwrite an existing live state directory")
        marker.write_text("Synthetic data only", encoding="utf-8")
    elif marker.exists():
        raise ValueError("Live mode refuses an offline-data directory; choose another --output-dir")
    database = open_database(output_dir / "state.sqlite3")
    imported_rows = workbook_rows(tracker_path) if tracker_path else []
    imported_before = import_manual_statuses(database, imported_rows)
    health = []
    discovered_on = now_utc().date().isoformat()
    seen_ids = set()
    total_items = 0
    if offline:
        for source, items in offline_sources():
            for item in items:
                record = normalize(source, item, now_utc().isoformat())
                if record:
                    saved = upsert_record(database, record, discovered_on)
                    seen_ids.add(saved["job_id"])
            total_items += len(items)
            health.append({"source": source["name"], "status": "offline", "fetched": len(items), "normalized": len(items), "error": ""})
    else:
        fetcher = Fetcher(output_dir / "cache", config.get("cache_hours", 24), config.get("request_timeout_seconds", 25))
        alert_rows, alert_status = ({}, {"local_alerts": "not-configured", "imap": "disabled"})
        sources = list(config["sources"])
        if any(source["adapter"] == "alerts" and source.get("enabled", True) for source in sources):
            alert_rows, alert_status = collect_alerts(inbox or output_dir / "inbox", include_mail)
            alert_platforms = {source.get("platform") for source in sources if source["adapter"] == "alerts"}
            for platform in sorted(set(alert_rows) - alert_platforms):
                if alert_rows[platform] and any(source.get("platform") == platform and source.get("enabled", True) for source in sources):
                    sources.insert(0, {"name": PLATFORMS[platform], "adapter": "alerts", "platform": platform})
        for configured in sources:
            source = {**{key: config[key] for key in ("country_name", "country_code", "timezone_offset", "role_terms", "exclude_terms") if key in config}, **configured}
            if not source.get("enabled", True):
                continue
            source_health = {"source": source["name"], "status": "pending", "fetched": 0, "normalized": 0, "requests": [], "error": ""}
            try:
                if source["adapter"] == "alerts":
                    items = alert_rows.get(source["platform"], [])
                    for item in items:
                        saved = upsert_record(database, normalize(source, item, now_utc().isoformat()), discovered_on)
                        seen_ids.add(saved["job_id"])
                    total_items += len(items)
                    source_health.update(status="imported" if items else "no-alerts",
                                         fetched=len(items), normalized=len(items), delivery=alert_status)
                    health.append(source_health)
                    database.commit()
                    continue
                urls = list(endpoint_urls(source))
                for url in urls:
                    try:
                        data, mode, timestamp, warning = fetcher.get(url)
                        items = extract_items(source["adapter"], data)
                        source_health["requests"].append({"url": url, "mode": mode, "fetched_at": timestamp, "rows": len(items), "warning": warning})
                        total_items += len(items)
                        source_health["fetched"] += len(items)
                        for item in items:
                            try:
                                record = normalize(source, item, timestamp)
                                if record:
                                    saved = upsert_record(database, record, discovered_on)
                                    seen_ids.add(saved["job_id"])
                                    source_health["normalized"] += 1
                            except (SourceError, TypeError, AttributeError, ValueError) as error:
                                source_health.setdefault("row_errors", []).append(str(error))
                        # Search pagination is bounded, with empty pages recorded. Other queries
                        # still run; a healthy empty page is never called a request failure.
                        if mode == "live":
                            time.sleep(min(float(config.get("request_spacing_seconds", 1)), 5))
                    except (SourceError, OSError, ValueError, TypeError) as error:
                        source_health["error"] = str(error)
                        source_health["requests"].append({"url": url, "mode": "error", "error": str(error)})
                        break
                modes = [item["mode"] for item in source_health["requests"]]
                source_health["status"] = ("partial-error" if source_health["fetched"] else "error") if source_health["error"] else ("stale-cache" if "stale-cache" in modes else "success-empty" if not source_health["fetched"] else "cached" if modes and all(x == "cached" for x in modes) else "success")
                if source_health.get("row_errors") and source_health["status"] in {"success", "cached"}:
                    source_health["status"] = "partial-row-error"
            except (SourceError, KeyError, ValueError) as error:
                source_health["status"], source_health["error"] = "error", str(error)
            health.append(source_health)
            database.commit()
    seeded = import_seeds(database, seed_jobs) if seed_jobs and not offline else 0
    imported_after = import_manual_statuses(database, imported_rows)
    database.commit()
    rows = [json.loads(row[0]) for row in database.execute("SELECT payload FROM opportunities")]
    targets = config.get("candidate_targets", {})
    hours = posting_hours(targets.get("freshness_hours", config.get("freshness_hours")))
    now = now_utc()
    rows = [match_listing(record, targets) for record in rows]
    for record in rows:
        if record.get("_expiry_date") and record["_expiry_date"] < discovered_on:
            record["relevance"] = "Excluded"
            record["priority"] = "Excluded"
            record["relevance_reason"] = "Listing expired per source; historical tracking only"
    rank = {"High": 0, "Medium": 1, "Review": 2, "Excluded": 3}
    rows.sort(key=lambda row: (rank.get(row.get("priority"), 9), row.get("company", ""), row.get("title", "")))
    export_records(output_dir, "all-discoveries", rows)
    export_records(output_dir, "discovery", [row for row in rows if row["relevance"] == "Relevant" and row["priority"] != "Excluded"])
    export_records(output_dir, "excluded", [row for row in rows if row["priority"] == "Excluded"])
    export_records(output_dir, "fresh", [row for row in rows if shortlist_match(row) and is_fresh(row, hours, now)])
    export_records(output_dir, "unverified", [row for row in rows if review_match(row, is_fresh(row, hours, now))])
    summary = {"run_at": now_utc().isoformat(), "mode": "offline" if offline else "live/cache", "fetched_rows_this_run": total_items, "unique_seen_this_run": len(seen_ids), "total_stored": len(rows), "relevant": sum(row["relevance"] == "Relevant" for row in rows), "excluded": sum(row["relevance"] == "Excluded" for row in rows), "tracker_rows_imported": max(imported_before, imported_after), "reviewed_seed_rows": seeded, "sources": health, "limits": "Stored records are not individually revalidated as open. last_seen is last successful source observation, not proof of an active vacancy. Recheck the employer before applying."}
    (output_dir / "source-health.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    database.close()
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("sources.json"))
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--offline", action="store_true", help="Synthetic examples in a separate offline-preview directory")
    parser.add_argument("--import-tracker", type=Path, help="Read existing XLSX Opportunities/Applications human status fields")
    parser.add_argument("--seed-jobs", type=Path, help="Import manually verified research examples, without replacing human statuses")
    args = parser.parse_args(argv)
    home = Path(os.environ.get("JOB24X7_HOME", Path.home() / ".job24x7")).expanduser()
    output_dir = args.output_dir or home / ("offline-preview" if args.offline else "discovery")
    try:
        config = load_source_config(args.config)
        seed_jobs = args.seed_jobs or (args.config.resolve().parent / config["seed_jobs"] if config.get("seed_jobs") else None)
        summary = collect(config, output_dir, args.offline, args.import_tracker, seed_jobs, inbox=home / "inbox")
        print(json.dumps({key: value for key, value in summary.items() if key != "sources"}, indent=2))
        for source in summary["sources"]:
            print(f"{source['source']}: {source['status']}; rows={source['fetched']}; {source.get('error', '')}")
        return 2 if any(item["status"] in {"error", "partial-error", "stale-cache", "partial-row-error"} for item in summary["sources"]) else 0
    except (OSError, ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile, ET.ParseError) as error:
        print(f"Discovery failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
