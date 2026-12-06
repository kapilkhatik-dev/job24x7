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
    agent --> request["Application approval request"]
    request --> reviewer["Independent reviewer signs"]
    reviewer --> reserve["SQLite consumes approval and reserves once"]
    reserve --> browser["Authorized employer browser session"]
    browser --> receipt["Observed receipt and local outbox"]
    receipt --> tracker["Excel or Google Sheets"]
```

- `collect_jobs.py` normalizes provider data and stores timestamp provenance. `source_http.py` bounds public feed responses. `workbook_import.py` reads saved OOXML tracker data.
- `matching.py` handles primary and related titles and experience fit.
- `workflow.py` prepares forms, reserves attempts, records receipts, and synchronizes the selected tracker. `approval.py` verifies signatures from the independent reviewer. The tracker sync worker serializes destination writes separately from the application database.
- `mcp_server.py` exposes the local workflows. `cli.py` also runs them without an agent.
