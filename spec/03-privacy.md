# Stage 3 — Privacy / Anonymization

## Goal
Replace the patient identifier with a stable, irreversible fake ID across all four clean tables. No raw patient ID, name, address, or other direct identifier may appear in any output table, log, or export from this point forward.

## Starting point (already true from Stage 2)
Names, addresses, SSN, driver's license, passport, and lat/lon were never carried into `*_clean` — they were dropped at normalization time. The only remaining identifier is the patient `Id` (in `patients_clean`) / `PATIENT` (in the other three tables).

## Why removed, not fake-replaced (addressing the brief's literal wording)
The brief says "replace" names/addresses/ID numbers with stable made-up ones. We deliberately deviate for anything other than the patient ID: the patient ID is replaced with a stable fake value because it's structurally required (joins across tables depend on it). Names/addresses/SSN/driver's license/passport are *removed entirely* instead, because nothing downstream — including the aggregate-only Query API — ever uses or displays them. A fake name sitting in an unused column is still a value that could leak through a future bug or export; a column that doesn't exist cannot. This is treated as a stronger reading of "no identifying detail may appear in any output," not a shortcut — stated explicitly here and in WRITEUP.md so it reads as a deliberate decision.

## Actions

1. **Generate a salt** (a random secret string), once, and store it only in a local file that is never exported, printed, or included in any submission output (e.g. `.anon_salt`, added to `.gitignore`). If the file already exists, reuse it — this is what makes the mapping reproducible across multiple runs without needing to persist the mapping table itself.

2. **Build the ID mapping**: for every distinct real `Id` in `patients_clean`, compute
   `fake_id = SHA256(real_id + salt)`, truncated to a short readable form (e.g. first 12 hex characters, or formatted like a UUID). Store this as an in-memory mapping table (`id_mapping`: `real_id`, `fake_id`) for this run — never exported.

3. **Apply the mapping**: produce `patients_anon`, `conditions_anon`, `medications_anon`, `observations_anon` — identical to the `*_clean` tables except the `Id`/`PATIENT` column is replaced by `fake_id`, and the real ID column is dropped entirely (not kept alongside).

4. **Verify no leakage**: after building the anon tables, assert that none of the real patient IDs appear anywhere in them (a simple containment check), and that joins across the four anon tables still work correctly via `fake_id` (i.e. anonymization didn't break referential integrity).

## Output
- `patients_anon`, `conditions_anon`, `medications_anon`, `observations_anon` — the tables the Query API (Stage 4) will actually query against.
- `.anon_salt` — local secret file, excluded from any submission/export.
- A short printed confirmation: distinct patient count before/after (should match), and the leakage check result.

## Note for WRITEUP.md
Because Stage 2 already excluded direct identifiers, Stage 3's job is narrowly scoped to the patient ID itself — worth stating explicitly so it's clear this wasn't skipped, just already handled earlier in the pipeline.