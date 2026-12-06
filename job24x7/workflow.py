"""Coordinate discovery, form preparation, and receipt-backed tracker updates."""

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

from .collect_jobs import canonical_url, collect, is_fresh, iso_instant, load_source_config, now_utc, stable_id
from .google_tracker import TrackerError
from .matching import discovery_targets, match_listing, review_match, shortlist_match, title_words
from .profile import (
    CAREER_LEVELS, JOB_LEVELS, PROFILE_FIELDS, WorkflowError, document_path, experience_years,
    https_url, merge_candidate_profile, posting_hours, prepare_answers, read_json,
)
from .tracker import PENDING, destination


STATUS = {
    "awaiting response": 0, "acknowledged": 1, "interview": 2, "offer": 3,
    "rejected": 4, "withdrawn": 4, "accepted": 4,
}
PROOF_KINDS = {"confirmation_page", "confirmation_email", "authorized_api_receipt"}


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


class Workflow:
    def __init__(self, home=None):
        self.home = Path(home).resolve() if home is not None else private_home()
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
        with closing(sqlite3.connect(self.home / "applications.sqlite3", timeout=20)) as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS reviews (job_id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (
                    job_id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL, data TEXT NOT NULL, receipt TEXT
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    event_id TEXT PRIMARY KEY, payload TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0
                );
            """)
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                yield connection

    def discovery_db(self):
        path = self.home / "discovery" / "state.sqlite3"
        return closing(sqlite3.connect(path)) if path.is_file() else None

    def fetch(self, include_mail=True, targets=None):
        profile = self.profile()
        config = load_source_config(self.sources_file)
        if targets is None:
            targets = discovery_targets(profile)
        config["candidate_targets"] = targets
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
        if match:
            return json.loads(match[0])
        database = self.discovery_db()
        if database is not None:
            with database as connection:
                match = connection.execute("SELECT payload FROM opportunities WHERE job_id=?", (job_id,)).fetchone()
                if match:
                    return json.loads(match[0])
        raise WorkflowError("Unknown job ID. Fetch jobs first or verify a specific employer link.")

    def list_jobs(self, scope="fresh", limit=25, hours=None, *, targets=None, ranked=False):
        if targets is None:
            targets = discovery_targets(self.profile())
        hours = posting_hours(targets.get("freshness_hours"), hours)
        if scope not in {"fresh", "review", "all"} or type(limit) is not int or not 1 <= limit <= 100:
            raise WorkflowError("Scope must be fresh, review, or all. Limit must be 1 to 100.")
        rows = {}
        database = self.discovery_db()
        if database is not None:
            with database as connection:
                rows = dict(connection.execute("SELECT job_id,payload FROM opportunities"))
        with self.private_db() as connection:
            rows.update(connection.execute("SELECT job_id,data FROM reviews"))
            application_states = dict(connection.execute("SELECT job_id,receipt FROM attempts"))
        selected = []
        now = now_utc()
        for identity, row in rows.items():
            job = match_listing(json.loads(row), targets)
            freshness = is_fresh(job, hours, now)
            if scope != "all" and (identity in application_states or job.get("open") is False):
                continue
            if scope == "fresh" and (not freshness or not shortlist_match(job)):
                continue
            if scope == "review" and not review_match(job, freshness):
                continue
            if job.get("_expiry_date") and job["_expiry_date"] < now.date().isoformat() and scope != "all":
                continue
            item = {key: job.get(key) for key in (
                "job_id", "title", "company", "application_url", "location", "posted_at", "posted_basis",
                "source", "platform", "open", "last_observed_at", "relevance", "experience_level", "date_evidence_url",
                "title_match", "experience_fit", "experience_reason", "minimum_relevant_years",
            )}
            item["fresh"] = freshness
            item["posting_window_hours"] = hours
            if identity in application_states:
                item["application"] = "submitted" if application_states[identity] else "attempt reserved"
            selected.append(item)
        title_rank = {"primary": 3, "related": 2, "suggested": 1}
        selected.sort(key=lambda job: (
            title_rank.get(job["title_match"], 0) if ranked else 0,
            job["experience_fit"] == "match" if ranked else False,
            job["posted_at"] or job["last_observed_at"] or "",
        ), reverse=True)
        return selected[:limit]

    def search(self, titles, hours=None, limit=20, include_review=False):
        if not 1 <= limit <= 100:
            raise WorkflowError("Limit must be 1 to 100.")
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
            "verified_matches": self.list_jobs("fresh", limit, window, targets=targets, ranked=True),
        }
        if include_review:
            result["review_leads"] = self.list_jobs("review", limit, window, targets=targets, ranked=True)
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
        if posted_at is not None:
            posted = timestamp(posted_at)
            if posted > now_utc():
                raise WorkflowError("The date the employer first published the vacancy cannot be in the future.")
            job.update(posted_at=posted.isoformat(), posted_basis="employer_first_published", date_evidence_url=url)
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
        job = match_listing(job, discovery_targets(self.profile()))
        if location:
            job["location"] = short_text(location, "the employer's location")
        with self.private_db(write=True) as connection:
            connection.execute("INSERT OR REPLACE INTO reviews VALUES (?,?)", (job_id, json.dumps(job, ensure_ascii=False)))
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
        for job_id, attempt_id, data, receipt in rows:
            context = json.loads(data)
            row = context["row"]
            confirmed = json.loads(receipt) if receipt else {}
            report.append({
                "job_id": job_id, "attempt_id": attempt_id, "company": row["company"], "title": row["job_title"],
                "form_host": urlsplit(context["form_url"]).hostname, "cv_version": row["cv_version"],
                "reserved_at": context["reserved_at"], "submission": "confirmed" if receipt else "reserved",
                "applied_on": confirmed.get("date_applied"), "proof": confirmed.get("submission_proof"),
                "tracker_pending": any(key == f"submit-{attempt_id}" or key.startswith(f"response-{attempt_id}-")
                                       for key in pending),
            })
        return report

    def begin(self, job_id, form_url, authorization, cv_version=None):
        job = self.get(job_id)
        profile = self.profile()
        if not https_url(form_url):
            raise WorkflowError("Use the employer's official HTTPS application form.")
        now = now_utc()
        if job.get("open") is not True or now - timestamp(job.get("verified_at")) > timedelta(minutes=30):
            raise WorkflowError("Recheck the official vacancy within 30 minutes of submitting.")
        authorized = authorization == "reviewed"
        if authorization == "preauthorized":
            submission = profile.get("submission", {})
            targets = discovery_targets(profile)
            match = match_listing(job, targets)
            authorized = (submission.get("mode") == "preauthorized"
                          and urlsplit(form_url).hostname in submission.get("allowed_hosts", [])
                          and shortlist_match(match)
                          and match["title_match"] != "suggested"
                          and is_fresh(job, posting_hours(targets.get("freshness_hours")), now))
        if not authorized:
            raise WorkflowError("Use explicit approval or a matching preauthorized policy for this job.")
        data = {
            "application_id": job_id, "company": job["company"], "job_title": job["title"],
            "job_url": job["application_url"], "job_location": job.get("location") or "",
            "work_mode": job.get("work_mode") or "", "job_source": job.get("source", ""),
            "cv_version": short_text(cv_version, "the CV file name or version") if cv_version else "",
        }
        attempt = uuid.uuid4().hex
        with self.private_db(write=True) as connection:
            if connection.execute("SELECT 1 FROM attempts WHERE job_id=?", (job_id,)).fetchone():
                raise WorkflowError("A submission or reserved attempt already exists for this job.")
            aliases = {canonical_url(job["application_url"]), canonical_url(form_url)}
            for (payload,) in connection.execute("SELECT data FROM attempts"):
                prior = json.loads(payload)
                if aliases & {canonical_url(prior["row"]["job_url"]), canonical_url(prior["form_url"])}:
                    raise WorkflowError("Another source already has an attempt for this application URL.")
            existing = self.find_existing(data)
            if existing and str(existing.get("status") or "").strip().casefold() not in PENDING:
                raise WorkflowError("This job already has a submission or later status in the tracker.")
            context = {"row": data, "form_url": form_url, "reserved_at": now.isoformat()}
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
        result = {"synced": 0, "pending": 0}
        with self.private_db(write=True) as connection:
            for event_id, payload in connection.execute("SELECT event_id,payload FROM outbox WHERE sent=0 ORDER BY rowid").fetchall():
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
                connection.execute("UPDATE outbox SET sent=1 WHERE event_id=?", (event_id,))
                result["synced"] += 1
            result["pending"] = connection.execute("SELECT count(*) FROM outbox WHERE sent=0").fetchone()[0]
        return result
