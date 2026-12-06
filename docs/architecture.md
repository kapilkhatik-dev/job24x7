# Architecture

```mermaid
flowchart LR
    feeds["Public ATS feeds and optional alerts"] --> collect["Read-only collector"]
    collect --> store["SQLite discovery database"]
    profile["Private profile"] --> match["Title, level, and date matching"]
    store --> match
    match --> cli["Ranked CLI output"]
    match --> agent["Codex or Claude Code via MCP"]
    profile --> plan["Local dry run and form preparation"]
    plan --> agent
    agent --> browser["Authorized employer browser session"]
    browser --> receipt["Observed receipt and local outbox"]
    receipt --> tracker["Excel or Google Sheets"]
```

- `collect_jobs.py` normalizes provider data and stores timestamp provenance.
- `matching.py` handles primary and related titles and experience fit.
- `workflow.py` prepares forms, reserves attempts, records receipts, and synchronizes the selected tracker.
- `mcp_server.py` exposes the local workflows. `cli.py` also runs them without an agent.
