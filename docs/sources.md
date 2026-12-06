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

The verified list requires a timezone-aware original publication timestamp within the rolling window. When date or level evidence is missing, use the review output. Recent updates and alert delivery times stay outside the verified count. Use the employer's posting and eligibility details before applying.

## Optional alerts

Save a job alert as `.eml` or put a JSON array of objects with `url` and optional `title` in the private `inbox/` folder. For optional IMAP, route alerts to a dedicated folder and supply `JOB24X7_IMAP_HOST`, `JOB24X7_IMAP_USER`, `JOB24X7_IMAP_PASSWORD`, and `JOB24X7_IMAP_FOLDER` to the process. Set `--no-mail` on `collect` or `watch` to skip IMAP. The CLI `search` command skips IMAP by default.

Primary references: [Greenhouse](https://docs.greenhouse.io/job-board.html) · [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) · [Lever](https://github.com/lever/postings-api) · [Workable](https://help.workable.com/hc/en-us/articles/115012771647-Using-the-Workable-API-to-create-a-careers-page) · [SmartRecruiters](https://developers.smartrecruiters.com/docs/endpoints) · [Himalayas](https://himalayas.app/api)
