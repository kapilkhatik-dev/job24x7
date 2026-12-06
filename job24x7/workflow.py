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
from urllib.parse import urlsplit

from .collect_jobs import canonical_url, collect, is_fresh, iso_instant, now_utc, stable_id
from .google_tracker import TrackerError
from .profile import WorkflowError, https_url, prepare_answers, read_json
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

    def fetch(self, include_mail=True):
        profile = self.profile()
        config = read_json(self.sources_file)
        targets = profile.get("targets", {})
        for key, target in (("role_terms", "titles"), ("exclude_terms", "exclude_titles"), ("freshness_hours", "freshness_hours")):
            if target in targets:
                config[key] = targets[target]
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

    def list_jobs(self, scope="fresh", limit=25):
        profile = self.profile()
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
        hours = profile.get("targets", {}).get("freshness_hours", 24)
        selected = []
        for identity, row in rows.items():
            job = json.loads(row)
            freshness = is_fresh(job, hours)
            if scope != "all" and (identity in application_states or job.get("open") is False):
                continue
            if scope == "fresh" and (not freshness or job.get("relevance") != "Relevant"):
                continue
            if scope == "review" and (freshness or job.get("relevance") == "Excluded"):
                continue
            if job.get("_expiry_date") and job["_expiry_date"] < now_utc().date().isoformat() and scope != "all":
                continue
            item = {key: job.get(key) for key in (
                "job_id", "title", "company", "application_url", "location", "posted_at", "posted_basis",
                "source", "platform", "open", "last_observed_at", "relevance"
            )}
            item["fresh"] = freshness
            if identity in application_states:
                item["application"] = "submitted" if application_states[identity] else "attempt reserved"
            selected.append(item)
        return sorted(selected, key=lambda job: job["posted_at"] or job["last_observed_at"] or "", reverse=True)[:limit]

    def verify(self, url, company, title, is_open, evidence, job_id=None, posted_at=None, location=None):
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
            job.update(posted_at=posted.isoformat(), posted_basis="employer_first_published")
        targets = self.profile().get("targets", {})
        include = targets.get("titles") or []
        exclude = targets.get("exclude_titles") or []
        title_folded = title.casefold()
        relevant = (not include or any(term.casefold() in title_folded for term in include))
        relevant = relevant and not any(term.casefold() in title_folded for term in exclude)
        job.update(application_url=url, title=title, company=company, open=is_open,
                   verified_at=now_utc().isoformat(), verification_evidence=evidence,
                   relevance="Relevant" if relevant else "Excluded")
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
            authorized = (submission.get("mode") == "preauthorized"
                          and urlsplit(form_url).hostname in submission.get("allowed_hosts", [])
                          and job["relevance"] == "Relevant"
                          and is_fresh(job, profile.get("targets", {}).get("freshness_hours", 24), now))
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
