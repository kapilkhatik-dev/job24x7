"""Coordinate discovery, form preparation, and receipt-backed tracker updates."""

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from .approval import check_signature
from .collect_jobs import (
    canonical_url,
    collect,
    find_posting_id,
    is_fresh,
    iso_instant,
    load_source_config,
    normalize,
    now_utc,
    stable_id,
    valid_slug,
)
from .duplicates import duplicate_groups
from .google_tracker import TrackerError
from .matching import (
    discovery_targets,
    match_listing,
    review_match,
    shortlist_match,
    title_words,
    visible_for_discovery,
)
from .profile import (
    CAREER_LEVELS,
    JOB_LEVELS,
    PROFILE_FIELDS,
    WorkflowError,
    document_path,
    experience_years,
    https_url,
    merge_candidate_profile,
    posting_hours,
    prepare_answers,
    read_json,
)
from .publication import (
    clear_original_evidence,
    greenhouse_evidence_url,
    has_original_evidence,
)
from .semantic import (
    DEFAULT_BATCH_SIZE,
    MAX_BATCH_SIZE,
    cv_duties,
    ranking_key,
    semantic_candidate,
    validate_assessment,
)
from .source_http import SourceError, greenhouse_posting
from .tracker import PENDING, destination

STATUS = {
    "awaiting response": 0, "acknowledged": 1, "interview": 2, "offer": 3,
    "rejected": 4, "withdrawn": 4, "accepted": 4,
}
PROOF_KINDS = {"confirmation_page", "confirmation_email", "authorized_api_receipt"}
PRIVATE_TABLES = {
    "reviews": "job_id TEXT PRIMARY KEY, data TEXT NOT NULL",
    "attempts": "job_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL, data TEXT NOT NULL, receipt TEXT",
    "approvals": "approval_id TEXT PRIMARY KEY, request TEXT NOT NULL, consumed INTEGER NOT NULL DEFAULT 0",
    "outbox": "event_id TEXT PRIMARY KEY, payload TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0",
}


def private_home():
    return Path(os.environ.get("JOB24X7_HOME", Path.home() / ".job24x7")).expanduser().resolve()


def timestamp(value):
    result = iso_instant(value)
    if not result:
        raise WorkflowError("Use an ISO date and time with its timezone.")
    return datetime.fromisoformat(result)


def short_text(value, label, limit=300):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise WorkflowError(f"Provide {label} in 1 to {limit} characters.")
    return " ".join(value.split())


def merge_observation(discovered, observed):
    # Old reviews could claim an original timestamp without provider provenance.
    if has_original_evidence(observed):
        return observed
    if discovered and has_original_evidence(discovered) and (
        canonical_url(discovered["application_url"]) == canonical_url(observed["application_url"])
    ):
        # Keep the API identity and timestamp. A reviewer can still flag a closure.
        overrides = ("open", "verified_at", "verification_evidence", "reported_posted_at",
                     "verified_level", "minimum_relevant_years", "location")
        return {**discovered, **{key: observed[key] for key in overrides if key in observed}}
    clear_original_evidence(observed)
    return observed


class Workflow:
    def __init__(self, home=None):
        self.home = Path(home).resolve() if home is not None else private_home()
        self.reviewer_public_key = os.environ.get("JOB24X7_REVIEWER_PUBLIC_KEY")
        self.config_file = self.home / "settings.json"
        self.profile_file = self.home / "profile.json"
        self.sources_file = self.home / "sources.json"

    def init(self, tracker=None):
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.home / "inbox").mkdir(mode=0o700, exist_ok=True)
        for path, resource in ((self.profile_file, "profile.example.json"), (self.sources_file, "sources.json")):
            if not path.exists():
                self.create_config(path, files("job24x7").joinpath(resource).read_text(encoding="utf-8"))
        if self.config_file.exists():
            existing = read_json(self.config_file)["tracker"]
            if tracker is not None and tracker != existing:
                raise WorkflowError("This profile already has a tracker. Use a new JOB24X7_HOME for another tracker.")
        else:
            selected = tracker or {"kind": "excel", "path": "Applications.xlsx", "tab": "Applications"}
            if selected["kind"] == "excel":
                destination(self.home, selected).ensure(create=tracker is None)
            self.create_config(self.config_file, json.dumps({"tracker": selected}, indent=2) + "\n")
        settings = self.settings()["tracker"]
        return {"profile": str(self.profile_file), "sources": str(self.sources_file), "tracker": settings}

    @staticmethod
    def create_config(path, content):
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(content)
        except FileExistsError:
            pass

    def settings(self):
        if not self.config_file.is_file():
            raise WorkflowError("Run job24x7 init before using this profile.")
        return read_json(self.config_file)

    def profile(self):
        self.settings()
        data = read_json(self.profile_file)
        if not isinstance(data, dict) or data.get("schema_version") != 1:
            raise WorkflowError("Use the version 1 Job24x7 candidate profile template.")
        return data

    def profile_status(self):
        if not self.config_file.is_file():
            return {"initialized": False, "profile_path": str(self.profile_file)}
        profile = self.profile()
        targets = discovery_targets(profile)
        resume = document_path(profile.get("documents", {}).get("resume"), self.home)
        choices = {
            "titles": targets.get("titles") or [],
            "related_titles": targets.get("related_titles"),
            "suggested_related_titles": targets["suggested_titles"],
            "exclude_titles": targets.get("exclude_titles") or [],
            "location_countries": targets.get("location_countries") or [],
            "career_stage": targets.get("career_stage"),
            "levels": targets.get("levels") or list(CAREER_LEVELS.get(targets.get("career_stage"), ())),
            "relevant_experience_years": targets.get("relevant_experience_years"),
            "freshness_hours": targets.get("freshness_hours"),
            "work_modes": {key: profile.get("preferences", {}).get(key) for key in ("remote", "hybrid", "on_site")},
        }
        missing = []
        if resume is None:
            missing.append("documents.resume")
        for field in ("titles", "career_stage", "freshness_hours"):
            if not choices[field]:
                missing.append(f"targets.{field}")
        known = [
            f"{section}.{field}" for section, fields in PROFILE_FIELDS.items()
            for field, value in profile.get(section, {}).items()
            if field in fields and value is not None and value not in ("", [], {})
        ]
        known.extend(
            f"work_authorization.{code}.{key}"
            for code, facts in targets["eligibility_context"]["authorizations"].items()
            for key, value in facts.items() if type(value) is bool
        )
        return {
            "initialized": True, "profile_path": str(self.profile_file),
            "resume_path": str(resume) if resume else None,
            "search_setup_complete": not missing, "missing_setup_fields": missing,
            "known_fields": sorted(known),
            "skills": profile.get("employment", {}).get("skills") or [],
            "search": choices,
            "effective_posting_hours": posting_hours(choices["freshness_hours"]),
        }

    def save_profile(self, patch, confirmed):
        if confirmed is not True:
            raise WorkflowError("Confirm the résumé facts and search choices with the candidate before saving.")
        with self.private_db(write=True):
            profile = merge_candidate_profile(self.profile(), patch, self.home)
            with NamedTemporaryFile(dir=self.home, delete=False) as stream:
                temporary = Path(stream.name)
            try:
                temporary.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                temporary.replace(self.profile_file)
            finally:
                temporary.unlink(missing_ok=True)
        return self.profile_status()

    @contextmanager
    def private_db(self, write=False):
        self.settings()
        path = self.home / "applications.sqlite3"
        if write:
            target = path.as_uri() + "?mode=rwc"
        else:
            target = path.as_uri() + "?mode=ro" if path.is_file() else ":memory:"
        with closing(sqlite3.connect(target, uri=True, timeout=20)) as connection:
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                    for table, columns in PRIVATE_TABLES.items():
                        connection.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
                else:
                    # An uninitialized or older database has empty state for any missing tables.
                    connection.execute("PRAGMA temp_store=MEMORY")
                    existing = {name for (name,) in connection.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")}
                    for table, columns in PRIVATE_TABLES.items():
                        if table not in existing:
                            connection.execute(f"CREATE TEMP TABLE {table} ({columns})")
                    connection.execute("PRAGMA query_only=ON")
                yield connection

    def discovery_db(self):
        path = self.home / "discovery" / "state.sqlite3"
        return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) if path.is_file() else None

    def fetch(self, include_mail=True, targets=None):
        profile = self.profile()
        config = load_source_config(self.sources_file)
        if targets is None:
            targets = discovery_targets(profile)
        config["candidate_targets"] = targets
        config["candidate_skills"] = profile.get("employment", {}).get("skills") or []
        if targets.get("titles") or targets.get("related_titles"):
            for source in config["sources"]:
                if source["adapter"] != "himalayas" or not source.get("candidate_queries", True):
                    continue
                primary = targets.get("titles") or []
                related = targets.get("related_titles") or targets["suggested_titles"]
                extra_queries = max(0, int(source.get("candidate_related_queries", 3)))
                queries = {}
                for term in primary + related[:extra_queries]:
                    queries.setdefault(title_words(term), term)
                source["queries"] = list(queries.values())
        contact = profile.get("contact", {})
        if contact.get("country"):
            config.setdefault("country_name", contact["country"])
        if contact.get("utc_offset_hours") is not None:
            config.setdefault("timezone_offset", contact["utc_offset_hours"])
        with closing(sqlite3.connect(self.home / "collection-lock.sqlite3", timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                    raise WorkflowError("A job collection cycle is already running.") from error
                raise
            with lock:
                return collect(config, self.home / "discovery", inbox=self.home / "inbox", include_mail=include_mail)

    def get(self, job_id):
        with self.private_db() as connection:
            match = connection.execute("SELECT data FROM reviews WHERE job_id=?", (job_id,)).fetchone()
        observed = json.loads(match[0]) if match else None
        database = self.discovery_db()
        if database is not None:
            with database as connection:
                match = connection.execute("SELECT payload FROM opportunities WHERE job_id=?", (job_id,)).fetchone()
                if match:
                    discovered = json.loads(match[0])
                    return merge_observation(discovered, observed) if observed else discovered
        if observed:
            return merge_observation(None, observed)
        raise WorkflowError("Unknown job ID. Fetch jobs first or verify a specific employer link.")

    def discovery_snapshot(self):
        rows = {}
        database = self.discovery_db()
        if database is not None:
            with database as connection:
                rows = {key: json.loads(data) for key, data in connection.execute("SELECT job_id,payload FROM opportunities")}
        with self.private_db() as connection:
            for job_id, data in connection.execute("SELECT job_id,data FROM reviews"):
                rows[job_id] = merge_observation(rows.get(job_id), json.loads(data))
            states = dict(connection.execute("SELECT job_id,receipt FROM attempts"))
        return rows, states

    def show(self, job_id):
        rows, _ = self.discovery_snapshot()
        if job_id not in rows:
            raise WorkflowError("Unknown job ID. Fetch jobs first or verify a specific employer link.")
        job = match_listing(rows[job_id], discovery_targets(self.profile()))
        return {**job, "duplicate_group": duplicate_groups(rows.values()).get(job_id)}

    def list_jobs(self, scope="fresh", limit=25, hours=None, *, targets=None, ranked=None, eligibility=None):
        if targets is None:
            targets = discovery_targets(self.profile())
        hours = posting_hours(targets.get("freshness_hours"), hours)
        if scope not in {"fresh", "review", "all"} or type(limit) is not int or not 1 <= limit <= 100:
            raise WorkflowError("Scope must be fresh, review, or all. Limit must be 1 to 100.")
        if eligibility not in {None, "eligible", "ineligible", "unknown"}:
            raise WorkflowError("Eligibility must be eligible, ineligible, or unknown.")
        if ranked is None:
            ranked = scope != "all"
        rows, application_states = self.discovery_snapshot()
        groups = duplicate_groups(rows.values())
        selected = []
        now = now_utc()
        for identity, row in rows.items():
            job = match_listing(row, targets)
            freshness = is_fresh(job, hours, now)
            if eligibility and job["eligibility_status"] != eligibility:
                continue
            if scope != "all" and not visible_for_discovery(job, application_states, now):
                continue
            if scope == "fresh" and (not freshness or not shortlist_match(job)):
                continue
            if scope == "review" and not review_match(job, freshness):
                continue
            item = {key: job.get(key) for key in (
                "job_id", "title", "company", "application_url", "location", "posted_at", "posted_basis",
                "source", "platform", "open", "last_observed_at", "relevance", "experience_level", "date_evidence_url",
                "title_match", "experience_fit", "experience_reason", "minimum_relevant_years", "date_evidence_source",
                "work_mode", "eligibility_status", "eligibility_checks", "match_score", "match_coverage", "match_evidence",
                "ats_posting_id", "requisition_id", "employment_type",
            )}
            item["duplicate_group"] = groups.get(identity)
            item["fresh"] = freshness
            item["posting_window_hours"] = hours
            if identity in application_states:
                item["application"] = "submitted" if application_states[identity] else "attempt reserved"
            selected.append(item)
        title_rank = {"primary": 3, "related": 2, "suggested": 1}
        selected.sort(key=lambda job: (
            title_rank.get(job["title_match"], 0) if ranked else 0,
            job["eligibility_status"] == "eligible" if ranked else False,
            job["experience_fit"] == "match" if ranked else False,
            (job["match_score"] or 0) if ranked else 0,
            job["posted_at"] or job["last_observed_at"] or "",
            job["job_id"],
        ), reverse=True)
        return selected[:limit]

    def semantic_context(self, hours, eligibility):
        if eligibility not in (None, "eligible", "unknown"):
            raise WorkflowError("Semantic review eligibility must be eligible or unknown.")
        targets = discovery_targets(self.profile())
        window = posting_hours(targets.get("freshness_hours"), hours)
        return targets, cv_duties(targets), window

    def semantic_candidates(self, hours=None, limit=DEFAULT_BATCH_SIZE, offset=0, eligibility=None, job_ids=None):
        if type(limit) is not int or not 1 <= limit <= MAX_BATCH_SIZE or type(offset) is not int or offset < 0:
            raise WorkflowError(f"Use a batch limit from 1 to {MAX_BATCH_SIZE} and a nonnegative offset.")
        if job_ids is not None and (
            not isinstance(job_ids, list) or len(job_ids) > MAX_BATCH_SIZE
            or any(not isinstance(identity, str) or not identity for identity in job_ids)
        ):
            raise WorkflowError(f"Provide at most {MAX_BATCH_SIZE} job IDs when refreshing evidence.")
        targets, duties, window = self.semantic_context(hours, eligibility)
        result = {
            "status": "ready" if duties else "needs_cv_duties",
            "posting_window_hours": window, "eligibility_filter": eligibility,
            "target_titles": targets.get("titles") or [], "cv_duties": duties,
            "candidates": [], "needs_job_details": [], "next_offset": None,
        }
        if not duties:
            return result
        rows, states = self.discovery_snapshot()
        now = now_utc()
        postings = rows.values() if job_ids is None else (rows[key] for key in dict.fromkeys(job_ids) if key in rows)
        candidates = [
            candidate for job in postings if (
                candidate := semantic_candidate(job, targets, duties, window, eligibility, states, now,
                                               include_missing_details=True)
            ) is not None
        ]
        candidates.sort(key=ranking_key, reverse=True)
        end = offset + limit
        page = candidates[offset:end]
        result.update(
            candidates=[candidate for candidate in page if "evidence_key" in candidate],
            needs_job_details=[candidate for candidate in page if "greenhouse_posting" in candidate],
            next_offset=end if end < len(candidates) else None,
        )
        return result

    def review_semantic_matches(self, assessments, hours=None, eligibility=None):
        if not isinstance(assessments, list) or len(assessments) > MAX_BATCH_SIZE:
            raise WorkflowError(f"Review at most {MAX_BATCH_SIZE} postings at a time.")
        ids = [entry.get("job_id") if isinstance(entry, dict) else None for entry in assessments]
        if any(not isinstance(identity, str) or not identity for identity in ids) or len(set(ids)) != len(ids):
            raise WorkflowError("Provide a unique job ID for each semantic assessment.")
        targets, duties, window = self.semantic_context(hours, eligibility)
        rows, states = self.discovery_snapshot()
        now = now_utc()
        result = {
            "posting_window_hours": window, "eligibility_filter": eligibility,
            "matches": [], "review_leads": [], "skipped": [], "rejected": [],
        }
        groups = duplicate_groups(rows.values())
        for identity, assessment in zip(ids, assessments):
            row = rows.get(identity)
            candidate = semantic_candidate(row, targets, duties, window, eligibility, states, now) if row and duties else None
            if candidate is None:
                result["rejected"].append({"job_id": identity, "reason": "The posting or CV no longer meets the review requirements."})
                continue
            try:
                judgment = validate_assessment(candidate, duties, assessment)
            except WorkflowError as error:
                result["rejected"].append({"job_id": identity, "reason": str(error)})
                continue
            if judgment["fit"] in {"weak", "insufficient_evidence"}:
                result["skipped"].append({"job_id": identity, **judgment})
                continue
            item = {key: value for key, value in candidate.items() if key not in {"job_description", "evidence_key"}}
            item.update(semantic_fit=judgment, fresh=True, duplicate_group=groups.get(identity))
            resolved = item["eligibility_status"] == "eligible" and item["experience_fit"] in {"match", "unspecified"}
            result["matches" if resolved else "review_leads"].append(item)
        for key in ("matches", "review_leads"):
            result[key].sort(key=lambda job: (job["semantic_fit"]["fit"] == "strong", job["posted_at"], job["job_id"]),
                             reverse=True)
        return result

    def search(self, titles, hours=None, limit=20, include_review=False, *, eligibility=None):
        if not 1 <= limit <= 100:
            raise WorkflowError("Limit must be 1 to 100.")
        if eligibility not in {None, "eligible", "unknown"}:
            raise WorkflowError("Search eligibility must be eligible or unknown.")
        self.init()
        profile = self.profile()
        preferences = dict(profile.get("targets", {}))
        if titles:
            preferences.update(titles=titles, related_titles=None)
        if not preferences.get("titles"):
            raise WorkflowError("Pass at least one --title or set candidate target titles.")
        window = posting_hours(preferences.get("freshness_hours"), hours)
        preferences["freshness_hours"] = window
        targets = discovery_targets({**profile, "targets": preferences})
        health = self.fetch(include_mail=False, targets=targets)
        result = {
            "posting_window_hours": window,
            "unique_listings_fetched": health["unique_seen_this_run"],
            "source_health": [{"source": row["source"], "status": row["status"], "received": row["fetched"]}
                              for row in health["sources"]],
            "verified_matches": self.list_jobs("fresh", limit, window, targets=targets, ranked=True, eligibility=eligibility),
        }
        if include_review:
            result["review_leads"] = self.list_jobs("review", limit, window, targets=targets, ranked=True, eligibility=eligibility)
        return result

    def verify(self, url, company, title, is_open, evidence, job_id=None, posted_at=None, location=None,
               level=None, minimum_relevant_years=None):
        if not https_url(url) or type(is_open) is not bool:
            raise WorkflowError("Use the official HTTPS vacancy URL and an explicit open or closed state.")
        title = short_text(title, "the employer's job title")
        company = short_text(company, "the employer's name")
        evidence = short_text(evidence, "a short observation from the official vacancy")
        if job_id:
            job = self.get(job_id)
        else:
            job_id = stable_id(url, "Employer", None)
            try:
                job = self.get(job_id)
            except WorkflowError:
                job = {"job_id": job_id, "source": "Employer", "platform": "employer"}
        # A caller can report a date for review. Public API evidence is independent.
        trusted = has_original_evidence(job) and all(
            job.get(key) == value for key, value in (
                ("application_url", url), ("company", company), ("title", title),
            )
        )
        if not trusted:
            clear_original_evidence(job)
        if posted_at is not None:
            posted = timestamp(posted_at)
            if posted > now_utc():
                raise WorkflowError("The date the employer first published the vacancy cannot be in the future.")
            job["reported_posted_at"] = posted.isoformat()
            if not trusted:
                job.update(posted_at=posted.isoformat(), posted_basis="caller_reported")
        if level is not None:
            if not isinstance(level, str) or level not in JOB_LEVELS:
                raise WorkflowError("Use an employer-supported Job24x7 level or omit it.")
            job["verified_level"] = level
        if minimum_relevant_years is not None:
            if not experience_years(minimum_relevant_years):
                raise WorkflowError("Use the employer's explicit minimum relevant years or omit it.")
            job["minimum_relevant_years"] = minimum_relevant_years
        job.update(application_url=url, title=title, company=company, open=is_open,
                   verified_at=now_utc().isoformat(), verification_evidence=evidence, relevance="Relevant")
        if location:
            job["location"] = short_text(location, "the employer's location")
        self.save_job_review(job)
        return match_listing(job, discovery_targets(self.profile()))

    def verify_greenhouse(self, board, posting_id):
        try:
            board = valid_slug(board)
            if not re.fullmatch(r"[0-9]{1,20}", posting_id) or len(board) > 100:
                raise SourceError("Invalid Greenhouse board or posting ID.")
            now = now_utc().isoformat()
            item = greenhouse_posting(greenhouse_evidence_url(board, posting_id))
            if not isinstance(item, dict) or str(item.get("id")) != posting_id or not https_url(item.get("absolute_url")):
                raise SourceError("Greenhouse did not return the requested posting and its HTTPS vacancy URL.")
            company = next((
                row.get("company") for row in load_source_config(self.sources_file)["sources"]
                if row["adapter"] == "greenhouse" and row.get("slug") == board
            ), None)
            job = normalize({"adapter": "greenhouse", "name": "Greenhouse", "slug": board,
                             "company": company or board}, item, now)
        except SourceError as error:
            raise WorkflowError(str(error)) from error
        database = self.discovery_db()
        if database is not None:
            with database as connection:
                job["job_id"] = find_posting_id(connection, job) or job["job_id"]
        job.update(open=True, verified_at=now, verification_evidence="Greenhouse public posting API.")
        self.save_job_review(job)
        return match_listing(job, discovery_targets(self.profile()))

    def save_job_review(self, job):
        with self.private_db(write=True) as connection:
            connection.execute("INSERT OR REPLACE INTO reviews VALUES (?,?)",
                               (job["job_id"], json.dumps(job, ensure_ascii=False)))
        return job

    def prepare(self, job_id, fields, country=None):
        job = self.get(job_id)
        with self.private_db() as connection:
            if connection.execute("SELECT 1 FROM attempts WHERE job_id=?", (job_id,)).fetchone():
                raise WorkflowError("This job already has a submission or a reserved attempt.")
        if job.get("open") is not True:
            raise WorkflowError("Verify that the vacancy is open on the employer's page first.")
        profile = self.profile()
        plan = prepare_answers(profile, self.home, job_id, fields, country)
        plan["job_id"] = job_id
        plan["application_url"] = job["application_url"]
        return plan

    def dry_run(self, job_id, fields, country=None):
        plan = self.prepare(job_id, fields, country)
        return {
            "job_id": job_id, "dry_run": True, "ready": plan["ready"],
            "answers_available": [{"id": answer["id"], "source": answer["source"]} for answer in plan["answers"]],
            "blocked": plan["blocked"], "skipped": plan["skipped"],
        }

    def audit(self, job_id=None):
        with self.private_db() as connection:
            rows = connection.execute(
                "SELECT job_id,attempt_id,data,receipt FROM attempts WHERE ? IS NULL OR job_id=? ORDER BY rowid DESC",
                (job_id, job_id),
            ).fetchall()
            pending = {key for (key,) in connection.execute("SELECT event_id FROM outbox WHERE sent=0")}
        report = []
        for identity, attempt_id, data, receipt in rows:
            context = json.loads(data)
            row = context["row"]
            confirmed = json.loads(receipt) if receipt else {}
            report.append({
                "job_id": identity, "attempt_id": attempt_id, "company": row["company"], "title": row["job_title"],
                "form_host": urlsplit(context["form_url"]).hostname, "cv_version": row["cv_version"],
                "reserved_at": context["reserved_at"], "approval_id": context.get("approval_id"), "submission": "confirmed" if receipt else "reserved",
                "applied_on": confirmed.get("date_applied"), "proof": confirmed.get("submission_proof"),
                "tracker_pending": any(key == f"submit-{attempt_id}" or key.startswith(f"response-{attempt_id}-")
                                       for key in pending),
            })
        return report

    def approval_details(self, job_id, form_url, cv_version, now):
        job = self.get(job_id)
        if not https_url(form_url):
            raise WorkflowError("Use the employer's official HTTPS application form.")
        checked = job.get("verified_at")
        if job.get("open") is not True or not checked or now - timestamp(checked) > timedelta(minutes=30):
            raise WorkflowError("Recheck the official vacancy within 30 minutes of submitting.")
        resume = document_path(self.profile().get("documents", {}).get("resume"), self.home)
        cv_hash = None
        if resume:
            with resume.open("rb") as stream:
                cv_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        return {
            "job_id": job_id, "company": job["company"], "job_title": job["title"],
            "job_url": job["application_url"], "form_url": form_url,
            "cv_version": short_text(cv_version, "the CV file name or version") if cv_version else "",
            "configured_resume_name": resume.name if resume else None, "configured_resume_sha256": cv_hash,
        }

    def request_approval(self, job_id, form_url, cv_version=None):
        now = now_utc()
        request = {
            "purpose": "job24x7.application.v1", "approval_id": uuid.uuid4().hex,
            "expires_at": (now + timedelta(minutes=15)).isoformat(),
            "application": self.approval_details(job_id, form_url, cv_version, now),
        }
        with self.private_db(write=True) as connection:
            if connection.execute("SELECT 1 FROM attempts WHERE job_id=?", (job_id,)).fetchone():
                raise WorkflowError("A submission or reserved attempt already exists for this job.")
            connection.execute(
                "DELETE FROM approvals WHERE consumed=0 AND json_extract(request, '$.expires_at') < ?",
                (now.isoformat(),),
            )
            connection.execute("INSERT INTO approvals(approval_id,request) VALUES (?,?)",
                               (request["approval_id"], json.dumps(request)))
        return request

    def begin(self, approval_id, approval_code):
        with self.private_db() as connection:
            entry = connection.execute("SELECT request,consumed FROM approvals WHERE approval_id=?",
                                       (approval_id,)).fetchone()
        if not entry or entry[1]:
            raise WorkflowError("Use an unused approval request for this application.")
        request = json.loads(entry[0])
        check_signature(self.reviewer_public_key, request, approval_code)
        approved = request["application"]
        job_id, form_url = approved["job_id"], approved["form_url"]
        now = now_utc()
        expires = timestamp(request["expires_at"])
        if now >= expires:
            raise WorkflowError("The approval request expired. Request a new approval.")
        job = self.get(job_id)
        data = {
            "application_id": job_id, "company": approved["company"], "job_title": approved["job_title"],
            "job_url": approved["job_url"], "job_location": job.get("location") or "",
            "work_mode": job.get("work_mode") or "", "job_source": job.get("source", ""),
            "cv_version": approved["cv_version"],
        }
        existing = self.find_existing(data)
        if existing and str(existing.get("status") or "").strip().casefold() not in PENDING:
            raise WorkflowError("This job already has a submission or later status in the tracker.")
        now = now_utc()
        if self.approval_details(job_id, form_url, approved["cv_version"], now) != approved:
            raise WorkflowError("The application or configured CV changed. Request a new approval.")
        attempt = uuid.uuid4().hex
        with self.private_db(write=True) as connection:
            now = now_utc()
            if now >= expires:
                raise WorkflowError("The approval request expired. Request a new approval.")
            if connection.execute("SELECT 1 FROM attempts WHERE job_id=?", (job_id,)).fetchone():
                raise WorkflowError("A submission or reserved attempt already exists for this job.")
            aliases = {canonical_url(approved["job_url"]), canonical_url(form_url)}
            for (prior_data,) in connection.execute("SELECT data FROM attempts"):
                prior = json.loads(prior_data)
                if aliases & {canonical_url(prior["row"]["job_url"]), canonical_url(prior["form_url"])}:
                    raise WorkflowError("Another source already has an attempt for this application URL.")
            used = connection.execute(
                "UPDATE approvals SET consumed=1 WHERE approval_id=? AND request=? AND consumed=0",
                (approval_id, entry[0]),
            )
            if used.rowcount != 1:
                raise WorkflowError("Use an unused approval request for this application.")
            context = {"row": data, "form_url": form_url, "reserved_at": now.isoformat(), "approval_id": approval_id}
            connection.execute("INSERT INTO attempts VALUES (?,?,?,NULL)", (job_id, attempt, json.dumps(context)))
        return {"job_id": job_id, "attempt_id": attempt, "form_url": form_url}

    def target_settings(self):
        target = self.settings()["tracker"]
        if target["kind"] == "excel":
            path = Path(target["path"]).expanduser()
            target = {**target, "path": str((self.home / path).resolve())}
        return target

    def find_existing(self, application):
        return destination(self.home, self.target_settings()).existing(application)

    def receipt(self, job_id, attempt_id, kind, evidence, confirmed_at=None):
        if kind not in PROOF_KINDS:
            raise WorkflowError("Use a confirmation page, confirmation email, or an authorized API receipt.")
        note = short_text(evidence, "a brief receipt or redacted reference")
        received = timestamp(confirmed_at) if confirmed_at else now_utc()
        with self.private_db(write=True) as connection:
            match = connection.execute("SELECT data,receipt FROM attempts WHERE job_id=? AND attempt_id=?", (job_id, attempt_id)).fetchone()
            if not match:
                raise WorkflowError("The reserved attempt does not match this job.")
            if match[1]:
                return {"job_id": job_id, "logged": True, "sync": "use sync to check the tracker"}
            context = json.loads(match[0])
            if received < timestamp(context["reserved_at"]) - timedelta(minutes=5) or received > now_utc() + timedelta(minutes=1):
                raise WorkflowError("The receipt time must match this submission attempt.")
            offset = self.profile().get("contact", {}).get("utc_offset_hours")
            date_zone = timezone(timedelta(hours=offset)) if offset is not None else None
            application = {**context["row"], "date_applied": received.astimezone(date_zone).date().isoformat(),
                           "submission_proof": f"{kind}: {note}", "status": "Awaiting response"}
            connection.execute("UPDATE attempts SET receipt=? WHERE job_id=?", (json.dumps(application), job_id))
            self.queue(connection, "submit-" + attempt_id, application, None)
        return {"job_id": job_id, "logged": True, "sync": self.sync()}

    def response(self, job_id, status, evidence, received_at=None):
        note = short_text(evidence, "a short employer response summary")
        status_key = status.strip().casefold()
        if status_key not in STATUS or status_key == "awaiting response":
            raise WorkflowError("Use Acknowledged, Interview, Offer, Rejected, Withdrawn, or Accepted.")
        observed = timestamp(received_at) if received_at else now_utc()
        if observed > now_utc() + timedelta(minutes=1):
            raise WorkflowError("The response time cannot be in the future.")
        with self.private_db(write=True) as connection:
            match = connection.execute("SELECT attempt_id,receipt FROM attempts WHERE job_id=?", (job_id,)).fetchone()
            if not match or not match[1]:
                raise WorkflowError("Record the confirmed submission before adding an employer response.")
            attempt_id, receipt = match
            history = connection.execute(
                "SELECT payload FROM outbox WHERE event_id LIKE ? ORDER BY rowid DESC LIMIT 1",
                ("response-" + attempt_id + "-%",)
            ).fetchone()
            if history:
                last = json.loads(history[0])["response"]
                if observed < timestamp(last["observed_at"]) or STATUS[status_key] < STATUS[last["status"].casefold()]:
                    raise WorkflowError("A newer or later-stage status is already recorded.")
                if STATUS[last["status"].casefold()] == 4 and status_key != last["status"].casefold():
                    raise WorkflowError("Resolve the terminal status before recording a different one.")
                if last["status"].casefold() == status_key and last["notes"] == note:
                    return {"job_id": job_id, "logged": True, "sync": "use sync to check the tracker"}
            update = {"status": status_key.capitalize(), "notes": note, "observed_at": observed.isoformat()}
            self.queue(connection, f"response-{attempt_id}-{uuid.uuid4().hex}", json.loads(receipt), update)
        return {"job_id": job_id, "logged": True, "sync": self.sync()}

    def release(self, job_id, attempt_id, checked_not_submitted):
        if checked_not_submitted is not True:
            raise WorkflowError("Confirm that the employer has no receipt or application before clearing an attempt.")
        with self.private_db(write=True) as connection:
            change = connection.execute("DELETE FROM attempts WHERE job_id=? AND attempt_id=? AND receipt IS NULL", (job_id, attempt_id))
            if change.rowcount != 1:
                raise WorkflowError("No matching unconfirmed attempt.")
        return {"job_id": job_id, "released": True}

    def queue(self, connection, event_id, application, response):
        connection.execute("INSERT INTO outbox(event_id,payload) VALUES (?,?)", (
            event_id, json.dumps({"application": application, "response": response, "tracker": self.target_settings()})
        ))

    def sync(self):
        self.settings()
        result = {"synced": 0, "pending": 0}
        # Serialize destination writers without locking the application database during I/O.
        with closing(sqlite3.connect(self.home / "tracker-sync-lock.sqlite3", timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                result["busy"] = True
            else:
                with lock:
                    self.drain_outbox(result)
        with self.private_db() as connection:
            result["pending"] = connection.execute("SELECT count(*) FROM outbox WHERE sent=0").fetchone()[0]
        return result

    def drain_outbox(self, result):
        with self.private_db() as connection:
            events = connection.execute("SELECT event_id,payload FROM outbox WHERE sent=0 ORDER BY rowid").fetchall()
        for event_id, payload in events:
            event = json.loads(payload)
            try:
                if event["tracker"] != self.target_settings():
                    raise WorkflowError("Tracker settings changed while a write was pending.")
                target = destination(self.home, event["tracker"])
                update = event["response"]
                if update:
                    update.pop("observed_at")
                target.sync(event["application"], update)
            except (OSError, TrackerError, WorkflowError, ImportError) as error:
                result["error"] = f"Tracker write pending ({type(error).__name__}). Check tracker access and retry sync."
                break
            with self.private_db(write=True) as connection:
                connection.execute("UPDATE outbox SET sent=1 WHERE event_id=?", (event_id,))
            result["synced"] += 1
