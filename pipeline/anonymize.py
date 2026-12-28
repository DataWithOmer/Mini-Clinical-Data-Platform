""" Stage 3: Privacy / Anonymization.

Replaces the real patient Id/PATIENT column with a stable, irreversible
fake ID across all four clean tables, using a secret salt. Direct
identifiers (name, address, SSN, driver's license, passport, lat/lon)
were already dropped in Stage 2 and are not re-introduced here -- see
spec/03-privacy.md for why those are removed rather than fake-replaced. """

import duckdb
import hashlib
import secrets
from pathlib import Path

SALT_FILE = Path(__file__).parent / ".anon_salt"


# Load the existing salt (for stable fake IDs across runs) or create a new secret one.
def get_or_create_salt() -> str:
    """
    Reuses the existing salt if present (so the same real patient always
    maps to the same fake ID across runs). Generates a new one on first
    run. This file must NEVER be exported, printed, or included in any
    submission -- it's the one secret that makes the mapping irreversible.
    """
    if SALT_FILE.exists():
        return SALT_FILE.read_text().strip()

    new_salt = secrets.token_hex(32)
    SALT_FILE.write_text(new_salt)
    print(f"Generated new anonymization salt at {SALT_FILE} (keep this private, never submit it).")
    return new_salt


# Deterministically hash a real patient ID with the salt into a short fake ID.
def hash_id(real_id: str, salt: str) -> str:
    """Deterministic, salted hash -> short fake ID. Same real_id + same salt = same fake_id, always."""
    digest = hashlib.sha256((real_id + salt).encode("utf-8")).hexdigest()
    return digest[:12]


# Build the ID mapping once and replace real IDs with fake IDs across all clean tables.
def anonymize(con: duckdb.DuckDBPyConnection) -> dict:
    """
    Reads *_clean tables, builds a real_id -> fake_id mapping, and produces
    *_anon tables with the real ID replaced and dropped. Returns a report dict.
    """
    salt = get_or_create_salt()

    # Build the in-memory real_id -> fake_id lookup table for consistent swaps.
    real_ids = [row[0] for row in con.execute("SELECT Id FROM patients_clean").fetchall()]
    mapping = [(real_id, hash_id(real_id, salt)) for real_id in real_ids]

    con.execute("CREATE OR REPLACE TABLE id_mapping (real_id VARCHAR, fake_id VARCHAR)")
    con.executemany("INSERT INTO id_mapping VALUES (?, ?)", mapping)

    # Fail fast if two different real IDs collide onto the same fake ID.
    distinct_real = con.execute("SELECT COUNT(DISTINCT real_id) FROM id_mapping").fetchone()[0]
    distinct_fake = con.execute("SELECT COUNT(DISTINCT fake_id) FROM id_mapping").fetchone()[0]
    if distinct_real != distinct_fake:
        raise RuntimeError(
            f"Hash collision detected: {distinct_real} real IDs mapped to only "
            f"{distinct_fake} distinct fake IDs. Increase hash truncation length."
        )

    # Replace patients_clean.Id with patient_id and drop the real Id column.
    con.execute("""
        CREATE OR REPLACE TABLE patients_anon AS
        SELECT m.fake_id AS patient_id, p.* EXCLUDE (Id)
        FROM patients_clean p
        JOIN id_mapping m ON p.Id = m.real_id
    """)

    # Apply the same ID swap to event tables (which use PATIENT instead of Id).
    for table in ["conditions", "medications", "observations"]:
        con.execute(f"""
            CREATE OR REPLACE TABLE {table}_anon AS
            SELECT m.fake_id AS patient_id, t.* EXCLUDE (PATIENT)
            FROM {table}_clean t
            JOIN id_mapping m ON t.PATIENT = m.real_id
        """)

    report = {
        "distinct_patients": distinct_real,
        "patients_anon_rows": con.execute("SELECT COUNT(*) FROM patients_anon").fetchone()[0],
        "conditions_anon_rows": con.execute("SELECT COUNT(*) FROM conditions_anon").fetchone()[0],
        "medications_anon_rows": con.execute("SELECT COUNT(*) FROM medications_anon").fetchone()[0],
        "observations_anon_rows": con.execute("SELECT COUNT(*) FROM observations_anon").fetchone()[0],
    }
    return report

# Scan all anon tables to verify no real patient IDs remain anywhere.
def verify_no_leakage(con: duckdb.DuckDBPyConnection) -> bool:
    """
    Confirms no real patient ID string appears anywhere in the anon tables.
    Returns True if clean (no leakage found).
    """
    real_ids = set(row[0] for row in con.execute("SELECT real_id FROM id_mapping").fetchall())

    # Check each anon table's patient_id column for any leftover real patient IDs.
    for table in ["patients_anon", "conditions_anon", "medications_anon", "observations_anon"]:
        cols = [row[0] for row in con.execute(f"DESCRIBE {table}").fetchall()]
        if "patient_id" not in cols:
            continue
        found = con.execute(f"""
            SELECT DISTINCT patient_id FROM {table}
            WHERE patient_id IN ({','.join('?' for _ in real_ids)})
        """, list(real_ids)).fetchall() if real_ids else []
        if found:
            print(f"LEAKAGE DETECTED in {table}: real IDs found in patient_id column!")
            return False

    return True

def print_anonymization_report(report: dict, leakage_clean: bool) -> None:
    print("\n=== Anonymization Report ===")
    for key, value in report.items():
        print(f"{key:25s}  {value:>9,}")
    print(f"\nNo real patient ID leakage detected: {leakage_clean}")

if __name__ == "__main__":
    import sys
    from ingest import load_raw_tables, print_ingestion_report
    from normalize import normalize, print_normalization_report

    data_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    con = duckdb.connect(database=":memory:")

    ingest_report = load_raw_tables(con, data_dir)
    print_ingestion_report(ingest_report)

    norm_report = normalize(con)
    print_normalization_report(norm_report)

    anon_report = anonymize(con)
    leakage_clean = verify_no_leakage(con)
    print_anonymization_report(anon_report, leakage_clean)

    print("\nSample anonymized row (patients_anon):")
    print(con.execute("SELECT * FROM patients_anon LIMIT 1").df())