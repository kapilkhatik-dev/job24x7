# Safety, privacy, and audit

## Application guardrails

- **Approval.** Each reservation requires a one-time signature from the configured reviewer. The candidate reviews the employer, role, exact form URL, selected files, and completed answers before approving.
- **Answer accuracy.** The runtime uses confirmed profile values for deterministic autofill. A missing required answer blocks readiness. Consent, declarations, signatures, passwords, OTPs, CAPTCHA, and sensitive demographic fields require candidate action or explicit review.
- **Site rules.** Public source adapters perform GET requests. Employer APIs requiring private credentials, browser automation restrictions, login barriers, and CAPTCHA remain outside automated submission. The browser workflow uses an official permitted application route.
- **Sending.** The CLI, MCP server, and scheduled worker have zero employer submission capability. A candidate-authorized agent may use a supported browser session to submit once. A reservation prevents repeat sends while confirmation is uncertain.
- **Tracking.** A reservation records intent. The tracker marks submission after an observed employer confirmation page, email, or authorized API receipt. Tracker writes retry independently.

## Set up independent approvals

Run the key setup from a private interactive terminal on a separate machine or OS account that the application agent cannot control. Install the same Job24x7 build there.

```sh
job24x7 reviewer-keygen private-reviewer.pem
```

Set the printed Ed25519 public key as `JOB24X7_REVIEWER_PUBLIC_KEY` in the trusted launcher for the application MCP server or CLI. The public key can verify signatures. Signing requires the private key, which stays in the reviewer environment with its passphrase. The signing commands are CLI-only.

1. Use `request_application_approval` in MCP, or run `job24x7 request-approval private-application.json` with `job_id`, `form_url`, and optionally `cv_version`. Save the returned object unchanged as `request.json`.
2. Review the completed form and uploaded files. Transfer the request to the reviewer environment and run `job24x7 approve request.json --key private-reviewer.pem`. Check the printed employer, role, form URL, and configured résumé before entering approval and the passphrase.
3. Return the printed `approval_id` and `approval_code` to the application agent, or save them as a private JSON object for `job24x7 begin`. The request expires after 15 minutes. SQLite consumes it in the same transaction that reserves the attempt.

The signature binds the request and the configured résumé's hash when available. Review actual form answers and any additional uploads in the browser. The reservation protects Job24x7's workflow. A browser or another tool with independent submission access can act outside it. Keep the reviewer key and launch configuration under your control.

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

For Google Sheets, use a dedicated service account with edit access to the tracker file only. Share that one file directly with the service account. Personal OAuth grants access to other sheets available to the signed-in account. Legacy OAuth can use Windows Credential Manager, macOS Keychain, Linux Secret Service, or a private runtime secret store. Environment variables are visible to processes with access to that environment. Keep credentials out of config files, Git, command arguments, and screenshots. Keep the private profile, CVs, local database, and downloaded alerts outside the repo. A connected AI agent can see the profile fields it reads or requests from MCP, so give it only the data needed for the task.
