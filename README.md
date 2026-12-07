# Job24x7

[![CI](https://github.com/kapilkhatik-dev/job24x7/actions/workflows/ci.yml/badge.svg)](https://github.com/kapilkhatik-dev/job24x7/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/kapilkhatik-dev/job24x7)](https://github.com/kapilkhatik-dev/job24x7/releases/latest)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Find and rank jobs from public employer feeds, preview applications, and record confirmed submissions in Excel or Google Sheets. Use the CLI alone or connect Codex or Claude Code.

## See a live search in Codex

![Codex checks a 24-hour and seven-day shortlist for a sample CV, then verifies a Scale AI posting date against Greenhouse](demo/job24x7-demo.gif)

The demo uses a sample CV and live public employer listings. The 24-hour shortlist was empty. Expanding to seven days surfaced a related role with an original posting time verified through Greenhouse.

## Try it in one command

With [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git installed, run the offline demo. It uses fictional jobs in a temporary profile.

```sh
uvx --from "git+https://github.com/kapilkhatik-dev/job24x7.git@v0.6.0" job24x7 demo
```

| Example shortlist | Posting age | Result |
|---|---:|---|
| Atlas Example · Junior Data Analyst | 6 hours | Verified in demo |
| Birch Example · Graduate Data Analyst | 10 hours | Verified in demo |
| Cedar Example · Junior Data Analyst | Unknown | Needs date evidence |

See the [sample shortlist](demo/shortlist.md) and [sample Applications.xlsx](demo/Applications.xlsx).

## Search live without an agent

```sh
uvx --from "git+https://github.com/kapilkhatik-dev/job24x7.git@v0.6.0" job24x7 search --title "Applied AI Engineer" --hours 168 --include-review
```

The CLI fetches and ranks public listings, prints source health, and stores discoveries under `~/.job24x7`. It creates a local Excel tracker when no tracker is configured. Public discovery requires no mailbox credentials.

## Use it in Codex or Claude Code

Give either agent this prompt.

> Install `kapilkhatik-dev/job24x7` from GitHub using the README. Run the offline demo to verify it works.

Manual commands require Python and uvx on the agent host's PATH. The plugin can also reuse a matching local runtime. [Setup and upgrade guide](docs/setup.md)

```sh
# Codex
codex plugin marketplace add kapilkhatik-dev/job24x7
codex plugin add job24x7@job24x7-community

# Claude Code
claude plugin marketplace add kapilkhatik-dev/job24x7
claude plugin install job24x7@job24x7-community
```

In a new session, invoke `$job24x7` in Codex or `/job24x7:job24x7` in Claude Code. Attach your CV to draft a private profile. Choose your posting window and confirm the roles and related titles before saving. Codex or Claude can suggest roles with different titles by comparing job duties with your confirmed CV experience. Job24x7 checks eligibility and posting age before shortlisting.

## Coverage and safety

Job24x7 bundles **19 employer boards** across Ashby, Greenhouse, Lever, SmartRecruiters, and Workable, plus Himalayas. Optional alerts extend coverage to other platforms. Verified results require an original publication time obtained directly from the employer's public ATS feed. [Sources and date rules](docs/sources.md)

Applications default to per-job approval. Dry runs report which answers are available and which require input. The CLI and MCP server have zero employer submission capability. A supported browser session handles any authorized submission. [Safety, privacy, and audit](docs/safety.md)

## Project

[Architecture](docs/architecture.md) · [Roadmap and limits](docs/roadmap.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Releases](https://github.com/kapilkhatik-dev/job24x7/releases)
