# Overview — Mini Clinical Data Platform

## The research question
How many patients aged 18+ when they started metformin, with type 2 diabetes,
had at least one HbA1c above 5.7% after their first metformin date?

- **Type 2 diabetes** = SNOMED code `44054006` (diagnosis from any date counts)
- **First metformin date** = earliest `START` across all metformin medication rows for that patient
- **HbA1c count condition** = measured on a *later calendar day* than the first metformin date (strict, not same-day)
- **HbA1c** = LOINC `4548-4`, unit `%`
- Use calendar dates exactly as written — no timezone shifting

## Data files (confirmed real schema, from `inspect_schema.py` run)
| File | Rows | Key columns |
|---|---|---|
| patients.csv | 3,539 | `Id`, `BIRTHDATE` (date-only), name/address/ID fields |
| conditions.csv | 35,874 | `START` (date-only), `STOP`, `PATIENT`, `CODE`, `DESCRIPTION` |
| medications.csv | 371,210 | `START`/`STOP` (full ISO timestamp + `Z`), `PATIENT`, `CODE`, `DESCRIPTION` |
| observations.csv | 1,480,409 | `DATE` (full ISO timestamp + `Z`), `PATIENT`, `CODE`, `VALUE`, `UNITS` |

Join key: `PATIENT` in conditions/medications/observations = `Id` in patients.csv.

## Pipeline stages
1. **Ingestion** (`spec/01-ingestion.md`) — load raw, capture malformed rows, no type decisions.
2. **Normalization** (`spec/02-normalization.md`) — dates, dedup, blanks, orphan check, drug/diagnosis/lab matching.
3. **Privacy/anonymization** (`spec/03-privacy.md`) — stable hashed IDs, strip all direct identifiers.
4. **Query API** (`spec/04-query-api.md`) — aggregate-only counts, refuse results < 10, differencing-attack mitigation (described, not coded).
5. **Bad-input tests** (`spec/05-bad-inputs.md`) — 3 constructed bad rows + expected pipeline behavior.
6. **Bonuses** (`spec/06-bonuses.md`) — date shifting; standout feature = data-quality dashboard.

## Storage
Local DuckDB, in-process. No cloud DB — reusability (must run on any same-layout folder, one command) and privacy (synthetic PHI shouldn't leave the machine before anonymization) both argue against it.

## Reusability constraint
Data folder path is always a CLI argument (`--data-dir`). No patient IDs, row counts, or the research-question answer are ever hardcoded in logic — only in this spec, as documentation.