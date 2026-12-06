import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from job24x7 import collect_jobs as collector
from job24x7 import source_http, workbook_import


class CollectorTests(unittest.TestCase):
    def setUp(self):
        test_area = Path(__file__).resolve().parent / ".tmp"
        test_area.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=test_area)
        self.root = Path(self.temp.name)
        self.source = {"name": "Himalayas", "adapter": "himalayas", "country_name": "India", "timezone_offset": 5.5}
        self.item = {"title": "Python Backend Engineer", "companyName": "Example", "applicationLink": "https://example.invalid/jobs/1?utm_source=api", "guid": "https://example.invalid/jobs/1", "description": "Python, FastAPI, PostgreSQL and Docker", "locationRestrictions": [], "timezoneRestrictions": [5.5]}

    def tearDown(self):
        self.assertTrue(self.root.resolve().is_relative_to(Path(__file__).resolve().parent / ".tmp"))
        self.temp.cleanup()

    def test_tracking_parameters_do_not_create_duplicate_identity(self):
        first = collector.stable_id("https://example.test/jobs/1?utm_source=a", "one", "1")
        second = collector.stable_id("https://example.test/jobs/1?utm_source=b", "two", "99")
        self.assertEqual(first, second)
        self.assertNotEqual(first, collector.stable_id("https://example.test/jobs/2", "one", "1"))
        self.assertNotEqual(collector.canonical_url("https://example.test/jobs?jobId=1&utm_source=x"), collector.canonical_url("https://example.test/jobs?jobId=2&utm_source=x"))

    def test_lever_and_ashby_application_variants_deduplicate(self):
        self.assertEqual(collector.canonical_url("https://jobs.lever.co/acme/abc/apply"), collector.canonical_url("https://jobs.lever.co/acme/abc"))
        self.assertEqual(collector.canonical_url("https://jobs.ashbyhq.com/acme/abc/application"), collector.canonical_url("https://jobs.ashbyhq.com/acme/abc"))

    def test_rerun_preserves_first_found_and_manual_fields(self):
        db = collector.open_database(self.root / "state.db")
        record = collector.normalize(self.source, self.item, "2026-11-11T10:00:00+00:00")
        collector.upsert_record(db, record, "2026-11-11")
        collector.import_manual_statuses(db, [{"job_id": record["job_id"], "application_status": "Applied", "followup_status": "Sent", "date_applied": "2026-11-11", "followup_due": "2026-11-18", "notes": "Human note"}])
        later = collector.normalize(self.source, self.item, "2026-11-12T10:00:00+00:00")
        saved = collector.upsert_record(db, later, "2026-11-12")
        self.assertEqual(saved["first_found"], "2026-11-11")
        self.assertEqual(saved["last_seen"], "2026-11-12")
        self.assertEqual(saved["application_status"], "Applied")
        self.assertEqual(saved["followup_status"], "Sent")
        self.assertEqual(saved["followup_due"], "2026-11-18")
        self.assertEqual(saved["notes"], "Human note")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)
        db.close()

    def test_same_title_different_job_urls_remain_separate(self):
        db = collector.open_database(self.root / "state.db")
        for value in ("a", "b"):
            record = collector.normalize(self.source, dict(self.item, applicationLink="https://example.invalid/" + value, guid="https://example.invalid/" + value), "2026-11-11")
            collector.upsert_record(db, record, "2026-11-11")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 2)
        db.close()

    def test_scalar_and_dictionary_restrictions_and_zero_offset(self):
        self.assertEqual(collector.values_list({"name": "India"}), ["India"])
        self.assertEqual(collector.values_list([{"code": "IN"}, "United States"]), ["IN", "United States"])
        self.assertEqual(collector.values_list(0), [0])
        self.assertEqual(collector.utc_offset("UTC+05:30"), 5.5)
        self.assertEqual(collector.utc_offset({"offset": 0}.get("offset")), 0)
        countries, offsets, result = collector.assess_eligibility("Remote", "Remote", {"name": "India"}, [{"offset": 0}], True, offset=5.5)
        self.assertEqual(countries, "India")
        self.assertEqual(offsets, "UTC+00:00")
        self.assertEqual(result, "Timezone restricted; review")

    def test_empty_country_list_does_not_override_timezone(self):
        row = collector.normalize(self.source, dict(self.item, timezoneRestrictions=[3.5]), "2026-11-11")
        self.assertEqual(row["eligibility"], "Timezone restricted; review")
        self.assertEqual(row["priority"], "Review")

    def test_missing_restrictions_are_unknown(self):
        item = {key: value for key, value in self.item.items() if key not in {"locationRestrictions", "timezoneRestrictions"}}
        row = collector.normalize(self.source, item, "2026-11-11")
        self.assertEqual(row["country_restrictions"], "Not stated")
        # A missing field does not establish a worldwide hiring signal.
        self.assertEqual(row["eligibility"], "Unknown; review employer")

    def test_explicit_country_restrictions_are_not_worldwide(self):
        row = collector.normalize(self.source, dict(self.item, locationRestrictions="United States, Canada"), "2026-11-11")
        self.assertEqual(row["eligibility"], "Location restricted; review relocation")
        remotive = collector.normalize({"name": "Remotive", "adapter": "remotive", "country_name": "India"}, {"title": "Python Engineer", "company_name": "A", "url": "https://remotive.com/jobs/123", "candidate_required_location": "USA only", "description": "Python"}, "2026-11-11")
        self.assertEqual(remotive["eligibility"], "Location restricted; review relocation")

    def test_visa_and_relocation_negation(self):
        for wording in ("No visa sponsorship", "Visa sponsorship is not available", "We do not provide visa sponsorship", "We cannot sponsor work visas"):
            self.assertEqual(collector.evidence_flag(wording, "visa"), "No", wording)
        self.assertEqual(collector.evidence_flag("Visa sponsorship is available", "visa"), "Yes (listing text; verify)")
        self.assertEqual(collector.evidence_flag("Do you need visa sponsorship?", "visa"), "Unknown")
        self.assertEqual(collector.evidence_flag("Board tags: visa sponsorship", "visa"), "Unknown")
        self.assertEqual(collector.evidence_flag("No relocation support", "relocation"), "No")
        self.assertEqual(collector.evidence_flag("Comprehensive relocation assistance", "relocation"), "Yes (listing text; verify)")

    def test_sponsored_tag_does_not_imply_positive_visa_evidence(self):
        row = collector.normalize({"name": "Arbeitnow", "adapter": "arbeitnow"}, {"title": "Python Developer", "company_name": "A", "url": "https://arbeitnow.com/jobs/a", "location": "Berlin", "tags": ["visa sponsorship"], "description": "Python developer"}, "2026-11-11")
        self.assertEqual(row["visa_sponsorship"], "Unknown")

    def test_profiles_can_target_any_role_and_match_only_configured_skills(self):
        item = dict(self.item, title="Sales Executive", description="Salesforce and Docker")
        unfiltered = collector.normalize(self.source, item, "2026-11-11")
        self.assertEqual(unfiltered["relevance"], "Relevant")
        self.assertEqual(unfiltered["matched_skills"], "")
        source = {**self.source, "role_terms": ["Sales Executive"], "candidate_skills": ["Salesforce", "Negotiation"]}
        selected = collector.normalize(source, item, "2026-11-11")
        self.assertEqual(selected["priority"], "High")
        self.assertEqual(selected["matched_skills"], "Salesforce")
        source["exclude_terms"] = ["Sales Executive"]
        self.assertEqual(collector.normalize(source, item, "2026-11-11")["relevance"], "Excluded")

    def test_source_response_respects_a_bounded_read(self):
        with patch.object(source_http, "MAX_RESPONSE_BYTES", 8):
            stream = io.BytesIO(b"x" * 100)
            with self.assertRaisesRegex(ValueError, "response exceeds"):
                source_http.read_bounded_json(stream)
            self.assertEqual(stream.tell(), 9)
            self.assertEqual(source_http.read_bounded_json(io.BytesIO(b"[]")), [])

    def test_tracker_xml_rejects_dtd_and_large_members(self):
        path = self.root / "bad.xlsx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("xl/workbook.xml", "<!DOCTYPE x [<!ENTITY a 'bad'>]><x>&a;</x>")
        with self.assertRaisesRegex(ValueError, "DTDForbidden"):
            collector.workbook_rows(path)
        with patch.object(workbook_import, "MAX_XML_BYTES", 8):
            with self.assertRaisesRegex(ValueError, "XML member exceeds"):
                collector.workbook_rows(path)

    def test_csv_formula_injection_protection(self):
        for value in ("=HYPERLINK(\"x\")", "+SUM(1,2)", "-1+2", "@SUM(A1)", "\t=1", "  =1"):
            self.assertTrue(collector.csv_safe(value).startswith("'"))
        self.assertEqual(collector.csv_safe("https://example.test"), "https://example.test")
        self.assertEqual(collector.csv_safe("2026-11-11"), "2026-11-11")

    def test_schema_failure_is_not_a_healthy_zero(self):
        with self.assertRaises(collector.SourceError):
            collector.extract_items("remotive", {"message": "blocked"})
        self.assertEqual(collector.extract_items("remotive", {"jobs": []}), [])

    def test_bundled_boards_enable_for_existing_configs_and_respect_overrides(self):
        configured = self.root / "sources.json"
        disabled = {"name": "My Nearform Board", "adapter": "greenhouse", "slug": "nearform", "enabled": False}
        payload = {"sources": [disabled]}
        configured.write_text(json.dumps(payload), encoding="utf-8-sig")
        merged = collector.load_source_config(configured)["sources"]
        self.assertEqual({item["adapter"] for item in merged},
                         {"greenhouse", "lever", "workable", "smartrecruiters", "ashby"})
        self.assertEqual([item for item in merged if item["slug"] == "nearform"], [disabled])
        self.assertTrue(any(item["slug"] == "grafanalabs" for item in merged))
        payload["include_default_boards"] = False
        configured.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(collector.load_source_config(configured)["sources"], [disabled])

    def test_greenhouse_first_publication_is_the_only_qualifying_date(self):
        source = {"name": "Employer", "adapter": "greenhouse", "slug": "employer", "include_content": False}
        now = collector.now_utc()
        item = {"id": 123, "title": "AI Software Engineer", "absolute_url": "https://example.test/job",
                "updated_at": now.isoformat()}
        missing = collector.normalize(source, item, now.isoformat())
        self.assertEqual(missing["posted_basis"], "unknown")
        self.assertFalse(collector.is_fresh(missing, 168, now))
        self.assertNotIn("date_evidence_url", missing)

        dated = collector.normalize(source, dict(item, first_published=(now - timedelta(days=2)).isoformat()), now.isoformat())
        self.assertFalse(collector.is_fresh(dated, 24, now))
        self.assertTrue(collector.is_fresh(dated, 168, now))
        self.assertEqual(dated["date_evidence_url"], "https://boards-api.greenhouse.io/v1/boards/employer/jobs/123")
        self.assertEqual(list(collector.endpoint_urls(source)), ["https://boards-api.greenhouse.io/v1/boards/employer/jobs"])

    def test_public_workable_and_smartrecruiters_adapters_keep_reported_dates_as_leads(self):
        now = collector.now_utc().isoformat()
        workable = {"name": "Netguru", "adapter": "workable", "slug": "netguru", "company": "Netguru"}
        self.assertEqual(list(collector.endpoint_urls(workable)),
                         ["https://apply.workable.com/api/v1/widget/accounts/netguru?details=true"])
        first = {"title": "Data Analyst", "shortcode": "SYNTHETIC", "state": "published",
                 "url": "https://apply.workable.com/netguru/j/SYNTHETIC/", "published_on": now}
        self.assertEqual(collector.extract_items("workable", {"jobs": [first]}), [first])
        published = collector.normalize(workable, first, now)
        self.assertEqual(published["posted_basis"], "source_published")
        self.assertFalse(collector.is_fresh(published, 168))
        self.assertIsNone(collector.normalize(workable, {**first, "state": "draft"}, now))

        smart = {"name": "Bosch", "adapter": "smartrecruiters", "slug": "BoschGroup", "max_pages": 2}
        second = {"id": "1234", "name": "Graduate Data Analyst", "visibility": "PUBLIC",
                  "releasedDate": now, "location": {"city": "London", "country": "GB", "remote": True}}
        self.assertEqual(collector.extract_items("smartrecruiters", {"content": [second]}), [second])
        released = collector.normalize(smart, second, now)
        self.assertEqual(released["application_url"], "https://jobs.smartrecruiters.com/BoschGroup/1234")
        self.assertEqual(released["posted_basis"], "source_released")
        self.assertFalse(collector.is_fresh(released, 168))
        self.assertTrue(list(collector.endpoint_urls(smart))[1].endswith("limit=50&offset=50"))

    def test_source_health_distinguishes_http_error_from_empty(self):
        config = {"sources": [{"name": "Remotive", "adapter": "remotive"}]}
        with patch.object(collector.Fetcher, "get", side_effect=collector.SourceError("HTTP 429")):
            failed = collector.collect(config, self.root / "failed")
        with patch.object(collector.Fetcher, "get", return_value=({"jobs": []}, "cached", "2026-11-11T00:00:00+00:00", "")):
            empty = collector.collect(config, self.root / "empty")
        self.assertEqual(failed["sources"][0]["status"], "error")
        self.assertIn("429", failed["sources"][0]["error"])
        self.assertEqual(empty["sources"][0]["status"], "success-empty")

    def test_offline_exports_all_and_excluded_without_touching_live(self):
        output = self.root / "offline"
        result = collector.collect({"candidate_targets": {"exclude_titles": ["Sales"]}}, output, offline=True)
        self.assertEqual(result["total_stored"], 3)
        self.assertEqual(result["relevant"], 2)
        self.assertEqual(result["excluded"], 1)
        self.assertEqual(len(json.loads((output / "all-discoveries.json").read_text())), 3)
        self.assertEqual(len(json.loads((output / "discovery.json").read_text())), 2)
        self.assertEqual(len(json.loads((output / "excluded.json").read_text())), 1)
        with self.assertRaises(ValueError):
            collector.collect({"sources": []}, output, offline=False)
        live = self.root / "live"
        live.mkdir()
        (live / "state.sqlite3").write_bytes(b"not touched")
        with self.assertRaises(ValueError):
            collector.collect({}, live, offline=True)
        self.assertEqual((live / "state.sqlite3").read_bytes(), b"not touched")

    def test_xlsx_import_finds_header_and_converts_numeric_dates(self):
        xlsx = self.root / "tracker.xlsx"
        with zipfile.ZipFile(xlsx, "w") as archive:
            archive.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Opportunities" sheetId="1" r:id="rId1"/></sheets></workbook>')
            archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="worksheet"/></Relationships>')
            archive.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Job tracker</t></is></c></row><row r="4"><c r="A4" t="inlineStr"><is><t>Job ID</t></is></c><c r="B4" t="inlineStr"><is><t>Company</t></is></c><c r="C4" t="inlineStr"><is><t>Application status</t></is></c><c r="D4" t="inlineStr"><is><t>Date applied</t></is></c><c r="E4" t="inlineStr"><is><t>Notes</t></is></c></row><row r="5"><c r="A5" t="inlineStr"><is><t>job_test</t></is></c><c r="B5" t="inlineStr"><is><t>Example</t></is></c><c r="C5" t="inlineStr"><is><t>Applied</t></is></c><c r="D5"><v>46337</v></c></row></sheetData></worksheet>')
        rows = collector.workbook_rows(xlsx)
        self.assertEqual(rows[0]["job_id"], "job_test")
        self.assertEqual(rows[0]["application_status"], "Applied")
        self.assertRegex(rows[0]["date_applied"], r"2026-\d\d-\d\d")
        self.assertEqual(rows[0]["notes"], "")

    def test_reviewed_seed_links_merge_board_and_official_urls(self):
        db = collector.open_database(self.root / "aliases.db")
        original = collector.normalize({"adapter": "arbeitnow", "name": "Arbeitnow"}, {"title": "Python Engineer", "company_name": "Example", "url": "https://arbeitnow.com/jobs/example/1", "location": "Germany", "description": "Python"}, "2026-11-11")
        collector.upsert_record(db, original, "2026-11-11")
        collector.import_manual_statuses(db, [{"job_id": original["job_id"], "application_status": "Applied", "notes": "Keep this human note"}])
        seed_path = self.root / "seeds.json"
        seed_path.write_text(json.dumps({"verified_on": "2026-11-11", "jobs": [{"company_name": "Example", "job_title": "Python Engineer", "application_url": "https://jobs.ashbyhq.com/example/abc/application", "source_url": "https://arbeitnow.com/jobs/example/1", "source": "Verified employer redirect", "date_found": "2026-11-11", "date_verified": "2026-11-11", "skills_match": "Python", "notes": "Seed note"}]}))
        collector.import_seeds(db, seed_path)
        official = collector.normalize({"name": "Example careers", "adapter": "ashby", "company": "Example"}, {"title": "Python Engineer", "applyUrl": "https://jobs.ashbyhq.com/example/abc/application", "jobUrl": "https://jobs.ashbyhq.com/example/abc", "isListed": True, "isRemote": True, "descriptionPlain": "Python", "location": "Global Remote"}, "2026-11-12")
        result = collector.upsert_record(db, official, "2026-11-12")
        self.assertEqual(result["job_id"], original["job_id"])
        self.assertEqual(result["application_status"], "Applied")
        self.assertEqual(result["notes"], "Keep this human note")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0], 1)
        db.close()

    def test_expired_feed_records_are_excluded_without_erasing_history(self):
        config = {"sources": [{"name": "Himalayas", "adapter": "himalayas", "queries": ["python"]}]}
        expired = dict(self.item, expiryDate=1000)
        with patch.object(collector.Fetcher, "get", return_value=({"jobs": [expired]}, "cached", "2026-11-11T00:00:00+00:00", "")):
            summary = collector.collect(config, self.root / "expired")
        self.assertEqual(summary["total_stored"], 1)
        self.assertEqual(summary["relevant"], 0)
        self.assertEqual(summary["excluded"], 1)
        exported = json.loads((self.root / "expired" / "all-discoveries.json").read_text())[0]
        self.assertEqual(exported["application_status"], "New")
        self.assertIn("expired", exported["relevance_reason"])

    def test_fresh_cache_does_not_request_network(self):
        fetcher = collector.Fetcher(self.root / "cache")
        url = "https://example.test/jobs"
        import hashlib
        filename = hashlib.sha256(url.encode()).hexdigest() + ".json"
        (self.root / "cache" / filename).write_text(json.dumps({"fetched_at": collector.now_utc().isoformat(), "data": {"jobs": []}}))
        with patch.object(source_http, "open_source", side_effect=AssertionError("Network must not run")):
            data, mode, timestamp, warning = fetcher.get(url)
        self.assertEqual(mode, "cached")
        self.assertEqual(data, {"jobs": []})

    def test_long_429_backoff_stops_without_sleep_loop(self):
        from urllib.error import HTTPError
        error = HTTPError("https://example.test/jobs", 429, "Too Many Requests", {"Retry-After": "120"}, None)
        fetcher = collector.Fetcher(self.root / "cache")
        with patch.object(source_http, "open_source", side_effect=error), patch.object(source_http.time, "sleep") as sleep:
            with self.assertRaises(collector.SourceError) as raised:
                fetcher.get("https://example.test/jobs")
        sleep.assert_not_called()
        self.assertIn("stopped", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
