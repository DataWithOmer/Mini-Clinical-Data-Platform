# Bonus — Date Shifting

## Goal
Shift every date for a given patient by the same random amount, across all 4 tables. The research-question answer (66) must not change.

## Rule
- Pick ONE random offset per patient (e.g. "-842 days"), not one offset for everyone.
- Apply that same offset to every date column for that patient: `BIRTHDATE`, `DEATHDATE`, `conditions.START/STOP`, `medications.START/STOP`, `observations.DATE`.
- Use each patient's `patient_id` (the fake anonymized ID) to decide their offset, so the same patient always gets the same offset within one run.

## Why the answer can't change
The research question only cares about gaps between dates (age in years, "is this date after that date"), not the actual calendar dates themselves. Shifting every date for a patient by the same amount keeps every gap between their own dates exactly the same — so age-at-metformin-start and the HbA1c-after-metformin check both still come out identical.

## What to build
1. A function `shift_patient_dates(con)` that:
   - Generates one random day-offset per `patient_id` (store it in a table, e.g. `date_shift_offsets(patient_id, offset_days)`).
   - Applies the offset to every date column in `patients_anon`, `conditions_anon`, `medications_anon`, `observations_anon`, producing shifted versions (or updating in place).
2. Re-run `answer_research_question()` on the shifted tables.
3. Print both answers side by side to prove they match.

## Output expected
```
Answer before shifting: 66
Answer after shifting:  66
MATCH: date shifting did not change the result.
```