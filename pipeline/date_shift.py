""" Bonus: Date Shifting: 

Shifts every date for each patient by one random (but fixed, per-patient)
offset, across all four anonymized tables. Proves the research question's
answer doesn't change -- because the answer only depends on gaps between
dates, not the actual calendar dates. See spec/06-bonuses.md. """

import random
import duckdb

# Purpose: which date column(s) each table needs shifted.
DATE_COLUMNS = {
    "patients_anon": ["BIRTHDATE", "DEATHDATE"],
    "conditions_anon": ["START_DATE", "STOP_DATE"],
    "medications_anon": ["START_DATE", "STOP_DATE"],
    "observations_anon": ["OBS_DATE"],
}

# Purpose: give every patient one random day-offset, stored so the SAME
# offset is applied to all of that patient's dates in every table.
def generate_offsets(con: duckdb.DuckDBPyConnection) -> None:
    patient_ids = [row[0] for row in con.execute("SELECT patient_id FROM patients_anon").fetchall()]
    offsets = [(pid, random.randint(-1000, 1000)) for pid in patient_ids]

    con.execute("CREATE OR REPLACE TABLE date_shift_offsets (patient_id VARCHAR, offset_days INTEGER)")
    con.executemany("INSERT INTO date_shift_offsets VALUES (?, ?)", offsets)

# Purpose: rebuild one table with its date columns shifted by each
# patient's offset. NULL dates stay NULL automatically (NULL + anything = NULL).
def shift_table_dates(con: duckdb.DuckDBPyConnection, table: str, date_cols: list) -> None:
    other_cols = [
        row[0] for row in con.execute(f"DESCRIBE {table}").fetchall()
        if row[0] not in date_cols
    ]
    shifted_exprs = [f'"{col}" + (o.offset_days || \' days\')::INTERVAL AS "{col}"' for col in date_cols]
    passthrough = [f't."{col}"' for col in other_cols]

    con.execute(f"""
        CREATE OR REPLACE TABLE {table} AS
        SELECT {', '.join(passthrough)}, {', '.join(shifted_exprs)}
        FROM {table} t
        JOIN date_shift_offsets o ON t.patient_id = o.patient_id
    """)

# Purpose: the main entry point -- shifts every table's dates in one call.
def shift_patient_dates(con: duckdb.DuckDBPyConnection) -> None:
    generate_offsets(con)
    for table, date_cols in DATE_COLUMNS.items():
        shift_table_dates(con, table, date_cols)

if __name__ == "__main__":
    import sys
    from ingest import load_raw_tables
    from normalize import normalize
    from anonymize import anonymize
    from query_api import answer_research_question

    data_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    con = duckdb.connect(database=":memory:")

    load_raw_tables(con, data_dir)
    normalize(con)
    anonymize(con)

    answer_before = answer_research_question(con)
    shift_patient_dates(con)
    answer_after = answer_research_question(con)

    print(f"Answer before shifting: {answer_before}")
    print(f"Answer after shifting:  {answer_after}")
    print("MATCH: date shifting did not change the result." if answer_before == answer_after
          else "MISMATCH: something is wrong -- shifting changed the answer.")