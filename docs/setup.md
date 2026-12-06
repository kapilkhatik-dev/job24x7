# Setup and operations

## CLI

Run an isolated copy with uvx or install the CLI to your user account with pipx.

```sh
uvx --from "git+https://github.com/kapilkhatik-dev/job24x7.git@v0.4.0" job24x7 demo
pipx install "job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v0.4.0"
job24x7 search --title "Data Analyst" --hours 168 --limit 15 --include-review
```

The demo creates a temporary profile and uses fictional records. Live search uses public feeds and reads saved local alert files when available. It leaves IMAP disabled for this command. Verified results are ranked by title match, experience match, and posting time. Search flags apply to one run. Set persistent choices in your private profile or use the agent's CV setup.

## Agent install and upgrade

Use the commands in the [README](../README.md#use-it-in-codex-or-claude-code). The plugin launcher requires a `python` executable. It reuses a matching runtime at `~/.job24x7/runtime` or `JOB24X7_RUNTIME`, or resolves the tagged package through `uvx` on PATH. Open a new session after installing or updating.

```sh
codex plugin marketplace upgrade job24x7-community
claude plugin marketplace update job24x7-community
claude plugin update job24x7@job24x7-community
```

For a legacy local runtime, use its Python to install the matching tag with `-m pip install "job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v0.4.0"`. Alternatively, configure a standalone stdio MCP server pointing at the installed `job24x7-mcp` executable.

## Private profile and tracker

`JOB24X7_HOME` chooses a private runtime directory. The default is `~/.job24x7`. [CV setup](../skills/job24x7/references/questionnaire.md) explains the profile. Initialize explicitly before using live search if you want to select a nondefault tracker.

```text
job24x7 init
job24x7 init --excel path/to/existing.xlsx --tab Applications
job24x7 init --google-sheet SPREADSHEET_ID --gid 0
```

An existing tracker tab needs the same columns as the [sample workbook](../demo/Applications.xlsx). Google Sheets needs edit permission and OAuth. The spreadsheet ID is the part between `/d/` and `/edit` in its URL. The numeric `gid` identifies the tab. A profile stays bound to its tracker. Use a separate `JOB24X7_HOME` to choose another tracker.

The Google writer accepts saved Windows OAuth credentials or the refresh environment settings `JOBS_TRACKER_OAUTH_CLIENT_ID`, `JOBS_TRACKER_OAUTH_CLIENT_SECRET`, and `JOBS_TRACKER_REFRESH_TOKEN`. Use a private secret store or service environment to inject values. See [credential handling](safety.md#credentials-and-data).

## Continuous collection

```sh
job24x7 watch --interval 1800
```

Run one supervised worker per profile. It collects and retries tracker writes. A separate browser-enabled agent is needed for authorized application work. [Scheduled application workflow](../skills/job24x7/references/scheduled-run.md)

```sh
docker build -t job24x7 .
docker volume create job24x7-state
docker run --rm -v job24x7-state:/data job24x7 init
docker run -d --restart unless-stopped --name job24x7 -v job24x7-state:/data job24x7
```

Keep the volume private and writable by UID 10001. Inject any optional credentials through the runtime environment.
