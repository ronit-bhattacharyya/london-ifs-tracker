# Change-feed API and refresh semantics

`GET /api/changes` returns recent records from `data/daily_changelog.json`, newest first, and a `refresh_status` object from `data/last_refresh_status.json` when available. `refresh_status` is `running`, `completed`, `failed`, or `interrupted`; failure entries expose only the exception type, not the exception text or local path. `--no-promote` staging runs do not change the production refresh status. If the status file is absent, `refresh_status` is `null` and the UI relies on the recorded history.

The current diff compares the published index with the previous index. It emits only generic `coverage_changed`, `compliance_changed`, and `index_details_changed` events. These are tracker-index observations, not verified council activity. They do not provide a stable source-row identity or establish historical amounts, corrections, additions, removals, or withdrawals. The UI names the authority and run date, uses the fixed `2025/26` reporting period, and links to the current source when available. Review the source before treating a tracker event as evidence of a council change.

Older records may contain aggregate added/removed row counts without generic events. The UI labels these as historical aggregate-only entries, does not expose internal pot IDs, and does not assign the counts to a borough. A borough filter cannot show those entries as borough changes.

Completed runs with no tracked event are described as checks with no material change recorded. A failed, interrupted, or still-running production refresh is shown separately and is never presented as a no-change result. Routine successful checks are collapsed; the latest check and expandable technical refresh history remain available. If the status file cannot be read, the UI reports that refresh status is unavailable rather than treating missing status as a successful check.

`remote_events` are populated only when the refresh runs with `--check-remote`. They report HTTP header observations for configured source URLs; they do not fetch or verify a document revision and do not replace the citations and page references stored with indexed records.

The API validates the retrieval database before serving index-backed routes and uses a read-only SQLite transaction for the duration of each request. This keeps one response on one index revision while a refresh publishes a replacement database.
