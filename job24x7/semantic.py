"""Prepare and validate evidence packets for a host agent's semantic review."""

import hashlib
import json

from .collect_jobs import is_fresh
from .matching import match_listing, visible_for_discovery
from .profile import WorkflowError

MAX_BATCH_SIZE = 20
DEFAULT_BATCH_SIZE = 10
MAX_POSTING_CHARS = 5000
FIT_LEVELS = ("strong", "related", "weak", "insufficient_evidence")


def cv_duties(targets):
    """Return only the candidate-confirmed responsibilities used in the review."""
    duties = targets["fit_profile"]["responsibilities"]
    facts = dict.fromkeys(" ".join(value.split())[:400] for value in duties if isinstance(value, str) and value.strip())
    return {f"duty_{number}": fact for number, fact in enumerate(list(facts)[:24], 1)}


def semantic_candidate(job, targets, duties, hours, eligibility, attempts, now, *, include_missing_details=False):
    """Establish deterministic gates before giving a posting to the model."""
    if not visible_for_discovery(job, attempts, now) or not is_fresh(job, hours, now):
        return None
    description = (job.get("_description") or "")[:MAX_POSTING_CHARS].strip()
    if not description and not include_missing_details:
        return None
    job = match_listing(job, targets)
    if job["title_match"] == "excluded" or job["experience_fit"] == "outside_target":
        return None
    if targets.get("related_titles") == [] and job["title_match"] == "outside_target":
        return None
    if job["eligibility_status"] == "ineligible" or (description and eligibility and job["eligibility_status"] != eligibility):
        return None
    candidate = {key: job.get(key) for key in (
        "job_id", "title", "company", "application_url", "location", "work_mode", "open", "posted_at", "posted_basis",
        "date_evidence_url", "date_evidence_source", "title_match", "experience_fit", "experience_reason",
        "minimum_relevant_years", "eligibility_status", "match_score",
    )}
    if not description:
        # is_fresh already validated this provider's evidence URL.
        board, _, posting_id = candidate["date_evidence_url"].rsplit("/", 3)[1:]
        candidate["greenhouse_posting"] = {"board": board, "posting_id": posting_id}
        return candidate

    candidate["job_description"] = description
    payload = json.dumps([candidate, duties, hours, eligibility, targets], sort_keys=True, separators=(",", ":"))
    candidate["evidence_key"] = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return candidate


def ranking_key(candidate):
    # Give unseen title variants room in the bounded review batch.
    return (
        candidate["title_match"] == "outside_target",
        candidate["eligibility_status"] == "eligible",
        candidate["match_score"] or 0,
        candidate["posted_at"],
        candidate["job_id"],
    )


def validate_assessment(candidate, duties, assessment):
    """Check that the judgment cites text from this exact listing and CV snapshot."""
    if assessment.get("evidence_key") != candidate["evidence_key"]:
        raise WorkflowError("Evidence changed. Load the current job and CV evidence again.")

    fit, explanation = assessment.get("fit"), assessment.get("explanation")
    citations = assessment.get("evidence")
    if not isinstance(fit, str) or fit not in FIT_LEVELS:
        raise WorkflowError("Use strong, related, weak, or insufficient_evidence for fit.")
    if not isinstance(explanation, str) or not explanation.strip() or len(explanation) > 400:
        raise WorkflowError("Provide a brief explanation of the semantic judgment.")
    if not isinstance(citations, list) or len(citations) > 3 or (not citations and fit in FIT_LEVELS[:2]):
        raise WorkflowError("Strong and related matches need one to three evidence pairs.")

    listing = " ".join(candidate["job_description"].split())
    evidence = []
    for citation in citations:
        if not isinstance(citation, dict):
            raise WorkflowError("Provide a CV duty ID and an exact excerpt from the job description.")
        duty = citation.get("cv_duty_id")
        excerpt = citation.get("job_excerpt")
        if not isinstance(duty, str) or duty not in duties:
            raise WorkflowError("CV evidence must cite an ID from the confirmed duties in this batch.")
        if not isinstance(excerpt, str) or not 12 <= len(excerpt) <= 400:
            raise WorkflowError("Cite an excerpt from the job description in 12 to 400 characters.")
        excerpt = " ".join(excerpt.split())
        if len(excerpt) < 12 or excerpt not in listing:
            raise WorkflowError("Job evidence must quote text from the supplied listing.")
        evidence.append({"cv_duty_id": duty, "cv_duty": duties[duty], "job_excerpt": excerpt})
    return {"fit": fit, "explanation": explanation.strip(), "evidence": evidence}
