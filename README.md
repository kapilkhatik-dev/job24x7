# Job24x7

Collect job listings, prefill applications from a private candidate questionnaire, and update the tracker when a submission or employer response is confirmed. The same skill works with Codex and Claude Code.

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
& $jobPython -m pip install "job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v0.1.0"
& $jobPython -m job24x7.cli init
```

On macOS or Linux

```sh
job_runtime="$HOME/.job24x7/runtime"
python -m venv "$job_runtime"
"$job_runtime/bin/python" -m pip install 'job24x7[mcp] @ git+https://github.com/kapilkhatik-dev/job24x7.git@v0.1.0'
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

## Develop from a checkout

From the repository root, use Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install ".[mcp]"
.\.venv\Scripts\job24x7 init
.\.venv\Scripts\job24x7 collect
.\.venv\Scripts\job24x7 list --scope review
```

On Linux or macOS, the equivalent commands are under `.venv/bin/`. The runtime directory defaults to `~/.job24x7`. The optional `JOB24X7_HOME` environment variable selects a different private profile. Fill in [the questionnaire](skills/job24x7/references/questionnaire.md) in that directory. If you already initialized a project-local profile, set `JOB24X7_HOME` to its absolute `.job24x7` path before starting the agent or worker. It starts with Applied AI title filters and excludes Forward Deployed roles. Adjust those preferences, locations, and company boards for your search.

## Sources and freshness

| Platform | Collection path |
|---|---|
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

Edit `sources.json` under your private home to add Ashby employer slugs, Himalayas queries, or supported optional ATS adapters. The two example Ashby boards illustrate configuration. Where a platform delivers job alerts, route them to a dedicated mail folder and set `JOB24X7_IMAP_HOST`, `JOB24X7_IMAP_USER`, `JOB24X7_IMAP_PASSWORD`, and `JOB24X7_IMAP_FOLDER` in the worker's secret environment. Use a dedicated mailbox or app credential if the provider supports it. The worker opens the configured folder read-only over TLS and inspects up to 30 recent messages per cycle. You can also place an exported `.eml` or a JSON array of `{"url":"https://…","title":"…"}` entries in `inbox/`. The alert adapter recognizes exact job links. Tracking-only redirects and unsupported link formats can be imported by opening them in the candidate's browser and supplying the resolved job URL.

The `fresh` queue uses original employer publication times within the configured window, 24 hours by default. Feed refresh times, Ashby republish times, and inbox arrival times go to review until corroborated. Verify availability and posting time on the employer site. The results and collection health are in the private `discovery/` directory. [Ashby Posting API](https://developers.ashbyhq.com/docs/public-job-posting-api) · [Himalayas Jobs API](https://himalayas.app/api)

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
