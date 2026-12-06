# Roadmap and limits

## Available

- CLI-only public fetch and rank, a synthetic offline demo, and local Excel tracking.
- Source health, original-publication checks, CV-based titles, dry-run previews, and submission metadata audit.
- Optional IMAP alerts and Google Sheets OAuth. An operator sets up the credentials and permissions.

## Experimental and limited

- Employer form automation depends on the host's browser tools and the employer's rules. Employer layouts, file uploads, CAPTCHA, and confirmation flows vary. Standing authorization is experimental.
- CI uses synthetic data, so it covers the local code paths. Live feeds and browser forms require separate verification. Date-verified coverage can be sparse, and regional copies of one vacancy may appear separately.
- Default boards cover a curated set of employers. A site listed as alert-only needs a user-supplied link or alert. SmartRecruiters paging is bounded. The GitHub release provides the pinned install source.

## Planned

- A broader employer catalog with maintained source-health fixtures.
- More date evidence from company career pages and clearer handling of regional duplicates.
- A wider cross-host test matrix and a signed or independently reproducible release path.
