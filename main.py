"""
Mini Clinical Data Platform — single entrypoint.

Usage:
    python main.py --data-dir /path/to/coherent-clinical-data-csv
    python main.py --data-dir /path/to/data --shift-dates   (also runs the date-shifting bonus check)

Runs ingestion -> normalization -> anonymization -> the research question
-> the data-quality dashboard, in one command, on any folder with the same
4-file layout. No patient IDs, paths, or answers are hardcoded anywhere.
"""

import argparse

import duckdb

from pipeline.ingest import load_raw_tables, print_ingestion_report
from pipeline.normalize import normalize, print_normalization_report
from pipeline.anonymize import anonymize, verify_no_leakage, print_anonymization_report
from pipeline.query_api import answer_research_question, suppressed_count
from dashboard.quality_report import generate_dashboard


def main() -> None:
    parser = argparse.ArgumentParser(description="Mini Clinical Data Platform pipeline.")
    parser.add_argument("--data-dir", required=True, help="Folder containing the 4 CSV files.")
    parser.add_argument("--shift-dates", action="store_true", help="Also run the date-shifting bonus check.")
    args = parser.parse_args()

    con = duckdb.connect(database=":memory:")

    print("--- Stage 1: Ingestion ---")
    print_ingestion_report(load_raw_tables(con, args.data_dir))

    print("\n--- Stage 2: Normalization ---")
    print_normalization_report(normalize(con))

    print("\n--- Stage 3: Anonymization ---")
    anon_report = anonymize(con)
    leakage_clean = verify_no_leakage(con)
    print_anonymization_report(anon_report, leakage_clean)

    print("\n--- Stage 4: Research Question ---")
    answer = answer_research_question(con)
    print(f"Answer: {answer} (suppression check: {suppressed_count(answer)})")

    answer_after = None
    if args.shift_dates:
        from pipeline.date_shift import shift_patient_dates
        print("\n--- Bonus: Date Shifting ---")
        shift_patient_dates(con)
        answer_after = answer_research_question(con)
        print(f"Answer after shifting: {answer_after} "
              f"({'MATCH' if answer_after == answer else 'MISMATCH'})")

    print("\n--- Dashboard ---")
    output_path = generate_dashboard(con, answer, date_shift_after=answer_after)
    print(f"Written to {output_path}")

if __name__ == "__main__":
    main()