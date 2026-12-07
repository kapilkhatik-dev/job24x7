# Sources and posting dates

| Source | Collection method | Date handling |
|---|---|---|
| Greenhouse | Public employer Job Board API | `first_published` qualifies with its official evidence link |
| Ashby | Public employer Job Postings API | Last publication is a lead |
| Lever | Public employer Postings API | ATS record creation is a lead |
| Workable | Public published-jobs endpoint | Source publication field is a lead |
| SmartRecruiters | Public company Posting API | Release timestamp is a lead |
| Himalayas | Public keyword search | Feed update timestamp is a lead |
| LinkedIn, Naukri, Wellfound, Instahyre, Cutshort, Indeed, Japan Dev, Welcome to the Jungle | User-supplied alerts or job links | Confirm on the official job posting |

The [bundled employer boards](../job24x7/employer_boards.json) are enabled for new and existing profiles. Add your own public boards with `adapter`, `slug`, `name`, and `company` in private `sources.json`. Set `include_default_boards` to `false` to skip the bundled set, or override an individual board with the same adapter and slug and `enabled: false`. SmartRecruiters uses a bounded number of pages per employer. Set `max_pages` to 1–3. Himalayas uses primary titles and up to three related queries by default. Use `candidate_queries: false` for fixed queries.

The verified list requires a timezone-aware original publication timestamp within the rolling window, obtained directly from the supported public ATS API. For a specific Greenhouse listing, use `verify_greenhouse_job` in MCP or `job24x7 verify-greenhouse` with a JSON object containing `board` and numeric-string `posting_id`. Manually reported dates, including older saved observations, appear in review. Use review for other missing date or level evidence. Recent updates and alert delivery times stay outside the verified count. Use the employer's posting and eligibility details before applying.

## Eligibility and match evidence

Saved search preferences and candidate-confirmed work authorization are applied when jobs are read. Results include an `eligibility_status` of `eligible`, `ineligible`, or `unknown`. The accompanying `eligibility_checks` explain the hiring countries and remote scope, work mode, authorization, sponsorship, and timezone facts used. International-candidate and relocation support signals are reported separately when stated. Ambiguous state codes, unsupported regions, missing facts, and uncertain sponsorship stay unknown. The EU scope uses published EU membership. [EU countries](https://european-union.europa.eu/principles-countries-history/eu-countries_en)

`job24x7 list --eligibility eligible` keeps only jobs that pass the available eligibility checks. The default fresh list includes jobs with unknown eligibility and independently verified dates. Use `job24x7 list --scope all --eligibility ineligible` to inspect hard exclusions. An explicitly disabled work mode is a hard exclusion. An unset preference can stay unknown when the candidate has selected another work mode. For a country-restricted remote role, a candidate outside the territory needs to confirm a move before the role can qualify.

`match_evidence` breaks down the title, skills, responsibilities, relevant years, and seniority. `match_score` is the weighted contribution from known dimensions out of 100, and `match_coverage` reports the total weight of those known dimensions. An unknown dimension has a null score. Required skills without supporting profile evidence are marked unconfirmed. These comparisons use deterministic rules and evidence from the listing and saved profile. Eligibility is evaluated separately.

Canonical URLs and provider-scoped posting IDs reconcile exact listing copies. `duplicate_group` flags likely related postings by employer and normalized title and records variant fields. Each regional or requisition variant retains its own posting ID and URL. Description overlap can strengthen a grouping signal.

## Optional alerts

Save a job alert as `.eml` or put a JSON array of objects with `url` and optional `title` in the private `inbox/` folder. For optional IMAP, route alerts to a dedicated folder and supply `JOB24X7_IMAP_HOST`, `JOB24X7_IMAP_USER`, `JOB24X7_IMAP_PASSWORD`, and `JOB24X7_IMAP_FOLDER` to the process. Set `--no-mail` on `collect` or `watch` to skip IMAP. The CLI `search` command skips IMAP by default.

Malformed local alert files are reported by filename and error type. Other alerts and public board collection continue. LinkedIn alert URLs with `/comm/jobs/view/` resolve to their canonical job URL.

Primary references include [Greenhouse](https://docs.greenhouse.io/job-board.html) · [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) · [Lever](https://github.com/lever/postings-api) · [Workable](https://help.workable.com/hc/en-us/articles/115012771647-Using-the-Workable-API-to-create-a-careers-page) · [SmartRecruiters](https://developers.smartrecruiters.com/docs/endpoints) · [Himalayas](https://himalayas.app/api)
