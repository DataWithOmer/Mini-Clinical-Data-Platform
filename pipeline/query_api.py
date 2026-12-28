""" Stage 4: Query API.

Answers the research question against the anonymized tables, and exposes a
general aggregate-count query layer that never returns row-level data and
refuses any count under 10 (small-cell suppression). See spec/04-query-api.md
for the full reasoning, including the differencing-attack mitigation, which
is described there rather than implemented (it's a stateful, cross-request
concern -- out of scope for a single-pass CLI pipeline). """

import duckdb
SUPPRESSION_THRESHOLD = 10

# Single shared helper that enforces small-cell suppression (< SUPPRESSION_THRESHOLD) on every returned count.
def suppressed_count(raw_count: int) -> str:
    if raw_count < SUPPRESSION_THRESHOLD:
        return f"[suppressed: count below {SUPPRESSION_THRESHOLD}]"
    return str(raw_count)

# Returns the raw integer answer to the brief's research question; wrap with suppressed_count() for public display.
def answer_research_question(con: duckdb.DuckDBPyConnection) -> int:
    result = con.execute("""
        WITH first_metformin AS (
            -- Earliest non-null metformin START_DATE per patient (matches metformin_missing_start rule).
            SELECT patient_id, MIN(START_DATE) AS first_metformin_date
            FROM medications_anon
            WHERE is_metformin AND START_DATE IS NOT NULL
            GROUP BY patient_id
        ),
        diabetic_patients AS (
            -- Purpose: any patient with at least one diabetes diagnosis, any date.
            SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes
        ),
        eligible AS (
            -- Diabetic patients aged 18+ at their first metformin date (calendar age via AGE()).
            SELECT fm.patient_id, fm.first_metformin_date
            FROM first_metformin fm
            JOIN diabetic_patients dp ON fm.patient_id = dp.patient_id
            JOIN patients_anon p ON p.patient_id = fm.patient_id
            WHERE DATE_PART('year', AGE(fm.first_metformin_date, p.BIRTHDATE)) >= 18
        )
        -- Count eligible patients with HbA1c > 5.7% strictly after first metformin; cast VALUE here since observations mix types.
        SELECT COUNT(DISTINCT e.patient_id)
        FROM eligible e
        JOIN observations_anon o ON o.patient_id = e.patient_id
        WHERE o.is_hba1c
          AND o.UNITS = '%'  -- excludes any unexpected-unit row flagged (not removed) in Stage 2
          AND TRY_CAST(o.VALUE AS DOUBLE) > 5.7
          AND o.OBS_DATE > e.first_metformin_date
    """).fetchone()[0]

    return result

# General-purpose distinct-patient count query routed through suppressed_count() so the <10 rule always applies.
def count_query(con: duckdb.DuckDBPyConnection, table: str, where_clause: str) -> str:
    raw_count = con.execute(f"""
        SELECT COUNT(DISTINCT patient_id) FROM {table} WHERE {where_clause}
    """).fetchone()[0]
    return suppressed_count(raw_count)


if __name__ == "__main__":
    import sys
    from ingest import load_raw_tables, print_ingestion_report
    from normalize import normalize, print_normalization_report
    from anonymize import anonymize, verify_no_leakage, print_anonymization_report

    # Read the CSV folder from CLI args (default ".") and open an in-memory DuckDB connection.
    data_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    con = duckdb.connect(database=":memory:")

    # Run ingestion, normalization, and anonymization, printing each stage's report.
    print_ingestion_report(load_raw_tables(con, data_dir))
    print_normalization_report(normalize(con))
    anon_report = anonymize(con)
    print_anonymization_report(anon_report, verify_no_leakage(con))

    answer = answer_research_question(con)
    print(f"\n=== Research Question Answer ===")
    print(f"Patients 18+ at first metformin date, with diabetes, with HbA1c > 5.7% after: {answer}")
    print(f"(suppression-wrapped for public display: {suppressed_count(answer)})")

    # Example general query: count diabetic patients overall.
    example = count_query(con, "conditions_anon", "is_diabetes")
    print(f"\nExample general query -- count of diabetic patients: {example}")