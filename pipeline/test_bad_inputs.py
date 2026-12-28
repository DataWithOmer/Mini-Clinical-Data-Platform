"""
Builds a tiny sample dataset with a few good rows and 4 bad rows, runs it
through the real pipeline, and checks each bad row was handled correctly.
No real data needed -- everything here is made up.
"""

import sys
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))
from normalize import normalize
from anonymize import anonymize
from query_api import count_query

# Create a small in-memory sample dataset mixing 2 valid patients with bad input rows.
def build_sample_data(con: duckdb.DuckDBPyConnection) -> None:
    # Seed 2 valid patients (p1, p2) in patients_raw.
    con.execute("""
        CREATE TABLE patients_raw (Id VARCHAR, BIRTHDATE VARCHAR, DEATHDATE VARCHAR,
            MARITAL VARCHAR, RACE VARCHAR, ETHNICITY VARCHAR, GENDER VARCHAR,
            ZIP VARCHAR, HEALTHCARE_EXPENSES VARCHAR, HEALTHCARE_COVERAGE VARCHAR)
    """)
    con.execute("""
        INSERT INTO patients_raw VALUES
        ('p1', '1980-01-01', '', 'M', 'white', 'nonhispanic', 'M', '12345', '1000', '500'),
        ('p2', '1970-05-05', '', 'S', 'black', 'nonhispanic', 'F', '54321', '2000', '800')
    """)

    # Add diabetes diagnoses for both valid patients.
    con.execute("""
        CREATE TABLE conditions_raw (START VARCHAR, STOP VARCHAR, PATIENT VARCHAR,
            ENCOUNTER VARCHAR, CODE VARCHAR, DESCRIPTION VARCHAR)
    """)
    con.execute("""
        INSERT INTO conditions_raw VALUES
        ('2010-01-01', '', 'p1', 'e1', '44054006', 'Diabetes'),
        ('2010-01-01', '', 'p2', 'e2', '44054006', 'Diabetes')
    """)

    # Add metformin rows including an invalid date (p2) and an orphan patient (p999).
    con.execute("""
        CREATE TABLE medications_raw (START VARCHAR, STOP VARCHAR, PATIENT VARCHAR,
            PAYER VARCHAR, ENCOUNTER VARCHAR, CODE VARCHAR, DESCRIPTION VARCHAR,
            BASE_COST VARCHAR, PAYER_COVERAGE VARCHAR, DISPENSES VARCHAR,
            TOTALCOST VARCHAR, REASONCODE VARCHAR, REASONDESCRIPTION VARCHAR)
    """)
    con.execute("""
        INSERT INTO medications_raw VALUES
        ('2015-01-01T00:00:00Z', '', 'p1', 'pay1', 'e3', '860975', '24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet', '2', '0', '30', '60', '', ''),
        ('2015-01-01T00:00:00Z', '', 'p2', 'pay1', 'e4', '860975', '24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet', '2', '0', '30', '60', '', ''),
        -- BAD INPUT 2: broken date (not a real date)
        ('2099-99-99', '', 'p2', 'pay1', 'e5', '860975', '24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet', '2', '0', '30', '60', '', ''),
        -- BAD INPUT 1: unknown patient (p999 doesn't exist in patients_raw)
        ('2015-01-01T00:00:00Z', '', 'p999', 'pay1', 'e6', '860975', '24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet', '2', '0', '30', '60', '', '')
    """)

    # Add HbA1c observations including one valid (%) and one wrong-unit (mmol/mol) row.
    con.execute("""
        CREATE TABLE observations_raw (DATE VARCHAR, PATIENT VARCHAR, ENCOUNTER VARCHAR,
            CODE VARCHAR, DESCRIPTION VARCHAR, VALUE VARCHAR, UNITS VARCHAR, TYPE VARCHAR)
    """)
    con.execute("""
        INSERT INTO observations_raw VALUES
        ('2020-01-01T00:00:00Z', 'p1', 'e7', '4548-4', 'HbA1c', '7.5', '%', 'numeric'),
        -- BAD INPUT 3: wrong unit (should NOT count as a valid HbA1c reading)
        ('2020-01-01T00:00:00Z', 'p2', 'e8', '4548-4', 'HbA1c', '60', 'mmol/mol', 'numeric')
    """)


# Run the pipeline on the sample data and verify all 4 bad-input guardrails.
def run_tests() -> None:
    # Open an in-memory DB, seed sample rows, then run normalization and anonymization.
    con = duckdb.connect(database=":memory:")
    build_sample_data(con)
    normalize(con)
    anonymize(con)

    # Check 1: verify the unknown patient (p999) row was logged as orphan_patient.
    print("=== Bad Input 1: Unknown patient (p999) ===")
    result = con.execute("""
        SELECT COUNT(*) FROM normalization_rejects WHERE rule = 'orphan_patient'
    """).fetchone()[0]
    print(f"PASS: p999's row was rejected as orphan_patient" if result > 0 else "FAIL: not caught")

    # Check 2: verify the broken date became NULL safely and was logged.
    print("\n=== Bad Input 2: Broken date (2099-99-99) ===")
    result = con.execute("""
        SELECT COUNT(*) FROM normalization_rejects WHERE rule = 'metformin_missing_start'
    """).fetchone()[0]
    print(f"PASS: broken date logged as metformin_missing_start, no crash" if result > 0 else "FAIL: not caught")

    # Check 3: verify the mmol/mol HbA1c reading was flagged as unexpected_unit.
    print("\n=== Bad Input 3: Wrong unit (mmol/mol instead of %) ===")
    flagged = con.execute("""
        SELECT COUNT(*) FROM normalization_rejects WHERE rule = 'unexpected_unit'
    """).fetchone()[0]
    print(f"PASS: wrong-unit row flagged" if flagged > 0 else "FAIL: not flagged")

    # Check 4: verify a single-patient query is suppressed (count < 10).
    print("\n=== Bad Input 4: Query built to single out one patient ===")
    narrow_result = count_query(con, "conditions_anon", "is_diabetes AND patient_id = (SELECT patient_id FROM patients_anon LIMIT 1)")
    print(f"Result: {narrow_result}")
    print("PASS: refused, count too small" if "suppressed" in narrow_result else "FAIL: should have been refused")

if __name__ == "__main__":
    run_tests()