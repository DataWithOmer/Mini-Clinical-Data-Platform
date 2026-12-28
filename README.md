# Mini Clinical Data Platform

An in-memory, privacy-preserving clinical ETL and cohort-query pipeline built on DuckDB. It ingests Synthea-format clinical CSVs, normalizes and audits malformed records, de-identifies patient cohorts, enforces small-cell suppression, and outputs a self-contained HTML data-quality report.

---

## Problem Statement

Clinical datasets combine sensitive patient identifiers with messy real-world records (unparseable dates, missing foreign keys, mixed lab units, and duplicate rows). Researchers need reliable aggregate answers without ever accessing raw PII or being able to single out an individual patient.

**Target Research Question:**
> How many patients aged 18+ at their first metformin prescription date have a Type 2 Diabetes diagnosis and at least one HbA1c reading above 5.7% measured strictly after that first metformin date?

On the included dataset (`1,891,032` raw rows across `3,539` distinct patients), the pipeline returns **`66`**.

---

## Why DuckDB

- **Zero-setup embedded execution:** Runs in-process from a single CLI command with no external database server, Docker container, or credentials.
- **In-memory privacy:** The entire pipeline executes on `duckdb.connect(":memory:")`, so raw identifiers and intermediate tables never persist to disk.
- **Columnar speed & native reject logging:** Loads ~1.9M CSV rows in seconds while capturing malformed CSV rows via `store_rejects=true` into `reject_scans` / `reject_errors`.

---

## ETL Architecture

The pipeline is structured as a deterministic, single-pass four-stage flow with an optional date-shifting verification step and an offline HTML reporting layer.

```mermaid
flowchart TD
    CSV["Raw CSVs (patients, conditions, medications, observations)"] -->|"Stage 1: ingest.py (all_varchar=true, store_rejects=true)"| RAW["*_raw tables + reject_scans / reject_errors"]
    RAW -->|"Stage 2: normalize.py (type casting, deduplication, PII strip)"| CLEAN["*_clean tables + normalization_rejects"]
    CLEAN -->|"Stage 3: anonymize.py (salted SHA-256 IDs + collision/leakage checks)"| ANON["*_anon tables + id_mapping"]
    ANON -->|"Optional Bonus: date_shift.py (per-patient offset -1000..+1000d)"| ANON_SHIFT["Shifted *_anon tables + date_shift_offsets"]
    ANON -->|"Stage 4: query_api.py (cohort SQL + k >= 10 suppression)"| ANSWER["Aggregate Answer (66) / Suppressed Output"]
    ANON_SHIFT -->|"Invariance check"| ANSWER
    ANON -->|"dashboard/quality_report.py"| HTML["Self-contained quality_report.html"]
    CLEAN --> HTML
    RAW --> HTML
```

---

## Data Model

![Clinical Data Model](assets/data-model.jpg)

Every stage writes to isolated table prefixes in DuckDB:

| Layer | Tables | Purpose |
| :--- | :--- | :--- |
| **Raw** | `patients_raw`, `conditions_raw`, `medications_raw`, `observations_raw` | Exact text-only mirror (`all_varchar = true`) of source CSVs. |
| **Audit** | `reject_scans`, `reject_errors`, `normalization_rejects` | Structural CSV parse errors and row-level normalization rejections (`source_table`, `row_key`, `rule`, `reason`). |
| **Clean** | `patients_clean`, `conditions_clean`, `medications_clean`, `observations_clean` | Typed `DATE` / `DOUBLE` / `INTEGER` columns, deduplicated via `SELECT DISTINCT`, boolean flags (`is_diabetes`, `is_metformin`, `is_hba1c`), direct PII stripped. |
| **Anonymized** | `patients_anon`, `conditions_anon`, `medications_anon`, `observations_anon`, `id_mapping` | Real `Id` / `PATIENT` columns replaced by 12-char salted SHA-256 `patient_id` (`EXCLUDE (Id)` / `EXCLUDE (PATIENT)`). |
| **Bonus** | `date_shift_offsets` | Stores each patient's random day offset (`-1000` to `+1000`) applied uniformly across all date columns. |

### Normalization & Matching Rules

- **Type 2 Diabetes:** Exact SNOMED code match (`CODE = '44054006'`).
- **HbA1c:** Exact LOINC code match (`CODE = '4548-4'`); rows with units other than `%` are logged as `unexpected_unit` and excluded at query time rather than guessed/converted.
- **Metformin:** Case-insensitive description match (`DESCRIPTION ILIKE '%metformin%'`) to remain resilient across formulations/RxNorm codes; rows with unparseable `START` dates are logged as `metformin_missing_start`.
- **Integrity checks:** Orphan `PATIENT` keys (`orphan_patient`), blank `CODE`/`PATIENT` (`missing_required_field`), and exact full-row duplicates (`duplicate_row`) are logged into `normalization_rejects`.

---

## Privacy & Security Guarantees

1. **Direct PII Removal:** 15 direct/near-direct identifier columns (`SSN`, `DRIVERS`, `PASSPORT`, `PREFIX`, `FIRST`, `LAST`, `SUFFIX`, `MAIDEN`, `BIRTHPLACE`, `ADDRESS`, `CITY`, `STATE`, `COUNTY`, `LAT`, `LON`) are dropped in Stage 2 rather than fake-replaced, eliminating unused column leakage surface.
2. **Irreversible Joinable IDs:** `patient_id` is derived via `SHA256(real_id + secret_salt)[:12]` using a local `.anon_salt` file (gitignored). Stage 3 asserts zero hash collisions and scans every `*_anon` table to confirm zero real IDs remain.
3. **Small-Cell Suppression (`k >= 10`):** All public aggregate counts pass through `suppressed_count()`. Any count below `10` returns `[suppressed: count below 10]`.
4. **Date-Shifting Invariance (`--shift-dates`):** Shifts every patient's dates by a fixed per-patient random offset, preserving relative intervals so the clinical answer (`66`) remains invariant.

---

## Quickstart

### Prerequisites
- Python 3.10+
- `duckdb >= 1.0.0`, `pandas >= 2.0.0`

```bash
pip install -r requirements.txt
```

### Run the Full Pipeline

```bash
# Standard run
python main.py --data-dir coherent-clinical-data-csv

# Include the date-shifting invariance check
python main.py --data-dir coherent-clinical-data-csv --shift-dates
```

Running `main.py` executes all four stages, prints per-stage diagnostics, and writes the standalone HTML report to `dashboard/quality_report.html`.

### Run Standalone Modules & Tests

```bash
# Verify bad-input handling (orphan patient, invalid date, wrong unit, k < 10 suppression)
python pipeline/test_bad_inputs.py

# Regenerate only the dashboard with date-shift verification
python dashboard/quality_report.py coherent-clinical-data-csv
```

---

## Standout Feature: Data-Quality & Cohort Dashboard

`dashboard/quality_report.py` queries the live DuckDB tables and generates a zero-dependency, offline HTML report (`dashboard/quality_report.html`) featuring:

- **Cohort Attrition Waterfall:** Step-down counts from `3,539` patients down to the final `66` qualifying patients.
- **Peak Post-Metformin HbA1c Histogram:** Inline SVG distribution in `0.5%` bins with a `5.7%` cutoff rule and hatched masking for bins with `< 10` patients.
- **Offline Threshold Explorer:** Precomputed matrix allowing interactive toggling across HbA1c thresholds (`5.7%`–`8.0%`) and age floors (`18+`, `40+`, `65+`), demonstrating live `< 10` suppression.
- **Per-Table Row Reconciliation:** Compares `Raw`, `Clean`, `Logged Rejects`, and `Unaccounted` deltas (surfacing the 40-row `observations` collapse from timestamp-to-`DATE` truncation).
- **Privacy & Date-Shift Verification:** Displays `Before` vs. `After` invariance (`66 -> 66`), offset spread, and stripped PII fields.

---

## Repository Structure

```text
.
├── .git/                           # Local Git metadata (ignored)
├── .gitignore                      # Excludes .anon_salt, *.csv, .venv/, __pycache__/, and CSV data dir
├── .venv/                          # Local Python virtual environment (gitignored)
├── AI_LOG.md                       # Engineering log of AI-assisted iterations & fixes
├── LICENSE                         # MIT License
├── README.md                       # Project documentation
├── WRITEUP.md                      # Architecture rationale, tradeoffs, and limitations
├── main.py                         # Single CLI entrypoint (--data-dir, --shift-dates)
├── requirements.txt                # Python dependencies (duckdb, pandas)
├── assets/
│   └── data-model.jpg              # Entity-relationship diagram for clinical tables
├── coherent-clinical-data-csv/     # Synthea-format input CSVs (gitignored)
│   ├── conditions.csv              # Patient diagnoses (SNOMED codes)
│   ├── explore_data.py             # Exploratory dataset inspection script
│   ├── medications.csv             # Medication orders & costs (RxNorm codes)
│   ├── observations.csv            # Clinical observations & lab results (LOINC codes)
│   └── patients.csv                # Patient demographics & identifiers
├── dashboard/
│   ├── quality_report.html         # Generated self-contained quality & cohort report
│   └── quality_report.py           # Offline HTML dashboard generator
├── pipeline/
│   ├── .anon_salt                  # Local secret salt for SHA-256 patient IDs (gitignored)
│   ├── __pycache__/                # Python bytecode cache (gitignored)
│   ├── anonymize.py                # Stage 3: Salted SHA-256 IDs + collision/leakage checks
│   ├── date_shift.py               # Bonus: Per-patient random date shifting
│   ├── ingest.py                   # Stage 1: Raw CSV loading + DuckDB store_rejects
│   ├── normalization_rejects.csv   # Exported reject log when running normalize.py directly (gitignored)
│   ├── normalize.py                # Stage 2: Typing, deduplication, PII strip, reject logging
│   ├── query_api.py                # Stage 4: Cohort SQL + small-cell suppression (k >= 10)
│   └── test_bad_inputs.py          # Self-contained verification of 4 bad-input edge cases
└── spec/
    ├── 00-overview.md              # System overview & end-to-end goals
    ├── 01-ingestion.md             # Stage 1 specification
    ├── 02-normalization.md         # Stage 2 specification
    ├── 03-privacy.md               # Stage 3 privacy & de-identification specification
    ├── 04-query-api.md             # Stage 4 query & suppression specification
    ├── 05-bad-inputs.md            # Bad-input edge-case specification
    └── 06-Bonus-date-shiting.md    # Bonus date-shifting invariance specification
```

---

## License

This project is licensed under the [MIT License](LICENSE).
