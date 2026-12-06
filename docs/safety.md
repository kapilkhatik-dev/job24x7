# Safety, privacy, and audit

## Application guardrails

- **Approval.** Per-application review is the default. The candidate checks the employer, role, CV, and new answers before the agent uses the official form. Standing authorization is experimental and requires an explicit profile setting, an exact allowed host, a verified date, and a matching role. Suggested related titles require approval before submission.
- **Answer accuracy.** The runtime uses confirmed profile values for deterministic autofill. A missing required answer blocks readiness. Consent, declarations, signatures, passwords, OTPs, CAPTCHA, and sensitive demographic fields require candidate action or explicit review.
- **Site rules.** Public source adapters perform GET requests. Employer APIs requiring private credentials, browser automation restrictions, login barriers, and CAPTCHA remain outside automated submission. The browser workflow uses an official permitted application route.
- **Sending.** The CLI, MCP server, and scheduled worker have zero employer submission capability. A candidate-authorized agent may use a supported browser session to submit once. A reservation prevents repeat sends while confirmation is uncertain.
- **Tracking.** A reservation records intent. The tracker marks submission after an observed employer confirmation page, email, or authorized API receipt. Tracker writes retry independently.

## Dry run an application

Save the observed form schema in a **private** JSON file.

```json
{
  "job_id": "job_example",
  "country": "IN",
  "fields": [
    {"id": "name", "label": "First Name", "type": "text", "required": true},
    {"id": "cv", "label": "Resume", "type": "file", "required": true}
  ]
}
```

Run `job24x7 dry-run private-form.json` or ask your agent to use `dry_run_application`. The result lists available field IDs, answer sources, missing required fields, and skipped optional fields. Values stay redacted. It performs a local preview with no employer call, reservation, tracker update, or submission. Use the open vacancy's real saved ID.

## Audit submission evidence

Run `job24x7 audit` or `job24x7 audit --job-id JOB_ID`. It shows the role, employer, form host, reserved time, CV version, submission state, receipt summary, and pending sync state. Check the corresponding tracker row and the employer portal or confirmation email for independent evidence. The audit reports submission metadata. Exact form answers and uploaded file contents are available only through the candidate's own reviewed submission or employer portal.

## Credentials and data

Public job discovery and the offline demo require no mailbox or Google credentials. For optional IMAP, use a dedicated job-alert folder and an app credential if your provider offers one. The reader uses TLS and a read-only mailbox selection. It reads job links and does not write messages or change flags. Mailbox access remains as broad as the credential grants on the provider.

For Google Sheets, prefer the existing Windows credential store setup or inject a refresh credential through a private local or cloud secret store. Environment variables can be read by processes or logs with that access. Keep credentials out of config files, Git, command arguments, and screenshots. Keep the private profile, CVs, local database, and downloaded alerts outside the repo. A connected AI agent can see the profile fields it reads or requests from MCP, so give it only the data needed for the task.
