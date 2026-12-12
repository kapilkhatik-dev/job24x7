# Job24x7

[![CI](https://github.com/kapilkhatik-dev/job24x7/actions/workflows/ci.yml/badge.svg)](https://github.com/kapilkhatik-dev/job24x7/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/kapilkhatik-dev/job24x7)](https://github.com/kapilkhatik-dev/job24x7/releases/latest)
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![M8ven Score](https://m8ven.ai/badge/mcp/kapilkhatik-dev-job24x7-vsv6h3?v=f26acc66157e280fa04116bbb64a7325)](https://m8ven.ai/mcp/kapilkhatik-dev-job24x7-vsv6h3?s=readme)

Job24x7 is an open-source job search and application tracker for Codex and Claude Code, with a standalone Python CLI. Find recent jobs on public employer boards, compare job duties with your CV, and track confirmed applications in Excel or Google Sheets.

## Quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git, then run the offline demo.

```sh
uvx --from "git+https://github.com/kapilkhatik-dev/job24x7.git@v0.6.0" job24x7 demo
```

The demo uses fictional jobs in a temporary profile. It shows how a shortlist separates jobs with verified posting dates from leads that need a date check. See the [sample shortlist](demo/shortlist.md) and [sample Excel tracker](demo/Applications.xlsx).

## See it in action

![A Codex chat checks a 24-hour shortlist, broadens the search to seven days, and verifies a Scale AI listing’s first publication time in Greenhouse](demo/job24x7-demo.gif)

In this live search with a sample CV, the 24-hour window returned no verified results. A seven-day search surfaced a related role, and Codex checked its original publication time against the employer’s Greenhouse record.

## Use it in Codex or Claude Code

Ask your agent to set it up.

> Install `kapilkhatik-dev/job24x7` from GitHub using its README. Run the offline demo to verify the setup.

For manual installation, have Python 3.11+, Git, and `uvx` on the agent host’s PATH. See the [setup and upgrade guide](docs/setup.md) for an existing runtime.

**Codex**

```sh
codex plugin marketplace add kapilkhatik-dev/job24x7
codex plugin add job24x7@job24x7-community
```

**Claude Code**

```sh
claude plugin marketplace add kapilkhatik-dev/job24x7
claude plugin install job24x7@job24x7-community
```

Open a new session and invoke `$job24x7` in Codex or `/job24x7:job24x7` in Claude Code. Attach your CV, review the extracted experience and target roles, and choose a posting window. The agent can suggest relevant roles with different titles by citing matching duties from the listing and your confirmed CV experience. Job24x7 checks posting age and eligibility before shortlisting.

## Search from the CLI

```sh
uvx --from "git+https://github.com/kapilkhatik-dev/job24x7.git@v0.6.0" job24x7 search --title "Applied AI Engineer" --hours 168 --include-review
```

This searches a seven-day window, ranks listings by title and experience fit, and shows source health. With `--include-review`, leads that need more evidence appear in a separate list from the verified results. The CLI stores discoveries under `~/.job24x7` and creates a local Excel tracker by default. The [setup guide](docs/setup.md#private-profile-and-tracker) covers using a different tracker.

## Coverage, privacy, and application approval

- **Sources and freshness.** Job24x7 checks a curated set of employer boards across Ashby, Greenhouse, Lever, SmartRecruiters, and Workable, plus Himalayas. A verified result needs an original publication time from a supported public employer source. Coverage varies by employer and role. [Sources and date rules](docs/sources.md)
- **Private setup.** The demo and public search require no mailbox or Google credentials. Job alerts and Google Sheets are optional. A connected agent can read profile fields through its tools. [Credentials and data](docs/safety.md#credentials-and-data)
- **Application review.** A dry run reports missing answers. Job24x7 requires a signed review before reserving an application. A supported browser can submit after approval, and Job24x7 records the application after employer confirmation. [Application guardrails and audit](docs/safety.md)

## Documentation and support

- [Setup and upgrades](docs/setup.md) · [Architecture](docs/architecture.md) · [Roadmap and limits](docs/roadmap.md)
- [Changelog](CHANGELOG.md) · [Releases](https://github.com/kapilkhatik-dev/job24x7/releases) · [Project site](https://kapilkhatik-dev.github.io/job24x7/)

Job24x7 is maintained by [Kapil Khatik](https://github.com/kapilkhatik-dev) and released under the [MIT license](LICENSE). Use [GitHub Issues](https://github.com/kapilkhatik-dev/job24x7/issues) to report a bug or request a source. See the [contribution guide](CONTRIBUTING.md) for development and testing.
