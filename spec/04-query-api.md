# Stage 4 — Query API

## Goal
Answer the research question from the anonymized tables, and provide a general aggregate-count query layer that never exposes row-level data and refuses any count under 10.

## The research question
Patients who are 18+ at their first metformin date, have type 2 diabetes, with at least one HbA1c > 5.7% measured strictly after that first metformin date.

## Query logic
1. **First metformin date per patient** — `MIN(START_DATE)` over `medications_anon` rows where `is_metformin = true` and `START_DATE IS NOT NULL` (rows with an unparseable start date, logged in Stage 2, are excluded from this calculation — they still exist in the table otherwise).
2. **Age at that date** — `DATE_PART('year', AGE(first_metformin_date, BIRTHDATE)) >= 18`. `AGE()` computes a true calendar age (accounts for whether the birthday has occurred yet that year), not a naive year-subtraction.
3. **Diabetes** — patient has at least one `conditions_anon` row with `is_diabetes = true` (any date, per the brief).
4. **Qualifying HbA1c** — at least one `observations_anon` row with `is_hba1c = true`, `OBS_DATE > first_metformin_date` (strictly later, not same-day), and `VALUE > 5.7`.
5. Final count = number of distinct patients satisfying all of the above.

## Why VALUE is cast to DOUBLE here, not in Stage 2
`observations_clean`/`observations_anon` keep `VALUE` as text, because `observations.csv` holds many different observation types (`TYPE` column), not all numeric — forcing every `VALUE` to a number in Stage 2 would be wrong for non-numeric observation types. Casting `VALUE` to a number is only correct in the specific context of an HbA1c comparison, so it happens here, scoped to this one query, via `TRY_CAST(VALUE AS DOUBLE)`.

## General aggregate query layer
- Any count query (count patients by diagnosis / drug / lab threshold) returns **only an aggregate number**, never row-level records.
- **Suppression rule**: if the resulting count is less than 10, refuse to return it — respond with a refusal, not the real number and not a rounded/fuzzed one.

## Differencing-attack mitigation (described, not coded — per brief)
A differencing attack: someone asks `count(diabetic patients) = 47`, then `count(diabetic patients AND NOT female) = 46`, and subtracts to learn one person's status.

Plan if this were productionized:
- **Track Query history**: keep a short log of each user's recent queries. If a new one looks like an old one with just one small change, flag it — that pattern is the actual sign of this attack.
- **Differential privacy**: shift every returned number up or down by a tiny random amount, so two similar queries don't give an exact, subtractable difference.
- **Rate Limiting**: if a user keeps asking near-identical queries, limit how fast they can keep going.

Not coded here because it needs memory *across* separate queries over time, which a single-run script doesn't have — the `<10` suppression rule (which IS coded) is the first line of defense regardless.

## Output
- A function answering the research question directly, returning the final count.
- A general `count_query()` function usable for other diagnosis/drug/lab questions (anticipates the final round's new question).
- Suppression enforced in one shared place, not duplicated per query.