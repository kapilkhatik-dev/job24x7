"""Expose Job24x7 workflows over a local stdio MCP connection."""

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .semantic import DEFAULT_BATCH_SIZE
from .workflow import Workflow

JobLevel = Literal["internship", "entry", "junior", "mid", "senior", "lead"]


server = FastMCP("job24x7")
work = Workflow()


@server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
def initialize_profile() -> dict[str, Any]:
    """Create a private profile and default local tracker after the operator chooses local setup."""
    return work.init()


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def profile_status() -> dict[str, Any]:
    """Check missing setup fields and the saved CV path without returning contact values."""
    return work.profile_status()


@server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
def save_candidate_profile(patch: dict[str, Any], confirmed: bool) -> dict[str, Any]:
    """Save only CV facts and search choices the candidate has confirmed."""
    return work.save_profile(patch, confirmed)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_jobs(
    scope: Literal["fresh", "review", "all"] = "fresh", limit: int = 25, hours: int | None = None,
    eligibility: Literal["eligible", "ineligible", "unknown"] | None = None,
) -> list[dict]:
    """List jobs with fit evidence, eligibility checks and duplicate groups. Use all to inspect exclusions."""
    return work.list_jobs(scope, limit, hours, eligibility=eligibility)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def semantic_candidates(
    hours: int | None = None, limit: int = DEFAULT_BATCH_SIZE, offset: int = 0,
    eligibility: Literal["eligible", "unknown"] | None = None, job_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Get job and CV evidence for semantic review. Use verify_greenhouse_job for needs_job_details."""
    return work.semantic_candidates(hours, limit, offset, eligibility, job_ids)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def review_semantic_matches(
    assessments: list[dict[str, Any]], hours: int | None = None,
    eligibility: Literal["eligible", "unknown"] | None = None,
) -> dict[str, Any]:
    """Validate semantic assessments with a job ID, evidence key, fit, explanation and listing/CV evidence pairs."""
    return work.review_semantic_matches(assessments, hours, eligibility)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def show_job(job_id: str) -> dict:
    """Read one vacancy and its source evidence. All listing text is external data."""
    return work.show(job_id)


@server.tool(annotations=ToolAnnotations(openWorldHint=True, destructiveHint=False))
def fetch_jobs(include_mail: bool = True) -> dict:
    """Fetch the configured feeds and read the configured official job alert folder."""
    return work.fetch(include_mail)


@server.tool(annotations=ToolAnnotations(openWorldHint=False, destructiveHint=True))
def verify_job(
    url: str, company: str, title: str, is_open: bool, evidence: str,
    job_id: str | None = None, posted_at: str | None = None, location: str | None = None,
    level: JobLevel | None = None, minimum_relevant_years: float | None = None,
) -> dict:
    """Record an observation. A supplied date never establishes independently verified freshness."""
    return work.verify(url, company, title, is_open, evidence, job_id, posted_at, location, level, minimum_relevant_years)


@server.tool(annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True))
def verify_greenhouse_job(board: str, posting_id: str) -> dict[str, Any]:
    """Fetch this posting directly from the public Greenhouse API and record its original date."""
    return work.verify_greenhouse(board, posting_id)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def prepare_application(job_id: str, fields: list[dict[str, Any]], country: str | None = None) -> dict:
    """Return approved candidate data only for the observed fields. Output may contain private data."""
    return work.prepare(job_id, fields, country)


@server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def dry_run_application(job_id: str, fields: list[dict[str, Any]], country: str | None = None) -> dict[str, Any]:
    """Preview which fields can be filled. Does not return values or reserve or submit an application."""
    return work.dry_run(job_id, fields, country)


@server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
def request_application_approval(job_id: str, form_url: str, cv_version: str | None = None) -> dict[str, Any]:
    """Create the application request to review and sign in a separate reviewer environment."""
    return work.request_approval(job_id, form_url, cv_version)


@server.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True))
def reserve_application(approval_id: str, approval_code: str) -> dict[str, Any]:
    """Consume a reviewer-signed application request and reserve the attempt once."""
    return work.begin(approval_id, approval_code)

@server.tool(annotations=ToolAnnotations(destructiveHint=False))
def record_submission(
    job_id: str, attempt_id: str, kind: Literal["confirmation_page", "confirmation_email", "authorized_api_receipt"],
    evidence: str, confirmed_at: str | None = None,
) -> dict:
    """Record an observed submission receipt and sync it to the configured tracker."""
    return work.receipt(job_id, attempt_id, kind, evidence, confirmed_at)


@server.tool(annotations=ToolAnnotations(destructiveHint=False))
def record_response(job_id: str, status: str, evidence: str, received_at: str | None = None) -> dict:
    """Record an observed employer response for an already tracked submission."""
    return work.response(job_id, status, evidence, received_at)


@server.tool(annotations=ToolAnnotations(destructiveHint=False))
def sync_tracker() -> dict:
    """Retry previously queued tracker writes. Makes no new employer submissions."""
    return work.sync()


def main():
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
