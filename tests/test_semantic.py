import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from job24x7.cli import main
from job24x7.collect_jobs import normalize
from job24x7.profile import WorkflowError
from job24x7.workflow import Workflow

NOW = datetime(2026, 12, 7, 1, tzinfo=UTC)
BOARD = {"adapter": "greenhouse", "slug": "example", "name": "Example board", "company": "Example"}
TITLE = "Senior Product Engineer"
DUTY = "Shipped retrieval pipelines and regression checks for generated responses."
DESCRIPTION = "Own grounded conversational answers and measure factual accuracy before release."


class SemanticTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.work = Workflow(self.root)
        self.work.init()
        self.work.save_profile({
            "targets": {"titles": ["Applied AI Engineer"], "career_stage": "experienced",
                        "freshness_hours": 24, "exclude_titles": ["Forward Deployed"], "relevant_experience_years": 5},
            "contact": {"country": "Germany", "email": "private@example.test"},
            "employment": {"responsibilities": [DUTY]},
            "work_authorization": {"DE": {"authorized": True}},
        }, confirmed=True)
        clock = patch("job24x7.workflow.now_utc", return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def posting(self, number=101, *, title=TITLE, description=DESCRIPTION, location="Remote - Germany",
                age=6, **details):
        raw = {
            "id": number, "title": title, "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{number}",
            "location": {"name": location}, "content": description,
            "first_published": (NOW - timedelta(hours=age)).isoformat(),
        }
        posting = normalize(BOARD, raw, NOW.isoformat())
        self.work.save_job_review({**posting, **details})
        return posting["job_id"], raw

    def assessment(self, candidate, **changes):
        return {
            "job_id": candidate["job_id"], "evidence_key": candidate["evidence_key"], "fit": "strong",
            "explanation": "Both responsibilities involve grounding generated text and testing its factual accuracy.",
            "evidence": [{"cv_duty_id": "duty_1", "job_excerpt": DESCRIPTION}],
            **changes,
        }

    def test_reaches_a_differently_titled_role_and_returns_verified_evidence(self):
        identity, _ = self.posting()
        self.assertEqual(self.work.list_jobs(), [])
        batch = self.work.semantic_candidates()
        self.assertEqual(batch["cv_duties"], {"duty_1": DUTY})
        self.assertNotIn("private@example.test", json.dumps(batch))
        candidate, = batch["candidates"]
        self.assertEqual(candidate["title_match"], "outside_target")
        self.assertEqual(candidate["job_id"], identity)
        result = self.work.review_semantic_matches([self.assessment(candidate)])
        match, = result["matches"]
        self.assertTrue(match["fresh"])
        self.assertEqual(match["eligibility_status"], "eligible")
        self.assertEqual(match["semantic_fit"]["evidence"][0]["cv_duty"], DUTY)
        self.assertEqual(match["semantic_fit"]["evidence"][0]["job_excerpt"], DESCRIPTION)
        self.assertEqual(match["date_evidence_source"], "greenhouse_api")
        self.assertEqual(self.work.list_jobs(), [])

    def test_unresolved_levels_and_eligibility_stay_in_review(self):
        one, _ = self.posting(title="Product Engineer")
        two, _ = self.posting(102, location="Remote - unknown country")
        candidates = self.work.semantic_candidates()["candidates"]
        result = self.work.review_semantic_matches([self.assessment(candidate) for candidate in candidates])
        self.assertEqual(result["matches"], [])
        self.assertEqual({row["job_id"] for row in result["review_leads"]}, {one, two})
        self.assertEqual(self.work.semantic_candidates(eligibility="eligible")["candidates"][0]["job_id"], one)

    def test_hard_exclusions_apply_before_model_review(self):
        excluded = [
            self.posting(title="Senior Forward Deployed Engineer")[0],
            self.posting(102, location="Remote - France")[0],
            self.posting(103, title="Junior Product Engineer")[0],
            self.posting(104, age=25)[0],
            self.posting(105, date_evidence_source=None)[0],
            self.posting(106, open=False)[0],
            self.posting(107, _expiry_date="2026-12-06")[0],
            self.posting(109, minimum_relevant_years=12)[0],
        ]
        applied, _ = self.posting(108)
        excluded.append(applied)
        with self.work.private_db(write=True) as connection:
            connection.execute("INSERT INTO attempts (job_id,attempt_id,data) VALUES (?, 'existing', '{}')", (applied,))
        self.assertEqual(self.work.semantic_candidates()["candidates"], [])
        result = self.work.review_semantic_matches([
            {"job_id": identity, "fit": "strong", "fresh": True, "eligibility_status": "eligible"}
            for identity in excluded
        ])
        self.assertEqual(result["matches"], [])
        self.assertEqual({row["job_id"] for row in result["rejected"]}, set(excluded))

    def test_preserves_an_explicit_title_only_preference(self):
        self.posting()
        title_match, _ = self.posting(102, title="Senior Applied AI Engineer")
        self.work.save_profile({"targets": {"related_titles": []}}, confirmed=True)
        self.assertEqual([row["job_id"] for row in self.work.semantic_candidates()["candidates"]], [title_match])

    def test_needs_confirmed_duties_before_using_a_model(self):
        self.posting()
        self.work.save_profile({"employment": {"responsibilities": [], "skills": ["Python"]}}, confirmed=True)
        batch = self.work.semantic_candidates()
        self.assertEqual(batch["status"], "needs_cv_duties")
        self.assertEqual(batch["candidates"], [])

    def test_loads_metadata_only_posting_after_a_public_detail_check(self):
        identity, raw = self.posting(description="")
        batch = self.work.semantic_candidates()
        self.assertEqual(batch["candidates"], [])
        pending, = batch["needs_job_details"]
        self.assertEqual(pending["job_id"], identity)
        self.assertEqual(pending["greenhouse_posting"], {"board": "example", "posting_id": "101"})
        self.assertNotIn("evidence_key", pending)
        raw["content"] = DESCRIPTION
        with patch("job24x7.workflow.greenhouse_posting", return_value=raw):
            self.work.verify_greenhouse(**pending["greenhouse_posting"])
        ready, = self.work.semantic_candidates(job_ids=[identity])["candidates"]
        self.assertEqual(ready["job_description"], DESCRIPTION)
        self.assertEqual(self.work.review_semantic_matches([self.assessment(ready)])["matches"][0]["job_id"], identity)

    def test_bad_or_absent_citations_cannot_promote_a_role(self):
        self.posting()
        candidate, = self.work.semantic_candidates()["candidates"]
        invalid = [
            [],
            [{"cv_duty_id": "fabricated", "job_excerpt": DESCRIPTION}],
            [{"cv_duty_id": "duty_1", "job_excerpt": "Fabricated requirement about a totally different job."}],
        ]
        for evidence in invalid:
            with self.subTest(evidence=evidence):
                result = self.work.review_semantic_matches([self.assessment(candidate, evidence=evidence)])
                self.assertEqual(result["matches"], [])
                self.assertEqual(len(result["rejected"]), 1)

    def test_evidence_becomes_stale_after_posting_or_cv_changes(self):
        self.posting()
        original, = self.work.semantic_candidates()["candidates"]
        self.posting(description="Build a payments gateway and own its on-call rotation.")
        result = self.work.review_semantic_matches([self.assessment(original)])
        self.assertIn("Evidence changed", result["rejected"][0]["reason"])
        self.posting()
        original, = self.work.semantic_candidates()["candidates"]
        self.work.save_profile({"employment": {"responsibilities": ["Maintained payroll systems."]}}, confirmed=True)
        result = self.work.review_semantic_matches([self.assessment(original)])
        self.assertIn("Evidence changed", result["rejected"][0]["reason"])

    def test_time_window_and_current_eligibility_are_rechecked(self):
        self.posting(age=23)
        original, = self.work.semantic_candidates()["candidates"]
        self.clock.return_value = NOW + timedelta(hours=2)
        result = self.work.review_semantic_matches([self.assessment(original)])
        self.assertEqual(len(result["rejected"]), 1)
        self.assertEqual(result["matches"], [])
        self.clock.return_value = NOW
        self.work.save_profile({"contact": {"country": "United States"}}, confirmed=True)
        result = self.work.review_semantic_matches([self.assessment(original)])
        self.assertEqual(len(result["rejected"]), 1)
        self.assertEqual(result["matches"], [])

    def test_weak_assessments_are_skipped_and_batch_limits_apply(self):
        for number in (101, 102, 103):
            self.posting(number)
        first = self.work.semantic_candidates(limit=2)
        self.assertEqual(first["next_offset"], 2)
        second = self.work.semantic_candidates(limit=2, offset=2)
        self.assertIsNone(second["next_offset"])
        self.assertNotIn(second["candidates"][0], first["candidates"])
        candidate = first["candidates"][0]
        result = self.work.review_semantic_matches([self.assessment(candidate, fit="weak", evidence=[])])
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["skipped"][0]["fit"], "weak")
        with self.assertRaises(WorkflowError):
            self.work.semantic_candidates(limit=21)
        with self.assertRaises(WorkflowError):
            self.work.review_semantic_matches([self.assessment(candidate)] * 2)

    def test_cli_can_supply_candidates_and_validate_a_private_assessment_file(self):
        identity, _ = self.posting()
        with patch("job24x7.cli.print_json") as output:
            self.assertEqual(main(["--home", str(self.root), "semantic-candidates", "--job-id", identity]), 0)
        candidate, = output.call_args.args[0]["candidates"]
        review = self.root / "semantic-assessment.json"
        review.write_text(json.dumps({"assessments": [self.assessment(candidate)], "hours": 24}), encoding="utf-8")
        with patch("job24x7.cli.print_json") as output:
            self.assertEqual(main(["--home", str(self.root), "review-semantic-matches", str(review)]), 0)
        self.assertEqual(output.call_args.args[0]["matches"][0]["job_id"], identity)
