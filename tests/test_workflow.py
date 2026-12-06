import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

from job24x7.alerts import PLATFORMS, collect_alerts, posting_url
from job24x7.collect_jobs import collect, is_fresh, now_utc
from job24x7.profile import WorkflowError, prepare_answers, read_json
from job24x7.tracker import ExcelTracker
from job24x7.workflow import Workflow


LINKS = {
    "linkedin": "https://www.linkedin.com/jobs/view/1234567890/?trk=alert",
    "naukri": "https://www.naukri.com/job-listings-engineer-company-123",
    "ashby": "https://jobs.ashbyhq.com/sample/00000000-0000-4000-8000-000000000001",
    "wellfound": "https://wellfound.com/jobs/123-software-engineer",
    "instahyre": "https://www.instahyre.com/job-123-python-engineer/",
    "cutshort": "https://cutshort.io/job/python-engineer-company-123",
    "indeed": "https://in.indeed.com/viewjob?jk=0123456789abcdef",
    "himalayas": "https://himalayas.app/companies/sample/jobs/engineer",
    "japan-dev": "https://japan-dev.com/jobs/sample/engineer-abcd",
    "welcome-to-the-jungle": "https://www.welcometothejungle.com/en/companies/sample/jobs/engineer_paris",
}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.service = Workflow(self.home)
        self.service.init()

    def profile(self, **patch_data):
        profile = read_json(self.home / "profile.json")
        profile.update(patch_data)
        (self.home / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
        return profile

    def verify_job(self, posted_at=None):
        return self.service.verify(
            LINKS["ashby"], "Example Employer", "Applied AI Engineer",
            True, "Official posting is open and has an Apply button.", posted_at=posted_at,
        )

    def reserve(self, job):
        return self.service.begin(job["job_id"], job["application_url"] + "/application", "reviewed", "cv.pdf")

    def test_all_ten_platform_links_and_eight_alert_ingestion(self):
        self.assertEqual(set(LINKS), set(PLATFORMS))
        inbox = self.home / "inbox"
        (inbox / "test.eml").write_text(
            "Subject: Synthetic jobs\nContent-Type: text/html; charset=utf-8\n\n"
            + "\n".join(f'<a href="{url}">Applied AI Engineer</a>' for url in LINKS.values()),
            encoding="utf-8",
        )
        extracted, health = collect_alerts(inbox, include_mail=False)
        self.assertEqual(health["imap"], "disabled")
        self.assertTrue(all(len(extracted[platform]) == 1 for platform in PLATFORMS))
        self.assertIsNone(posting_url("https://www.linkedin.com.example.invalid/jobs/view/123"))
        self.assertIsNone(posting_url("https://fake.invalid/redirect?url=" + LINKS["linkedin"]))
        config = read_json(self.home / "sources.json")
        config["sources"] = [source for source in config["sources"] if source["adapter"] == "alerts"]
        stats = collect(config, self.home / "discovery", inbox=inbox, include_mail=False)
        self.assertEqual({row["platform"] for row in self.service.list_jobs("review")}, {
            src["platform"] for src in config["sources"]
        })
        self.assertTrue(all(src["status"] == "imported" for src in stats["sources"]))
        self.assertEqual(self.service.list_jobs(), [])

    def test_original_timestamp_bounds_and_review_queue(self):
        now = now_utc()
        self.assertFalse(is_fresh({"posted_at": now.isoformat(), "posted_basis": "last_published"}, now=now))
        self.assertFalse(is_fresh({"posted_at": (now - timedelta(hours=24)).isoformat(),
                                   "posted_basis": "employer_first_published"}, now=now))
        observed = self.verify_job((now - timedelta(hours=2)).isoformat())
        self.assertEqual(self.service.list_jobs()[0]["job_id"], observed["job_id"])
        with self.assertRaises(WorkflowError):
            self.verify_job("2026-12-07")
        self.service.verify(observed["application_url"], "Example Employer", "Applied AI Engineer", False, "Closed requisition")
        self.assertFalse(self.service.list_jobs())

    def test_confirmed_no_and_exact_override_and_file(self):
        (self.home / "cv.pdf").write_bytes(b"synthetic resume")
        job = self.verify_job()
        self.profile(
            name={"first": "Avery"},
            documents={"resume": "cv.pdf"},
            work_authorization={"DE": {"authorized": False}},
            job_answers={job["job_id"]: {"Why this company?": {"value": "A role-related reason.", "confirmed": True}}},
            question_answers={"Why this company?": {"value": "General reason.", "confirmed": True}},
        )
        plan = self.service.prepare(job["job_id"], [
            {"id": "name", "label": "First Name", "type": "text"},
            {"id": "cv", "label": "Resume", "type": "file"},
            {"id": "auth", "label": "Can you work here?", "type": "boolean", "answer_key": "authorized_to_work"},
            {"id": "auth-select", "label": "Can you work here?", "type": "select", "options": ["Yes", "No"], "answer_key": "authorized_to_work"},
            {"id": "why", "label": "Why this company? *", "type": "textarea"},
            {"id": "marketing", "label": "Subscribe", "type": "consent", "required": False},
        ], "DE")
        self.assertTrue(plan["ready"])
        answers = {row["id"]: row["value"] for row in plan["answers"]}
        self.assertIs(answers["auth"], False)
        self.assertEqual(answers["auth-select"], "No")
        self.assertEqual(answers["why"], "A role-related reason.")
        self.assertEqual(Path(answers["cv"]["path"]).name, "cv.pdf")
        self.assertEqual(len(answers["cv"]["sha256"]), 64)
        self.assertEqual(plan["skipped"][0]["id"], "marketing")

    def test_argument_validation_and_unconfirmed_values(self):
        self.profile(question_answers={"Work permit ID?": {"value": "unknown", "confirmed": False}})
        job = self.verify_job()
        plan = self.service.prepare(job["job_id"], [
            {"id": "a", "label": "Work permit ID?", "type": "text"},
            {"id": "b", "label": "Complete CAPTCHA", "type": "captcha"},
        ])
        self.assertFalse(plan["ready"])
        self.assertEqual(len(plan["blocked"]), 2)
        with self.assertRaises(WorkflowError):
            prepare_answers({}, self.home, job["job_id"], [
                {"id": "a", "label": "Choice", "type": "select", "options": "Yes"}
            ])
        with self.assertRaises(WorkflowError):
            self.service.begin(job["job_id"], LINKS["ashby"], "preauthorized")

    def test_preauthorization_checks_host_and_original_timestamp(self):
        self.profile(submission={"mode": "preauthorized", "allowed_hosts": ["jobs.ashbyhq.com"]})
        self.verify_job()
        job = self.verify_job((now_utc() - timedelta(hours=2)).isoformat())
        with self.assertRaises(WorkflowError):
            self.service.begin(job["job_id"], "https://jobs.ashbyhq.com.example.invalid/apply", "preauthorized")
        attempt = self.service.begin(job["job_id"], LINKS["ashby"] + "/application", "preauthorized")
        self.assertEqual(attempt["job_id"], job["job_id"])

    def test_excel_end_to_end_duplicate_prevention_and_response(self):
        target = self.home / "Applications.xlsx"
        book = load_workbook(target)
        book.create_sheet("Manual notes")["A1"] = "=1+1"
        book.save(target)
        book.close()
        job = self.verify_job()
        attempt = self.reserve(job)
        with self.assertRaises(WorkflowError):
            self.reserve(job)
        save = self.service.receipt(job["job_id"], attempt["attempt_id"], "confirmation_page", "Application received")
        self.assertEqual(save["sync"]["synced"], 1)
        self.service.receipt(job["job_id"], attempt["attempt_id"], "confirmation_page", "Application received")
        result = self.service.response(job["job_id"], "Interview", "=1+2")
        self.assertEqual(result["sync"]["synced"], 1)
        with self.assertRaises(WorkflowError):
            self.service.response(job["job_id"], "Acknowledged", "Delayed generic acknowledgment.")
        book = load_workbook(target)
        try:
            self.assertEqual(book["Applications"].max_row, 2)
            self.assertEqual(book["Applications"]["L2"].value, "cv.pdf")
            self.assertEqual(book["Applications"]["M2"].value, "Interview")
            self.assertEqual(book["Applications"]["Q2"].value, "=1+2")
            self.assertEqual(book["Applications"]["Q2"].data_type, "s")
            self.assertEqual(book["Manual notes"]["A1"].value, "=1+1")
        finally:
            book.close()

    def test_alias_does_not_start_a_second_application_attempt(self):
        original = self.verify_job()
        board_link = self.service.verify(
            LINKS["linkedin"], "Example Employer", "Applied AI Engineer", True, "Synthetic board link."
        )
        alias = self.service.verify(
            LINKS["ashby"] + "?utm_source=board",
            "Example Employer", "Applied AI Engineer", True, "Followed the official apply link.", board_link["job_id"],
        )
        self.reserve(original)
        with self.assertRaises(WorkflowError):
            self.service.begin(alias["job_id"], LINKS["ashby"] + "/application", "reviewed")

    def test_queued_excel_write_survives_worksheet_busy_and_restarts(self):
        job = self.verify_job()
        attempt = self.reserve(job)
        with patch.object(ExcelTracker, "save", side_effect=PermissionError):
            result = self.service.receipt(job["job_id"], attempt["attempt_id"], "confirmation_page", "Thank you for applying")
        self.assertEqual(result["sync"]["pending"], 1)
        self.assertEqual(Workflow(self.home).sync()["synced"], 1)
        self.assertEqual(self.service.sync(), {"synced": 0, "pending": 0})

    def test_closing_or_ambiguous_send_never_marks_applied(self):
        job = self.verify_job()
        attempt = self.reserve(job)
        with self.assertRaises(WorkflowError):
            self.service.release(job["job_id"], attempt["attempt_id"], False)
        self.assertEqual(self.service.list_jobs("all")[0]["application"], "attempt reserved")
        with self.assertRaises(WorkflowError):
            self.service.receipt(job["job_id"], attempt["attempt_id"], "api_timeout", "Timed out")
        result = self.service.release(job["job_id"], attempt["attempt_id"], True)
        self.assertTrue(result["released"])
        book = load_workbook(self.home / "Applications.xlsx")
        try:
            self.assertEqual(book.active.max_row, 1)
        finally:
            book.close()


if __name__ == "__main__":
    unittest.main()
