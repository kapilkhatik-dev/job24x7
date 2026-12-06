# Contributing to Job24x7

Open a bug report or source request with a reproducible example. Use synthetic candidate data. For a public board adapter, include its official GET documentation, a public board slug, and the source's stated date semantics.

```sh
python -m pip install ".[mcp]"
python -m unittest discover -s tests -v
python -m job24x7.cli demo
```

Use saved synthetic responses for adapter tests. Check both the successful and missing-date paths. Add focused tests for changes to submission state, tracker writes, or permissions. The CI suite runs without mailbox, Sheets, or employer credentials. Keep real CVs, credentials, emails, and application receipts out of issues and branches.
