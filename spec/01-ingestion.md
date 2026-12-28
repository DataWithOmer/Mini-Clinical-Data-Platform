# Stage 1 — Ingestion

## Goal
Load all four CSVs into one store without crashing or silently dropping rows.

## Rules
- Load `patients.csv`, `conditions.csv`, `medications.csv`, `observations.csv` into DuckDB tables (`<name>_raw`).
- Everything loads as text (`all_varchar = true`) — no type/format decisions here, that's Stage 2's job.
- Use DuckDB's native `store_rejects` so any row that fails to parse (wrong column count, encoding issue, etc.) is captured with its exact error reason, instead of being skipped or crashing the load. DuckDB tracks this in two shared tables across the whole session — `reject_scans` (one row per file scanned) and `reject_errors` (one row per bad row, linked to `reject_scans` by `file_id`) — not a separate table per file.
- Data directory is passed in as a parameter (CLI arg) — never hardcoded.

## Output
- `{table}_raw` for each of the 4 files.
- `reject_scans` / `reject_errors` (DuckDB's own shared tables) only if any malformed row was actually caught, filtered by `file_path` per file when reporting.
- A printed report: loaded-row count + rejected-row count per file.

## Confirmed result (real data)
patients=3,539, conditions=35,874, medications=371,210, observations=1,480,409 — all loaded, 0 rejected. No structurally malformed rows in the official dataset.

## Not handled here (deferred to Stage 2)
- Duplicate rows
- Blank/missing field handling
- Orphan `PATIENT` IDs (patient not in patients.csv)
- Date/timestamp format differences
- Drug name matching, unit checks