import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from job24x7.cli import main
from job24x7.collect_jobs import normalize, now_utc, open_database, upsert_record
from job24x7.duplicates import duplicate_groups
from job24x7.matching import discovery_targets, match_listing
from job24x7.profile import WorkflowError
from job24x7.workflow import Workflow

TITLE = "Senior Applied AI Engineer"
BOARD = {"adapter": "greenhouse", "slug": "example", "company": "Example", "name": "Example public board"}


def posting(posting_id=101, *, board=BOARD, location="Remote - Germany", description="", **extra):
    url = f"https://job-boards.greenhouse.io/{board['slug']}/jobs/{posting_id}"
    item = {
        "id": posting_id, "title": TITLE, "absolute_url": url, "location": {"name": location},
        "content": description, "first_published": now_utc().isoformat(), **extra,
    }
    return normalize(board, item, now_utc().isoformat())


def classify(post, **profile):
    targets = discovery_targets({"targets": {"titles": ["Applied AI Engineer"]}, **profile})
    return match_listing(post, targets)


class EligibilityTests(unittest.TestCase):
    def test_structured_remote_countries_and_candidate_permissions_are_separate(self):
        job = posting(location="Remote - European Union", description="Visa sponsorship is not offered.")
        result = classify(job, contact={"country": "India"}, work_authorization={"DE": {"authorized": True}})
        self.assertEqual(result["eligibility_status"], "ineligible")
        self.assertEqual(result["eligibility_checks"]["remote_scope"]["scope"], "countries")
        self.assertIn("DE", result["eligibility_checks"]["remote_scope"]["countries"])
        self.assertNotIn("GB", result["eligibility_checks"]["remote_scope"]["countries"])
        self.assertEqual(result["eligibility_checks"]["location"]["status"], "ineligible")

        eligible = classify(
            job, contact={"country": "Germany"}, work_authorization={"DE": {"authorized": True}},
        )
        self.assertEqual(eligible["eligibility_status"], "eligible")
        self.assertEqual(eligible["eligibility_checks"]["work_authorization"]["country"], "DE")
        self.assertEqual(eligible["eligibility_checks"]["sponsorship"]["availability"], "not_available")
        self.assertEqual(eligible["eligibility_checks"]["sponsorship"]["status"], "not_applicable")

    def test_unknown_and_conflicting_sponsorship_do_not_exclude(self):
        profile = {"contact": {"country": "DE"},
                   "work_authorization": {"DE": {"authorized": False, "requires_sponsorship": True}}}
        for text in ("Build Python APIs.",
                     "Visa sponsorship is not available. We can sponsor work visas for some positions."):
            with self.subTest(text=text):
                evaluated = classify(posting(description=text), **profile)
                self.assertEqual(evaluated["eligibility_status"], "unknown")
                self.assertEqual(evaluated["eligibility_checks"]["sponsorship"]["availability"], "unknown")
        unavailable = classify(posting(description="We cannot provide visa sponsorship."), **profile)
        self.assertEqual(unavailable["eligibility_status"], "ineligible")
        self.assertEqual(unavailable["eligibility_checks"]["sponsorship"]["availability"], "not_available")
        self.assertIn("cannot provide visa sponsorship", unavailable["eligibility_checks"]["sponsorship"]["evidence"])

    def test_existing_authorization_resolves_separately_from_sponsorship(self):
        job = posting(description="Applicants must already be authorized to work. Visa sponsorship is available.")
        profile = {"contact": {"country": "DE"},
                   "work_authorization": {"DE": {"authorized": False, "requires_sponsorship": True}}}
        result = classify(job, **profile)
        self.assertEqual(result["eligibility_status"], "ineligible")
        self.assertEqual(result["eligibility_checks"]["sponsorship"]["availability"], "available")
        self.assertTrue(result["eligibility_checks"]["work_authorization"]["employer_requires_existing"])
        self.assertEqual(result["eligibility_checks"]["work_authorization"]["status"], "ineligible")

    def test_geography_keeps_ambiguous_state_codes_and_large_regions_unknown(self):
        profile = {"contact": {"country": "Canada"}, "work_authorization": {"CA": {"authorized": True}}}
        for location in ("San Francisco, CA", "Remote - APAC", "Remote"):
            with self.subTest(location=location):
                result = classify(posting(location=location), **profile)
                self.assertEqual(result["eligibility_status"], "unknown")
                self.assertEqual(result["eligibility_checks"]["location"]["hiring_countries"], [])
        result = classify(posting(location="Remote - United States or Canada"), **profile)
        self.assertEqual(result["eligibility_status"], "eligible")
        self.assertEqual(result["eligibility_checks"]["evaluated_country"], "CA")
        self.assertEqual(result["eligibility_checks"]["location"]["hiring_countries"], ["CA", "US"])

    def test_general_global_language_and_worldwide_exceptions_are_unknown(self):
        profile = {"contact": {"country": "United States"}, "work_authorization": {"US": {"authorized": True}}}
        samples = [
            posting(location="Remote", description="We serve customers worldwide."),
            posting(location="Remote worldwide except the United States"),
        ]
        for job in samples:
            with self.subTest(location=job["location"]):
                result = classify(job, **profile)
                self.assertEqual(result["eligibility_status"], "unknown")
                self.assertEqual(result["eligibility_checks"]["remote_scope"]["scope"], "unknown")

    def test_unreadable_offsets_keep_mixed_timezone_requirements_unknown(self):
        item = {
            "title": TITLE, "companyName": "Example", "applicationLink": "https://example.test/global",
            "locationRestrictions": [], "timezoneRestrictions": ["UTC+05:30", "US business hours"],
        }
        job = normalize({"adapter": "himalayas", "name": "Example"}, item, now_utc().isoformat())
        result = classify(job, contact={"country": "DE", "utc_offset_hours": 0})
        self.assertEqual(result["eligibility_checks"]["timezone"]["status"], "unknown")
        self.assertEqual(result["eligibility_checks"]["timezone"]["allowed_utc_offsets"], [5.5])

    def test_preferred_location_and_mode_are_independent_of_fit(self):
        job = posting(location="Berlin, Germany (Hybrid with remote days)")
        profile = {
            "targets": {"titles": ["Applied AI Engineer"], "location_countries": ["FR"]},
            "contact": {"country": "Germany"}, "preferences": {"remote": True, "hybrid": False},
            "work_authorization": {"DE": {"authorized": True}},
        }
        result = classify(job, **profile)
        self.assertEqual(result["eligibility_status"], "ineligible")
        self.assertEqual(result["eligibility_checks"]["location"]["status"], "ineligible")
        self.assertEqual(result["eligibility_checks"]["work_mode"]["status"], "ineligible")
        self.assertEqual(result["match_evidence"]["role"]["score"], 100)

    def test_unspecified_work_preference_is_not_a_rejection(self):
        result = classify(
            posting(location="Berlin, Germany (Hybrid)"),
            contact={"country": "Germany"}, preferences={"remote": True},
            work_authorization={"DE": {"authorized": True}},
        )
        self.assertEqual(result["eligibility_status"], "unknown")
        self.assertEqual(result["eligibility_checks"]["work_mode"]["status"], "unknown")
        self.assertEqual(result["eligibility_checks"]["work_mode"]["mode"], "hybrid")

    def test_worldwide_feed_keeps_offset_restriction(self):
        item = {
            "title": TITLE, "companyName": "Global Example", "applicationLink": "https://example.test/global",
            "locationRestrictions": [], "timezoneRestrictions": ["UTC+05:30"],
            "description": "We welcome international applicants. No relocation support.",
        }
        job = normalize({"adapter": "himalayas", "name": "Example remote"}, item, now_utc().isoformat())
        candidate = {"contact": {"country": "India", "utc_offset_hours": 0},
                     "work_authorization": {"IN": {"authorized": True}}}
        result = classify(job, **candidate)
        self.assertEqual(result["eligibility_status"], "ineligible")
        checks = result["eligibility_checks"]
        self.assertEqual(checks["remote_scope"]["scope"], "worldwide")
        self.assertEqual(checks["timezone"]["status"], "ineligible")
        self.assertEqual(checks["international_candidates"]["availability"], "available")
        self.assertEqual(checks["relocation"]["availability"], "not_available")

        candidate["contact"]["utc_offset_hours"] = 5.5
        job["location"] = "Germany only"
        job["_description"] = "Candidates must be based in Germany."
        countries = classify(job, **candidate)["eligibility_checks"]["location"]
        self.assertEqual(countries["hiring_countries"], ["DE"])
        self.assertEqual(countries["status"], "ineligible")


class FitTests(unittest.TestCase):
    def test_alt_skill_names_cited_duties_and_unconfirmed_requirements(self):
        job = posting(description=(
            "<p>Build retrieval-augmented generation services with Python.</p>"
            "<p>Requirements: Kubernetes.</p><p>Rust is preferred.</p>"
            "<p>At least 4 years of relevant professional experience.</p>"
        ))
        result = classify(
            job, targets={"titles": ["Applied AI Engineer"], "relevant_experience_years": 5, "levels": ["senior"]},
            employment={"skills": ["RAG", "Python"], "responsibilities": ["Building RAG services"]},
        )
        parts = result["match_evidence"]
        self.assertEqual(parts["role"]["evidence"], [{"listing": TITLE, "candidate": "Applied AI Engineer"}])
        matches = {item["candidate"]: item["listing"] for item in parts["skills"]["evidence"]}
        self.assertIn("retrieval-augmented generation", matches["RAG"])
        gaps = [part["skill"] for part in parts["skills"]["unconfirmed_required"]]
        self.assertEqual(gaps, ["kubernetes"])
        self.assertIn("services", parts["responsibilities"]["evidence"][0]["listing"])
        self.assertEqual(parts["experience"]["required_years"], 4)
        self.assertEqual(parts["experience"]["confirmed_years"], 5)
        self.assertEqual(result["match_coverage"], 100)
        self.assertGreater(result["match_score"], 50)

    def test_requirements_sections_preserve_alternatives_and_preferred_skills(self):
        job = posting(description=(
            "<h3>Requirements</h3><ul><li>Kubernetes deployment</li>"
            "<li>Python or Java</li></ul><h3>Preferred</h3><ul><li>Rust</li></ul>"
        ))
        result = classify(job, employment={"skills": ["Python"]})
        self.assertEqual(
            [gap["skill"] for gap in result["match_evidence"]["skills"]["unconfirmed_required"]],
            ["kubernetes"],
        )

    def test_title_alone_reports_partial_coverage_and_skips_skill_specific_years(self):
        result = classify(posting(description="At least 8 years of professional experience with Kubernetes."))
        self.assertEqual(result["match_score"], 30)
        self.assertEqual(result["match_coverage"], 30)
        self.assertIsNone(result["minimum_relevant_years"])
        self.assertIsNone(result["match_evidence"]["skills"]["score"])

    def test_scope_and_fit_dimensions_do_not_leak_candidate_contact(self):
        result = classify(posting(), contact={"country": "Germany", "email": "private@example.test"},
                          employment={"skills": ["Python"]})
        self.assertNotIn("private@example", json.dumps(result))
        self.assertIsNone(result["match_evidence"]["skills"]["score"])


class DiscoveryIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Workflow(Path(temporary.name))
        self.work.init()
        self.discovery = self.work.home / "discovery"
        self.discovery.mkdir()
        self.database = closing(open_database(self.discovery / "state.sqlite3"))
        self.connection = self.database.__enter__()
        self.addCleanup(self.database.__exit__, None, None, None)

    def store(self, job):
        with self.connection:
            return upsert_record(self.connection, job, now_utc().isoformat())

    def test_saved_authorization_filters_the_fresh_shortlist_and_cli(self):
        no_visa = self.store(posting(101, description="No visa sponsorship."))
        unknown = self.store(posting(102, description="Build Python services."))
        self.work.save_profile({
            "targets": {"titles": ["Applied AI Engineer"], "location_countries": ["Germany"]},
            "contact": {"country": "Germany"},
            "work_authorization": {"Germany": {"authorized": False, "requires_sponsorship": True}},
        }, confirmed=True)
        self.assertEqual(self.work.profile()["targets"]["location_countries"], ["DE"])
        shortlist = self.work.list_jobs(hours=24)
        self.assertEqual([item["job_id"] for item in shortlist], [unknown["job_id"]])
        self.assertTrue(shortlist[0]["fresh"])
        self.assertEqual(shortlist[0]["eligibility_status"], "unknown")
        self.assertEqual(self.work.list_jobs(eligibility="eligible"), [])
        with patch("job24x7.cli.print_json") as output:
            self.assertEqual(main(["--home", str(self.work.home), "list", "--scope", "all", "--eligibility", "ineligible"]), 0)
        self.assertEqual([item["job_id"] for item in output.call_args.args[0]], [no_visa["job_id"]])
        with self.assertRaises(WorkflowError):
            self.work.save_profile({"work_authorization": {"Germany": {"authorized": "yes"}}}, confirmed=True)
        self.work.save_profile({"work_authorization": {"DE": {"authorized": True, "requires_sponsorship": False}}},
                               confirmed=True)
        self.assertEqual(len(self.work.list_jobs(eligibility="eligible")), 2)

    def test_country_alias_update_preserves_an_existing_authorization_fact(self):
        profile = self.work.profile()
        profile["work_authorization"] = {"Germany": {"authorized": False}}
        self.work.profile_file.write_text(json.dumps(profile), encoding="utf-8")
        self.work.save_profile({"work_authorization": {"DE": {"requires_sponsorship": True}}}, confirmed=True)
        self.assertEqual(self.work.profile()["work_authorization"],
                         {"DE": {"authorized": False, "requires_sponsorship": True}})
        self.assertIn("work_authorization.DE.authorized", self.work.profile_status()["known_fields"])

    def test_evidence_ranks_within_an_existing_title_tier(self):
        strong = self.store(posting(101, description="Build retrieval-augmented generation services with Python."))
        sparse = self.store(posting(102))
        self.work.save_profile({"targets": {"titles": ["Applied AI Engineer"]},
                                "employment": {"skills": ["Python", "RAG"]}}, confirmed=True)
        jobs = self.work.list_jobs()
        self.assertEqual([job["job_id"] for job in jobs], [strong["job_id"], sparse["job_id"]])
        self.assertGreater(jobs[0]["match_score"], jobs[1]["match_score"])
        self.assertEqual(self.work.show(strong["job_id"])["match_evidence"], jobs[0]["match_evidence"])

    def test_provider_posting_id_reconciles_a_changed_hosted_url_and_preserves_notes(self):
        first = self.store(posting(101))
        first["notes"] = "Candidate note."
        self.connection.execute("UPDATE opportunities SET payload=? WHERE job_id=?",
                                (json.dumps(first), first["job_id"]))
        second = self.store(posting(101, absolute_url="https://example.test/careers/renamed-posting"))
        self.assertEqual(second["job_id"], first["job_id"])
        self.assertEqual(second["ats_posting_id"], "101")
        self.assertEqual(second["notes"], first["notes"])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)
        payload = {
            "id": 101, "title": TITLE, "company_name": "Example", "location": {"name": "Remote - Germany"},
            "first_published": now_utc().isoformat(), "absolute_url": "https://example.test/careers/current-posting",
        }
        with patch("job24x7.workflow.greenhouse_posting", return_value=payload):
            result = self.work.verify_greenhouse("example", "101")
        self.assertEqual(result["job_id"], first["job_id"])
        self.assertEqual(len(self.work.list_jobs("all")), 1)
        self.assertEqual(result["date_evidence_source"], "greenhouse_api")

    def test_regional_variants_with_shared_apply_url_preserve_individual_records(self):
        shared = "https://example.test/careers/common-form"
        germany = self.store(posting(
            101, location="Remote - Germany", title=TITLE + " - Germany",
            absolute_url=shared, requisition_id="DE-17", employment_type="Full time",
        ))
        india = self.store(posting(
            102, location="Remote - India", title=TITLE + " - India",
            absolute_url=shared, requisition_id="IN-17", employment_type="Contract",
        ))
        self.assertNotEqual(germany["job_id"], india["job_id"])
        listing = self.work.list_jobs("all")
        self.assertEqual(len(listing), 2)
        group = listing[0]["duplicate_group"]
        self.assertEqual(group, listing[1]["duplicate_group"])
        self.assertEqual(group, self.work.show(india["job_id"])["duplicate_group"])
        self.assertEqual(group["kind"], "variants")
        self.assertIn("hiring_countries", group["different_fields"])
        self.assertIn("ats_posting_id", group["different_fields"])
        self.assertIn("requisition_id", group["different_fields"])
        self.assertIn("employment_type", group["different_fields"])

        rerun = self.store(posting(102, location="Remote - India", absolute_url=shared, requisition_id="IN-17"))
        self.assertEqual(rerun["job_id"], india["job_id"])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 2)

    def test_equal_provider_ids_on_different_boards_do_not_merge(self):
        first = self.store(posting(101))
        second = self.store(posting(101, board={**BOARD, "slug": "other"}))
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertEqual(len(self.work.list_jobs("all")), 2)

    def test_near_duplicate_group_is_stable_and_keeps_url_only_records(self):
        description = "Build secure Python services, deploy new components, operate production systems and maintain reliable integrations."
        jobs = [
            {"job_id": f"job_{i}", "company": "Example", "title": "Senior Engineer",
             "application_url": f"https://example.test/jobs/{i}",
             "location": "Berlin, Germany", "_description": description} for i in (1, 2)
        ]
        groups = duplicate_groups(jobs)
        self.assertEqual(groups, duplicate_groups(list(reversed(jobs))))
        self.assertEqual(groups["job_1"], groups["job_2"])
        self.assertEqual(groups["job_1"]["kind"], "possible_duplicates")
        self.assertIn("description_overlap", groups["job_1"]["signals"])
