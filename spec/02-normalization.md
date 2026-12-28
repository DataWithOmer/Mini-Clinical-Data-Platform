# Stage 2 — Normalization

## Goal
Turn the raw tables into one clean, typed, de-duplicated set — and report exactly how many rows each rule affected.

## Rules (each must report an affected-row count)

1. **Date/timestamp standardization**
   - `patients.BIRTHDATE`, `conditions.START/STOP` → date-only already.
   - `medications.START/STOP`, `observations.DATE` → full ISO timestamp with `Z`.
   - Standardize all to a single `DATE` type (truncate timestamps to calendar date) for comparison purposes, per the brief's "use the calendar date as written" rule.

2. **Orphan-patient check**
   - Every `PATIENT` value in conditions/medications/observations must exist as an `Id` in `patients_raw`.
   - Any row referencing an unknown patient → logged to a rejects table with reason `unknown_patient_id`, excluded from clean tables.

3. **Blank/missing field handling**
   - Blank `STOP` dates in conditions/medications = still-active (expected, not an error) — keep as NULL, don't reject.
   - Blank `ZIP` in patients = keep as NULL (not identity-critical for the research question).
   - Blank `CODE` or `PATIENT` in conditions/medications/observations = reject, reason `missing_required_field`.

4. **Duplicate rows**
   - Exact full-row duplicates (same values in every column) → drop, keep one, log count removed per table.

5. **Drug name matching (metformin)**
   - Match `medications.DESCRIPTION ILIKE '%metformin%'` — not a single RxNorm code, since formulations vary (e.g. code `860975` is one of several).

6. **Diabetes diagnosis**
   - Match `conditions.CODE = '44054006'` exactly (SNOMED), not description text.

7. **HbA1c observations**
   - Match `observations.CODE = '4548-4'`.
   - Check `UNITS = '%'`; if any HbA1c row has a different unit, log it separately as `unexpected_unit` rather than silently converting or dropping — flag for manual/explicit handling.

## Output
- Clean, typed tables: `patients_clean`, `conditions_clean`, `medications_clean`, `observations_clean`.
- A normalization report: rule name → rows affected, for all 7 rules above.
- One shared `normalization_rejects` table (not per-file) with `source_table`, a row key, `rule`, and `reason` per excluded/flagged row — exportable to CSV for inspection and for the data-quality dashboard.
- Boolean flag columns (`is_metformin` in medications_clean, `is_diabetes` in conditions_clean, `is_hba1c` in observations_clean) mark which rows match the research question's criteria. **Flags do not remove or filter rows** — every row stays in the clean tables regardless of its flag value. Filtering to a specific cohort (e.g. "only diabetic patients on metformin") happens at query time in Stage 4, not here — so the clean dataset stays queryable for any future question, including a new one introduced live in the final round.

## Decided: metformin rows with blank START
A metformin row with a blank `START` is kept in `medications_clean` (it's still a real record), but it is **excluded from the "first metformin date" calculation** specifically, since that calculation needs a real date to take a minimum over. This is logged as its own count under a rule called `metformin_missing_start`, separate from the general `missing_required_field` rule (which only covers blank `CODE`/`PATIENT`).

## Rule 5 (metformin) — checked against real data
In this dataset, metformin appears under exactly one description/code pair: `"24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"` / code `860975`. We still match on `DESCRIPTION ILIKE '%metformin%'` rather than hardcoding that one code, because RxNorm assigns separate codes per dose/formulation in general (immediate-release, different mg strengths, combination products) — a different data folder could contain metformin under additional codes we haven't seen, and the pipeline must still catch them without modification (reusability requirement).

## Why CODE/diabetes/HbA1c are matched by code, metformin by text
- Diabetes (`CODE = '44054006'`) and HbA1c (`CODE = '4548-4'`) are matched by exact code because the brief specifies the exact code, and because text matching risks catching similarly-worded but different diagnoses/tests (e.g. gestational diabetes, a different hemoglobin-related test).
- Metformin is matched by text because, unlike the two above, no single code is guaranteed to cover every formulation that might exist in another data folder — text matching is the more general, reusable choice here specifically.
- `CODE` being blank is still a reject condition for all three tables regardless of which matching strategy is used downstream — a row with no code at all can't support any future query against the clean dataset, not just the three we currently care about.

## Clean table columns
Clean tables keep **all non-identifying columns** from the raw files, not only the ones needed for the current research question (e.g. `MARITAL`, `HEALTHCARE_EXPENSES`, `BASE_COST`, `REASONCODE` are retained). Only direct/near-direct identifiers are dropped at this stage (names, SSN, driver's license, passport, exact address, lat/lon) — these were always going to be removed by Stage 3 anyway, so there's no reason to carry them through Stage 2 first. Reasoning: the brief frames this as "one clean, private dataset that researchers can query," and the final round introduces a *new* research question live — the dataset should already support that without a pipeline change.