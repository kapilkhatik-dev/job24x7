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

    def test_cv_setup_saves_confirmed_fields_without_replacing_existing_data(self):
        cv = self.home / "candidate.txt"
        cv.write_text("Synthetic candidate. Python and portfolio projects.", encoding="utf-8")
        self.profile(contact={"phone": "555-0100"}, question_answers={
            "Availability?": {"value": "Monday", "confirmed": True}
        })
        status = self.service.profile_status()
        self.assertFalse(status["search_setup_complete"])
        self.assertIn("documents.resume", status["missing_setup_fields"])
        self.assertIn("targets.freshness_hours", status["missing_setup_fields"])
        self.assertIn("contact.phone", status["known_fields"])
        self.assertNotIn("555-0100", json.dumps(status))
        proposed = {
            "documents": {"resume": cv.name},
            "name": {"first": "Avery"},
            "employment": {"skills": ["Python"]},
            "targets": {"career_stage": "fresher", "titles": ["Software Engineer"], "freshness_hours": 168,
                        "relevant_experience_years": 0},
        }
        with self.assertRaises(WorkflowError):
            self.service.save_profile(proposed, confirmed=False)
        self.assertIsNone(self.service.profile_status()["resume_path"])
        status = self.service.save_profile(proposed, confirmed=True)
        self.assertTrue(status["search_setup_complete"])
        self.assertEqual(Path(status["resume_path"]), cv.resolve())
        self.assertEqual(status["search"]["levels"], ["entry", "junior"])
        self.assertEqual(status["skills"], ["Python"])
        self.assertEqual(self.service.profile()["contact"]["phone"], "555-0100")
        self.assertTrue(self.service.profile()["question_answers"]["Availability?"]["confirmed"])
        self.assertTrue((self.home / "Applications.xlsx").is_file())
        for invalid in (
            {"targets": {"freshness_hours": 0}},
            {"targets": {"relevant_experience_years": -1}},
            {"targets": {"levels": ["expert"]}},
            {"documents": {"resume": "missing.pdf"}},
            {"submission": {"mode": "preauthorized"}},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(WorkflowError):
                self.service.save_profile(invalid, confirmed=True)
        self.assertEqual(self.service.profile_status()["effective_posting_hours"], 168)

    def test_posting_window_override_preserves_saved_choice_and_evidence(self):
        now = now_utc()
        self.service.save_profile({"targets": {"freshness_hours": 24}}, confirmed=True)
        old = self.verify_job((now - timedelta(days=3)).isoformat())
        undated = self.service.verify(
            "https://example.test/another-job", "Synthetic Employer", "Applied AI Engineer",
            True, "Employer page has no publication time.",
        )
        self.assertEqual(self.service.list_jobs(), [])
        self.assertEqual([job["job_id"] for job in self.service.list_jobs(hours=168)], [old["job_id"]])
        self.assertEqual([job["job_id"] for job in self.service.list_jobs("review")], [undated["job_id"]])
        self.assertEqual(self.service.list_jobs(), [])
        self.assertEqual(self.service.profile_status()["effective_posting_hours"], 24)
        with self.assertRaises(WorkflowError):
            self.service.list_jobs(hours=-7)

    def test_experience_filter_reuses_saved_jobs_after_a_search_change(self):
        def job(slug, title, **evidence):
            return self.service.verify(
                f"https://example.test/{slug}", "Synthetic Employer", title, True, "Official test evidence",
                posted_at=(now_utc() - timedelta(hours=1)).isoformat(), **evidence,
            )["job_id"]

        senior = job("senior", "Senior Software Engineer", minimum_relevant_years=4)
        junior = job("junior", "Junior Software Engineer")
        entry = job("entry", "Graduate Software Engineer")
        internship = job("internship", "Software Engineer Intern")
        unclear = job("unclear", "Software Engineer")
        mismatch = job("minimum", "Junior Software Engineer", minimum_relevant_years=2)
        self.service.save_profile({"targets": {
            "titles": ["Software Engineer"], "career_stage": "fresher", "relevant_experience_years": 0,
        }}, confirmed=True)
        self.assertEqual({row["job_id"] for row in self.service.list_jobs()}, {junior, entry})
        self.assertEqual([row["job_id"] for row in self.service.list_jobs("review")], [unclear])
        self.assertNotIn(mismatch, {row["job_id"] for row in self.service.list_jobs("review")})

        self.service.save_profile({"targets": {"levels": ["internship", "entry", "junior"]}}, confirmed=True)
        self.assertIn(internship, {row["job_id"] for row in self.service.list_jobs()})

        self.service.save_profile({"targets": {
            "career_stage": "experienced", "levels": [], "relevant_experience_years": 5,
        }}, confirmed=True)
        self.assertEqual([row["job_id"] for row in self.service.list_jobs()], [senior])
        self.service.verify("https://example.test/unclear", "Synthetic Employer", "Software Engineer",
                            True, "Official posting identifies it as mid-level.", level="mid")
        self.assertEqual({row["job_id"] for row in self.service.list_jobs()}, {senior, unclear})

        self.service.save_profile({"employment": {"experience_years": 12}, "targets": {
            "career_stage": "career_switcher", "relevant_experience_years": 0,
        }}, confirmed=True)
        self.assertEqual({row["job_id"] for row in self.service.list_jobs()}, {junior, entry})

    def test_collection_uses_the_candidate_role_queries(self):
        self.service.save_profile({"targets": {"titles": ["Graduate Accountant"], "career_stage": "fresher"}},
                                  confirmed=True)
        with patch("job24x7.workflow.collect", return_value={}) as fetch:
            self.service.fetch(include_mail=False)
        config = fetch.call_args.args[0]
        source = next(source for source in config["sources"] if source["adapter"] == "himalayas")
        self.assertEqual(source["queries"], ["Graduate Accountant"])
        self.assertEqual(config["candidate_targets"]["career_stage"], "fresher")

    def test_related_titles_respect_cv_skills_punctuation_and_exclusions(self):
        def post(slug, title):
            return self.service.verify(
                f"https://example.test/{slug}", "Example Employer", title, True, "Synthetic official evidence",
                posted_at=(now_utc() - timedelta(hours=1)).isoformat(),
            )["job_id"]

        ai = post("ai", "Senior Software Engineer – Python & AI")
        platform = post("platform", "AI Platform Engineer")
        excluded = post("fwd", "Forward-Deployed AI Engineer")
        unrelated = post("backend", "Software Engineer – Python")
        self.service.save_profile({"targets": {"titles": ["Applied AI Engineer"], "exclude_titles": ["Forward Deployed"]}},
                                  confirmed=True)
        self.assertEqual([job["job_id"] for job in self.service.list_jobs()], [ai])
        self.service.save_profile({"employment": {"skills": ["FastAPI", "RAG"]}}, confirmed=True)
        shortlist = {job["job_id"]: job["title_match"] for job in self.service.list_jobs()}
        self.assertEqual(shortlist, {ai: "suggested", platform: "suggested"})
        self.assertNotIn(excluded, shortlist)
        self.assertNotIn(unrelated, shortlist)
        self.service.save_profile({"targets": {"related_titles": ["AI Platform Engineer"]}}, confirmed=True)
        shortlist = self.service.list_jobs()
        self.assertEqual([(job["job_id"], job["title_match"]) for job in shortlist], [(platform, "related")])
        self.service.save_profile({"targets": {"related_titles": []}}, confirmed=True)
        self.assertEqual(self.service.list_jobs(), [])

    def test_suggested_titles_need_approval_for_preauthorized_applications(self):
        self.profile(submission={"mode": "preauthorized", "allowed_hosts": ["example.test"]})
        self.service.save_profile({"targets": {"titles": ["Applied AI Engineer"]}}, confirmed=True)
        job = self.service.verify(
            "https://example.test/job", "Example Employer", "AI Software Engineer",
            True, "Synthetic original first publication.", posted_at=(now_utc() - timedelta(hours=1)).isoformat(),
        )
        with self.assertRaises(WorkflowError):
            self.service.begin(job["job_id"], job["application_url"], "preauthorized")
        self.service.save_profile({"targets": {"related_titles": ["AI Software Engineer"]}}, confirmed=True)
        attempt = self.service.begin(job["job_id"], job["application_url"], "preauthorized")
        self.assertEqual(attempt["job_id"], job["job_id"])

    def test_dry_run_redacts_values_and_audit_requires_actual_receipt(self):
        self.profile(contact={"email": "synthetic@example.test"})
        job = self.verify_job()
        before = (self.home / "Applications.xlsx").read_bytes()
        dry = self.service.dry_run(job["job_id"], [
            {"id": "email", "label": "Email", "type": "email", "required": True},
            {"id": "auth", "label": "Sponsorship", "type": "text", "required": True},
        ])
        self.assertFalse(dry["ready"])
        self.assertEqual(dry["blocked"][0]["id"], "auth")
        self.assertEqual(dry["answers_available"][0]["id"], "email")
        self.assertNotIn("synthetic@example.test", json.dumps(dry))
        self.assertEqual(self.service.audit(), [])
        self.assertEqual((self.home / "Applications.xlsx").read_bytes(), before)

        attempt = self.reserve(job)
        self.assertEqual(self.service.audit(job["job_id"])[0]["submission"], "reserved")
        self.service.receipt(job["job_id"], attempt["attempt_id"], "confirmation_page", "Synthetic proof")
        record = self.service.audit(job["job_id"])[0]
        self.assertEqual(record["submission"], "confirmed")
        self.assertIn("Synthetic proof", record["proof"])
        self.assertFalse(record["tracker_pending"])

    def test_standalone_search_uses_one_off_titles_and_skips_mail(self):
        self.service.save_profile({"targets": {"titles": ["Data Analyst"], "freshness_hours": 24}}, confirmed=True)
        employer = "https://example.test/role"
        self.service.verify(employer, "Example Employer", "Applied AI Engineer", True, "Synthetic evidence",
                            posted_at=(now_utc() - timedelta(hours=48)).isoformat())
        with patch.object(self.service, "fetch", return_value={"unique_seen_this_run": 1, "sources": []}) as fetch:
            report = self.service.search(["Applied AI Engineer"], hours=168, include_review=True)
        self.assertEqual(report["verified_matches"][0]["application_url"], employer)
        self.assertFalse(fetch.call_args.kwargs["include_mail"])
        self.assertEqual(self.service.profile()["targets"]["titles"], ["Data Analyst"])
        self.assertEqual(self.service.profile()["targets"]["freshness_hours"], 24)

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
