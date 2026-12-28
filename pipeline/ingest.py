""" Stage 1: Ingestion.

Loads the four Synthea-style CSVs into DuckDB tables, using DuckDB's native
store_rejects feature so malformed rows are captured with their exact parse
error instead of being silently dropped or crashing the load. """

import duckdb
from pathlib import Path

FILES = {
    "patients": "patients.csv",
    "conditions": "conditions.csv",
    "medications": "medications.csv",
    "observations": "observations.csv",
}


def load_raw_tables(con: duckdb.DuckDBPyConnection, data_dir: str) -> dict:
    """
    Loads each CSV into a `<name>_raw` table in the given DuckDB connection.
    Returns a report dict: {table_name: {"loaded_rows": int, "rejected_rows": int}}.
    """
    data_path = Path(data_dir)
    report = {}

    for table_name, filename in FILES.items():
        file_path = data_path / filename
        if not file_path.exists():
            raise FileNotFoundError(
                f"Expected '{filename}' in data directory '{data_dir}', but it was not found."
            )

       # store_rejects=true logs bad CSV rows into shared DuckDB tables (reject_scans, reject_errors), filtered per file by file_path afterward.
        con.execute(f"""
            CREATE OR REPLACE TABLE {table_name}_raw AS
            SELECT * FROM read_csv(
                '{file_path.as_posix()}',
                store_rejects = true,
                all_varchar = true
            )
        """)

        loaded_rows = con.execute(f"SELECT COUNT(*) FROM {table_name}_raw").fetchone()[0]

        # reject_errors is created only after a bad row occurs; join reject_scans on file_id to get file_path..
        try:
            rejected_rows = con.execute(f"""
                SELECT COUNT(*)
                FROM reject_errors re
                JOIN reject_scans rs ON re.file_id = rs.file_id
                WHERE rs.file_path = '{file_path.as_posix()}'
            """).fetchone()[0]
        except duckdb.CatalogException:
            rejected_rows = 0

        report[table_name] = {
            "loaded_rows": loaded_rows,
            "rejected_rows": rejected_rows,
            "rejects_table": "reject_errors" if rejected_rows else None,
        }

    return report

def print_ingestion_report(report: dict) -> None:
    print("\n=== Ingestion Report ===")
    for table_name, stats in report.items():
        print(f"{table_name:15s}  loaded={stats['loaded_rows']:>9,}  "
              f"rejected={stats['rejected_rows']:>5,}")
        if stats["rejected_rows"]:
            print(f"  -> see table '{stats['rejects_table']}' for reasons")

if __name__ == "__main__":
    import sys
    data_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    con = duckdb.connect(database=":memory:")
    report = load_raw_tables(con, data_dir)
    print_ingestion_report(report)

    # Peek at a reject reason if any exist, so you can see what DuckDB caught.
    for table_name, stats in report.items():
        if stats["rejected_rows"]:
            file_path = Path(data_dir) / FILES[table_name]
            print(f"\nSample rejects for {table_name} (from reject_errors):")
            print(con.execute(f"""
                SELECT re.*
                FROM reject_errors re
                JOIN reject_scans rs ON re.file_id = rs.file_id
                WHERE rs.file_path = '{file_path.as_posix()}'
                LIMIT 5
            """).df())