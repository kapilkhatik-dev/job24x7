# Job24x7

Start from your CV, find jobs that fit your experience and posting window, prepare applications, and update a tracker after confirmation. Job24x7 works with Codex and Claude Code.

## Install from GitHub

Give Codex or Claude Code this prompt.

> Install `kapilkhatik-dev/job24x7` from GitHub. Read the README, follow the installation steps for your host, and verify the skill by listing local jobs. Use an empty profile for the test and stop before applying to any job.

### 1. Install the Python runtime

Use Git, Python 3.11 or newer, and a recent Codex or Claude Code CLI. The plugin launches the `python` command on the host's PATH. The runtime and candidate profile live under `~/.job24x7` by default.

On Windows PowerShell

```powershell
$jobRuntime = Join-Path $env:USERPROFILE '.job24x7\runtime'
python -m venv $jobRuntime
$jobPython = Join-Path $jobRuntime 'Scripts\python.exe'
& $jobPython -m pip install "job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v0.3.0"
& $jobPython -m job24x7.cli init
```

On macOS or Linux

```sh
job_runtime="$HOME/.job24x7/runtime"
python -m venv "$job_runtime"
"$job_runtime/bin/python" -m pip install 'job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v0.3.0'
"$job_runtime/bin/python" -m job24x7.cli init
```

For a terminal with Python available as `python3`, use that command to create the environment. If the desktop host cannot resolve `python`, configure the stdio server directly with the runtime's absolute Python path and arguments `-m job24x7.mcp_server`. Set `JOB24X7_RUNTIME` only if you installed the environment at a different path. Set `JOB24X7_HOME` separately to reuse an existing private profile, and pass it to the agent and worker.

### 2. Install in your agent

**Codex**

```sh
codex plugin marketplace add kapilkhatik-dev/job24x7
codex plugin add job24x7@job24x7-community
```

Start a new Codex session and invoke `$job24x7`. If your Codex release has marketplace registration but no `plugin add` command, open the registered marketplace in Codex desktop and install Job24x7 there. For a skills-only install, use Codex's skill installer for repo `kapilkhatik-dev/job24x7` and path `skills/job24x7`.

**Claude Code**

```sh
claude plugin marketplace add kapilkhatik-dev/job24x7
claude plugin install job24x7@job24x7-community
```

Start a new Claude Code session and invoke `/job24x7:job24x7`. The equivalent commands inside Claude Code are `/plugin marketplace add kapilkhatik-dev/job24x7` and `/plugin install job24x7@job24x7-community`.

### 3. Test the installation

Ask the skill to run the Job24x7 `list_jobs` tool with scope `all`. A new profile returns an empty list and has an `Applications.xlsx` workbook. This check needs no email access, Google credentials, or employer submission. For a live discovery check, run `fetch_jobs` with `include_mail=false` and view the jobs that still need freshness verification.

## First use

Start a new local session with `$job24x7` in Codex or `/job24x7:job24x7` in Claude Code.

> Use Job24x7 to set up my search from my attached CV. Ask only for missing details, suggest roles that fit my experience, and search the last 7 days after I confirm the profile.

Job24x7 asks for a CV when one is missing and drafts the private profile from the facts it can verify in that file. It proposes primary titles, related titles, and a career stage based on the work shown. For example, a CV showing LLM applications may support GenAI Engineer, LLM Engineer, and AI Software Engineer searches. A fresher gets entry-level, trainee, graduate, or junior searches. An experienced candidate gets levels supported by their relevant work. A career switcher can use a different level for their new field. You confirm the summary before saving. For application answers, the agent uses confirmed CV and profile facts and asks for required information they do not cover.

Choose the last 24 hours, 3 days, 7 days, 30 days, or a custom rolling window. Without a saved choice, the runtime uses 24 hours. Say “use the last 7 days for this search” for a one-off change, or “make 7 days my default” to save it. In the CLI, `job24x7 list --scope fresh --hours 168` changes only that listing command. [CV setup and experience matching](skills/job24x7/references/questionnaire.md)

### Upgrade an existing installation

Upgrade the Python runtime using the new tag in step 1. Refresh the agent's marketplace and update Job24x7, then start a new session.

```sh
codex plugin marketplace upgrade job24x7-community
codex plugin add job24x7@job24x7-community

claude plugin marketplace update job24x7-community
claude plugin update job24x7@job24x7-community
```

Job24x7 reuses your existing CV path, private answers, and tracker. It asks for any newly needed search choices at the next setup.

## Develop from a checkout

From the repository root, use Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install ".[mcp]"
.\.venv\Scripts\job24x7 init
.\.venv\Scripts\job24x7 collect
.\.venv\Scripts\job24x7 list --scope review
```

On Linux or macOS, the equivalent commands are under `.venv/bin/`. The runtime directory defaults to `~/.job24x7`. The optional `JOB24X7_HOME` environment variable selects a different private profile. Fill in [the questionnaire](skills/job24x7/references/questionnaire.md) in that directory. If you already initialized a project-local profile, set `JOB24X7_HOME` to its absolute `.job24x7` path before starting the agent or worker. Set role titles, target levels, locations, and the posting window during CV setup.

## Sources and freshness

| Platform | Collection path |
|---|---|
| Greenhouse | Public APIs for ten bundled employer boards, including GitLab, Nearform, Canonical, Grafana Labs, and Databricks |
| Ashby | Public posting API for configured employer boards |
| Himalayas | Public keyword search API |
| LinkedIn | Official alert email or job link import |
| Naukri | Official alert email or job link import |
| Wellfound | Official alert email or job link import |
| Instahyre | Official alert email or job link import |
| Cutshort | Official alert email or job link import |
| Indeed, including India | Official alert email or job link import |
| Japan Dev | Official alert email or job link import |
| Welcome to the Jungle | Official alert email or job link import |

The [bundled Greenhouse boards](job24x7/employer_boards.json) are included for new and existing profiles. Edit your private `sources.json` to add your own employer boards. Set `include_default_boards` to `false` to turn off the bundled pack, or add an entry with the same adapter and slug and set `enabled` to `false` to skip one board. Himalayas uses your primary titles and up to three related title queries by default. Set `candidate_queries` to `false` to keep custom queries, or adjust `candidate_related_queries` to change how many alternatives it sends. Where a platform delivers job alerts, route them to a dedicated mail folder and set `JOB24X7_IMAP_HOST`, `JOB24X7_IMAP_USER`, `JOB24X7_IMAP_PASSWORD`, and `JOB24X7_IMAP_FOLDER` in the worker's secret environment. Use a dedicated mailbox or app credential if the provider supports it. The worker opens the configured folder read-only over TLS and inspects up to 30 recent messages per cycle. You can also place an exported `.eml` or a JSON array of `{"url":"https://…","title":"…"}` entries in `inbox/`. The alert adapter recognizes exact job links. Tracking-only redirects and unsupported link formats can be imported by opening them in the candidate's browser and supplying the resolved job URL.

The shortlist requires original employer publication within your selected window and uses your confirmed career stage or levels. When an employer states a relevant minimum, Job24x7 checks it against your confirmed relevant experience. Jobs with uncertain dates or levels can be reviewed against the employer page. A wider window can include older jobs the sources returned. The configured feeds and saved alerts determine coverage. Greenhouse matches use the employer record's `first_published` field, with its API evidence link. Feed refresh times, Ashby republish times, and inbox arrival times are insufficient to establish original publication. The results and collection health are in the private `discovery/` directory. [Greenhouse Job Board API](https://docs.greenhouse.io/job-board.html#retrieve-a-job) · [Ashby Posting API](https://developers.ashbyhq.com/docs/public-job-posting-api) · [Himalayas Jobs API](https://himalayas.app/api)

## Apply and track

Use [the application instructions](skills/job24x7/references/apply.md) with a supported browser tool. Complete the candidate profile once for routine fields. Options come from the employer form. A newly required answer, sign-in, or candidate action can pause that application. Approval per application is the default. A candidate may explicitly enable standing authorization for exact employer form hostnames where the host and employer support it.

`job24x7 init` creates `Applications.xlsx` automatically when a tracker is absent. For an existing compatible workbook or Google Sheet, pick the destination on the first init of that private profile.

```text
job24x7 init --excel path/to/existing.xlsx --tab Applications
job24x7 init --google-sheet SPREADSHEET_ID --gid 0
```

The tab must have the same 17 headers as the default workbook. A Google writer uses saved Windows credentials or the environment variables `JOBS_TRACKER_OAUTH_CLIENT_ID`, `JOBS_TRACKER_OAUTH_CLIENT_SECRET` and `JOBS_TRACKER_REFRESH_TOKEN`. Edit access is required. Tracker writes are queued and retried by `job24x7 sync` or the worker. The tracker stores the exact CV version, status, and brief proof. Keep one worker per profile, and keep the private runtime and any mounted documents backed up.

## Build a release

Run `python scripts/package_release.py` for a source ZIP that excludes candidate data. Keep the Python version in the manifests and the install tag in the README aligned before publishing a release. [Codex plugin packaging](https://developers.openai.com/plugins/build/plugins) · [Claude Code marketplaces](https://code.claude.com/docs/en/plugins/create-marketplace)

## Run continuously

```text
job24x7 watch --interval 1800
```

Run that command as a supervised process on an always-on machine or under an operating system scheduler. The worker fetches on each cycle and syncs queued tracker updates. This worker has no browser or LLM process. To run authorized application batches on a schedule, connect a separate Codex or Claude agent to the same private runtime, with supported browser access and the candidate's configured submission policy. For new employer responses, the host must observe the response and call the record tool. The IMAP alert adapter reads job links only. Use the [scheduled run workflow](skills/job24x7/references/scheduled-run.md) in your agent scheduler.

A container recipe starts the same worker. Use a private named volume and inject secrets into the process environment. The volume or bind mount must be writable by container UID 10001. Example with a Docker-managed volume

```sh
docker build -t job24x7 .
docker volume create job24x7-state
docker run --rm -v job24x7-state:/data job24x7 init
docker run -d --restart unless-stopped --name job24x7 -v job24x7-state:/data job24x7
```

## Development

```text
python -m unittest discover -s tests -v
claude plugin validate .
```
