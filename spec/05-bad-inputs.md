# Stage 5 — Bad Input Tests

## Goal
Show the pipeline handles bad data safely — no crash, no silent wrong answer.

## The 4 bad inputs

1. **Unknown patient** — a row with a `PATIENT` ID that doesn't exist in `patients.csv`.
   Expected: row is dropped, logged as `orphan_patient`.

2. **Broken date** — a metformin row with a date that isn't a real date (e.g. `"2099-99-99"`).
   Expected: date becomes `NULL` (no crash), row is kept but logged as `metformin_missing_start`, and is not used for the "first metformin date" calculation.

3. **Wrong unit** — an HbA1c result recorded in `mmol/mol` instead of `%`.
   Expected: flagged as `unexpected_unit`, excluded from the research-question count.

4. **Query built to single out one patient** — asking a count for a very specific, narrow group.
   Expected: the Query API refuses to answer (count is under 10).

## How we test it
A small script builds a few good rows plus these 4 bad rows directly in memory, runs them through `normalize()` and `anonymize()`, and checks each bad row was handled the right way — no real data needed.