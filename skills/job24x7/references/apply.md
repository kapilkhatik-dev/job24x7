# Apply on the candidate's behalf

## Check the vacancy

- Start with a candidate-selected job. Open the official employer or ATS page using the host's supported browser tool. Follow the employer's public apply link. Verify identity, job title or requisition, posting status, job location, seniority, work mode, and known visa requirements.
- Respect the employer's candidate process and the host's permissions. Use a documented API only with the employer or partner credentials and authority needed for that exact ATS. Use the official application form for usual candidate-owned submissions. LinkedIn, Indeed, and other boards can be discovery sources while the application moves through a permitted employer route.
- Call `verify_job` with the exact job ID when available, the official vacancy URL, the employer and title, a short observation, and open state. Pass `posted_at` only for an evidenced first-publication time with a timezone. Record the employer's supported `level` and explicit `minimum_relevant_years` when available. An alert arrival, an update timestamp, and an ATS republish date do not prove original publication. Compare `targets.location_countries` and the applicable work-authorization answers to the role.

## Fill the form

1. Inspect the rendered form for all visible fields, conditions, required flags, and exact choices. Use stable field IDs scoped to the current application. Identify optional marketing consent, demographics, and attestations by their actual meanings. For identical labels with different contexts use job-specific confirmed overrides or candidate review.
2. For a redacted preview, call `dry_run_application`. For authorized form filling, pass `prepare_application` the job ID, applicable country code, and a field list. Each field has `id`, `label`, `type`, and `required`. Add `options` for `select` and `multi_select`, and `max_length` when shown. For unambiguous standard facts supply the answer key, such as `resume`, `notice_days`, `experience_years`, `authorized_to_work`, `requires_sponsorship`, `salary_expectation`, or `skill_years` with the exact skill.
3. Fill straight from the returned plan. Attach only the selected candidate file. Boolean answers can fill plain Yes/No choices. For qualified wording, use a confirmed exact option. Inspect the next form screen and repeat for conditional fields. Use confirmed profile and CV facts to draft role-specific prose when necessary. Ask only for gaps affecting required fields. An unconfirmed draft stays in preview until approved. Store approved repeatable answers privately for future runs.
4. Leave optional unresolved fields blank. For required unknowns or candidate actions such as declarations, sign-in, OTP, or CAPTCHA, save progress on the current job if possible and report the specific blocker. Continue independent authorized jobs. Avoid guessing personal facts or attesting on the candidate's behalf. An operating system or browser session may still require user action to upload files or finish.

## Send once and record proof

1. Read back the completed form and selected file names to the candidate. Call `request_application_approval` with the job ID, exact final form URL, and CV basename or version. Pass the unmodified request to the candidate for review in their separate signer environment.
2. The candidate signs through `job24x7 approve request.json --key private-reviewer.pem`. Wait for the candidate to return the resulting approval ID and code. Then call `reserve_application` with those two values immediately before submitting. A changed job, form, or configured résumé requires a new request. Stop on a duplicate, an unfinished attempt, or a missing approval.
3. Submit through the official form if authorized, then look for a clear confirmation identifying the role, a matching employer email, or an authorized API receipt. Call `record_submission` with the reservation and concise evidence. On uncertain confirmation keep the reservation, check the employer portal or inbox, and avoid repeat submission. The candidate can run `job24x7 release` with the attempt ID only after confirming nothing was submitted.
4. A new confirmed application gets `Awaiting response`. Acknowledgements, interviews, offers, rejections, withdrawals, and acceptances require separately observed evidence. Never send a second application to fix a tracker error. Call `sync_tracker` to retry the queued tracker write.

Keep private contact details and form answers out of collection logs and public artifacts. Summarize the company, role, CV version, confirmation, and tracker state.
