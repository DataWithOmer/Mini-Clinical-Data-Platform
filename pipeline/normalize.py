""" Stage 2: Normalization.

Takes the raw (all-text) tables from ingest.py and produces clean, typed
tables, logging exactly how many rows each rule affected. Nothing here
guesses at wrong values -- it only reformats known-safe things (dates,
whitespace) and otherwise flags/excludes rows it can't trust. """

import duckdb

def normalize(con: duckdb.DuckDBPyConnection) -> dict:
    """
    Reads *_raw tables (created by ingest.load_raw_tables) and produces
    *_clean tables plus a normalization_rejects log.
    Returns a report dict: {rule_name: rows_affected}.
    """
    report = {}

    # A single place to log every row we exclude or flag, with a reason.
    con.execute("""
        CREATE OR REPLACE TABLE normalization_rejects (
            source_table VARCHAR,
            row_key VARCHAR,
            rule VARCHAR,
            reason VARCHAR
        )
    """)

    # --- Rule: orphan patient check (applies to conditions, medications, observations) ---
    for table, key_col in [("conditions", "ENCOUNTER"), ("medications", "ENCOUNTER"), ("observations", "ENCOUNTER")]:
        orphan_count = con.execute(f"""
            INSERT INTO normalization_rejects
            SELECT '{table}', {key_col}, 'orphan_patient', 'PATIENT not found in patients_raw.Id'
            FROM {table}_raw
            WHERE PATIENT NOT IN (SELECT Id FROM patients_raw)
            RETURNING 1
        """).fetchall()
        report[f"orphan_patient_{table}"] = len(orphan_count)

    # --- Rule: missing required fields (CODE or PATIENT blank) ---
    for table in ["conditions", "medications", "observations"]:
        missing_count = con.execute(f"""
            INSERT INTO normalization_rejects
            SELECT '{table}', COALESCE(ENCOUNTER, 'unknown'), 'missing_required_field',
                   'blank CODE or PATIENT'
            FROM {table}_raw
            WHERE (CODE IS NULL OR TRIM(CODE) = '')
               OR (PATIENT IS NULL OR TRIM(PATIENT) = '')
            RETURNING 1
        """).fetchall()
        report[f"missing_required_field_{table}"] = len(missing_count)

    # --- Rule: exact duplicate rows (keep one via DISTINCT, log every extra copy) ---
    key_col_by_table = {
        "patients": "Id",
        "conditions": "ENCOUNTER",
        "medications": "ENCOUNTER",
        "observations": "ENCOUNTER",
    }
    for table, key_col in key_col_by_table.items():
        total_before = con.execute(f"SELECT COUNT(*) FROM {table}_raw").fetchone()[0]
        distinct_count = con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT * FROM {table}_raw)").fetchone()[0]
        extra_dupes = total_before - distinct_count
        report[f"duplicate_rows_{table}"] = extra_dupes

        if extra_dupes:
            # Build an explicit column list because PARTITION BY doesn't accept `.*`.
            cols = [row[0] for row in con.execute(f"DESCRIBE {table}_raw").fetchall()]
            col_list = ", ".join(f'"{c}"' for c in cols)
            con.execute(f"""
                INSERT INTO normalization_rejects
                SELECT '{table}', {key_col}, 'duplicate_row',
                       'exact duplicate of another row, extra copy removed'
                FROM (
                    SELECT *, ROW_NUMBER() OVER (PARTITION BY {col_list} ORDER BY {key_col}) AS rn
                    FROM {table}_raw
                )
                WHERE rn > 1
            """)

    # --- Build patients_clean: typed BIRTHDATE/DEATHDATE, blanks -> NULL ---
    con.execute("""
        CREATE OR REPLACE TABLE patients_clean AS
        SELECT DISTINCT
            Id,
            TRY_CAST(BIRTHDATE AS DATE) AS BIRTHDATE,
            NULLIF(TRIM(DEATHDATE), '')::DATE AS DEATHDATE,
            NULLIF(TRIM(MARITAL), '') AS MARITAL,
            NULLIF(TRIM(RACE), '') AS RACE,
            NULLIF(TRIM(ETHNICITY), '') AS ETHNICITY,
            NULLIF(TRIM(GENDER), '') AS GENDER,
            NULLIF(TRIM(ZIP), '') AS ZIP,
            TRY_CAST(HEALTHCARE_EXPENSES AS DOUBLE) AS HEALTHCARE_EXPENSES,
            TRY_CAST(HEALTHCARE_COVERAGE AS DOUBLE) AS HEALTHCARE_COVERAGE
            -- Direct/near-direct identifiers (SSN, name, address, lat/lon, etc.) are dropped here.
        FROM patients_raw
        WHERE Id IS NOT NULL AND TRIM(Id) != ''
    """)

    # --- Build conditions_clean: typed dates, orphan/missing excluded, deduped ---
    con.execute("""
        CREATE OR REPLACE TABLE conditions_clean AS
        SELECT DISTINCT
            TRY_CAST(START AS DATE) AS START_DATE,
            NULLIF(TRIM(STOP), '')::DATE AS STOP_DATE,
            PATIENT,
            ENCOUNTER,
            CODE,
            DESCRIPTION,
            (CODE = '44054006') AS is_diabetes
        FROM conditions_raw
        WHERE PATIENT IN (SELECT Id FROM patients_clean)
          AND CODE IS NOT NULL AND TRIM(CODE) != ''
    """)

    # --- Build medications_clean: timestamps truncated to DATE, metformin flag ---
    con.execute("""
        CREATE OR REPLACE TABLE medications_clean AS
        SELECT DISTINCT
            TRY_CAST(START AS TIMESTAMP)::DATE AS START_DATE,
            TRY_CAST(NULLIF(TRIM(STOP), '') AS TIMESTAMP)::DATE AS STOP_DATE,
            PATIENT,
            ENCOUNTER,
            CODE,
            DESCRIPTION,
            TRY_CAST(BASE_COST AS DOUBLE) AS BASE_COST,
            TRY_CAST(TOTALCOST AS DOUBLE) AS TOTALCOST,
            TRY_CAST(DISPENSES AS INTEGER) AS DISPENSES,
            NULLIF(TRIM(REASONCODE), '') AS REASONCODE,
            NULLIF(TRIM(REASONDESCRIPTION), '') AS REASONDESCRIPTION,
            (DESCRIPTION ILIKE '%metformin%') AS is_metformin
            -- PAYER is dropped here because there is no payer table and no query needs it.
        FROM medications_raw
        WHERE PATIENT IN (SELECT Id FROM patients_clean)
          AND CODE IS NOT NULL AND TRIM(CODE) != ''
    """)

    # Log metformin rows where the date couldn't be parsed (can't be used for first-date calc)
    metformin_missing_start = con.execute("""
        INSERT INTO normalization_rejects
        SELECT 'medications', ENCOUNTER, 'metformin_missing_start',
               'metformin row with unparseable START date, excluded from first-date calc'
        FROM medications_clean
        WHERE is_metformin AND START_DATE IS NULL
        RETURNING 1
    """).fetchall()
    report["metformin_missing_start"] = len(metformin_missing_start)

    # --- Build observations_clean: timestamps truncated, HbA1c flag + unit check ---
    con.execute("""
        CREATE OR REPLACE TABLE observations_clean AS
        SELECT DISTINCT
            TRY_CAST(DATE AS TIMESTAMP)::DATE AS OBS_DATE,
            PATIENT,
            ENCOUNTER,
            CODE,
            VALUE,
            UNITS,
            (CODE = '4548-4') AS is_hba1c
        FROM observations_raw
        WHERE PATIENT IN (SELECT Id FROM patients_clean)
          AND CODE IS NOT NULL AND TRIM(CODE) != ''
    """)

    # Flag HbA1c rows with an unexpected unit -- don't guess-convert, just flag.
    unexpected_unit = con.execute("""
        INSERT INTO normalization_rejects
        SELECT 'observations', ENCOUNTER, 'unexpected_unit',
               'HbA1c row with UNITS = ' || COALESCE(UNITS, 'NULL') || ' instead of %'
        FROM observations_clean
        WHERE is_hba1c AND (UNITS IS NULL OR UNITS != '%')
        RETURNING 1
    """).fetchall()
    report["hba1c_unexpected_unit"] = len(unexpected_unit)

    return report

# Print the normalization summary counts per rule.
def print_normalization_report(report: dict) -> None:
    print("\n=== Normalization Report ===")
    for rule, count in report.items():
        print(f"{rule:35s}  affected={count:>6,}")

if __name__ == "__main__":
    import sys
    from ingest import load_raw_tables, print_ingestion_report

    # Use the first CLI argument as the CSV folder, defaulting to the current directory.
    data_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    # Open an in-memory DuckDB connection so no raw data is written to disk.
    con = duckdb.connect(database=":memory:")

    # Load all raw CSVs and print the ingestion summary.
    ingest_report = load_raw_tables(con, data_dir)
    print_ingestion_report(ingest_report)

    # Normalize the raw tables and print the rule-by-rule summary.
    norm_report = normalize(con)
    print_normalization_report(norm_report)

    print("\n=== Clean table row counts ===")
    for table in ["patients_clean", "conditions_clean", "medications_clean", "observations_clean"]:
        count = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"{table:20s}  {count:>9,}")

    # Export every rejected/flagged row to a CSV you can actually open and look at.
    total_rejects = con.execute("SELECT COUNT(*) FROM normalization_rejects").fetchone()[0]
    print(f"\n=== normalization_rejects: {total_rejects:,} rows logged ===")
    if total_rejects:
        con.execute("COPY normalization_rejects TO 'normalization_rejects.csv' (HEADER, DELIMITER ',')")
        print("Full list written to normalization_rejects.csv")
        print("\nBreakdown by rule:")
        print(con.execute("""
            SELECT source_table, rule, COUNT(*) AS n
            FROM normalization_rejects
            GROUP BY source_table, rule
            ORDER BY source_table, rule
        """).df())