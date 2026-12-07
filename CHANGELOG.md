# Changelog

## Unreleased

- Add host semantic review of confirmed CV duties against job descriptions, including differently titled roles. Validate citations and recheck freshness and eligibility before returning suggestions.

- Apply saved location, work-mode, and country-specific authorization facts to eligibility checks.
- Add evidence and coverage for role, skills, responsibilities, experience, and seniority ranking.
- Reconcile exact provider postings and label related regional or requisition variants without collapsing them.

## v0.5.0

- Require a one-time reviewer signature for every application reservation. Set up a reviewer key before reserving applications after upgrading.
- Use original timestamps from the public Greenhouse API for verified freshness and keep manual observations in review.
- Default new Google trackers to a dedicated service account and support native OAuth vaults on macOS and Linux.
- Isolate malformed alerts, accept LinkedIn email job links, limit source responses to 10 MiB, and harden tracker XML parsing.
- Keep application writes available during tracker sync and back up Excel trackers before the first update.
- Use candidate-driven title and skill matching and extend the default board catalog.

## v0.4.1

- Fixed a Windows CI assertion to compare resolved paths when the runner supplies a short path.

## v0.4.0

- Added a one-command offline demo and an agent-free ranked search command.
- Added public Lever, Workable, and SmartRecruiters employer feeds. Original publication remains required for the verified queue.
- Added redacted application dry runs and a local submission metadata audit.
- Added a sample shortlist and Excel tracker, focused setup and safety docs, CI, and issue templates.

## v0.3.0

- Added CV-supported related job titles and ten Greenhouse employer boards.
- Exposed official date evidence links and kept suggested roles outside standing submission authorization.

## v0.2.0

- Added CV-first onboarding, experience-based role matching, and selectable rolling windows.

## v0.1.0

- Initial public release with Codex and Claude Code skills, collection, and receipt-backed tracking.
