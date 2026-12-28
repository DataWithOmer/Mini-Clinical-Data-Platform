# AI Log

Format per entry:
- **Asked AI for:** one line
- **What it got wrong:** be specific
- **What I did:** fixed it / rejected it / kept it as-is because...

## Stage 1 — Ingestion

- **Asked AI for:** the `FILES` dict mapping table names to CSV filenames, used to build the file path for each load, and to load each csv as tables inside one duckdb database 

- **What it got wrong:** the filenames ended up with the data folder name baked in (e.g. `"coherent-clinical-data-csv/patients.csv"`), instead of just the bare filename (`"patients.csv"`). Since the folder path is already supplied separately as a CLI argument, this doubled the folder name and the file was never found.

- **What I did:** changed the dict to hold only bare filenames, so the folder path is supplied once, from one place.

- **Asked AI for:** a way to catch and log malformed CSV rows during load, instead of crashing or silently dropping them, using DuckDB's `store_rejects` feature.

- **What it got wrong:** three mistakes in a row while setting this up — (1) combined `store_rejects` with an unrelated `union_by_name` option that DuckDB doesn't allow together; (2) after fixing that, gave each file its own custom rejects table name, not realizing DuckDB keeps one shared, running log (`reject_scans` + `reject_errors`) across all files loaded in one session, so a second custom name collided with the first; (3) after switching to the shared tables, wrote a query assuming `file_path` lived directly in `reject_errors`, when it actually lives in the linked `reject_scans` table, requiring a join.

- **What I did:** removed `union_by_name`, switched to DuckDB's default shared reject tables instead of custom per-file ones, and added the join to `reject_scans` to filter rejects by file. Took three tries to get DuckDB's actual internal table design right — worth double-checking this kind of DuckDB-specific detail against the installed version rather than trusting it on the first answer.

## Stage 2 — Normalization

- **Asked AI for:** the columns to keep in the clean tables (`patients_clean`, `medications_clean`, etc.).

- **What it got wrong:** the first version only kept the columns needed for the given research question (age, diagnosis, drug, lab), dropping fields like `MARITAL`, `HEALTHCARE_EXPENSES`, `BASE_COST`, and PAYER-adjacent cost fields. These aren't identifying information, and the brief describes the output as "one clean, private dataset that researchers can query," not a single-question script. This would have been a real problem in the final round, where judges ask a new question live.

- **What I did:** widened the clean tables to keep every non-identifying column, dropping only direct/near-direct identifiers (name, SSN, driver's license, passport, address, lat/lon) at this stage, since those were always going to be stripped in the privacy stage anyway.

- **Asked AI for:** a way to count and report exact duplicate rows per table.

- **What it got wrong:** the duplicate count was computed correctly, but never actually logged into the shared `normalization_rejects` table. It only appeared as a number in the printed report, with no record of which rows were duplicates or why. This broke the brief's "record every row you reject, with the reason" rule for this category, even though the duplicates themselves were correctly dropped from the clean tables via `SELECT DISTINCT`.

- **What I did:** added explicit logging of every excess duplicate row into `normalization_rejects`, tagged with `rule = 'duplicate_row'`.

- **Asked AI for:** the SQL to find and log duplicate rows using a window function to number rows within each duplicate group.

- **What it got wrong:** the first attempt used `PARTITION BY {table}_raw.*`, assuming the `.*` "all columns" shortcut (valid in a `SELECT`) would also work inside `PARTITION BY`. It doesn't — `PARTITION BY` requires an explicit column list and would have failed with a syntax error.

- **What I did:** pulled the actual column names for each table via `DESCRIBE {table}_raw`, built an explicit comma-separated column list in Python, and used that in `PARTITION BY` instead. This also means the same code works across all four tables despite their different column sets, without hardcoding four separate versions.

- **Asked AI for:** confirmation on whether non-matching rows (not metformin/diabetes/HbA1c) get removed during normalization.

- **What it got wrong:** while answering, surfaced that `conditions_clean` was missing an `is_diabetes` flag column. `medications_clean` and `observations_clean` had their match flags (`is_metformin`, `is_hba1c`) added, but the equivalent for diabetes was never added to `conditions_clean`. This inconsistency had gone unnoticed across two prior versions of the file.

- **What I did:** added `(CODE = '44054006') AS is_diabetes` to `conditions_clean`, matching the pattern already used in the other two tables.

## Stage 3 — Privacy / Anonymization

- **Asked AI for:** the anonymization design, against the brief's instruction to "replace" names, addresses, and ID numbers with stable made-up values.

- **What it got wrong:** initially presented "names/addresses/SSN were already dropped" as a simple fact carried over from Stage 2, without flagging that *dropping* them diverges from the brief's literal wording of *replacing* them with fake values. This could have read as a silent shortcut if a judge noticed the gap on their own.

- **What I did:** didn't change the code — the removal approach is still the stronger privacy choice (a column that doesn't exist can't leak; a fake value sitting unused still can, in theory). Instead, added explicit reasoning to both `spec/03-privacy.md` and `WRITEUP.md`, stating and justifying the deviation so it reads as a deliberate design decision rather than an oversight.

- **Note:** the actual `anonymize.py` code (salt generation, hashing, collision check, leakage verification) worked correctly on the first version, with no bugs found during review. Unlike Stages 1 and 2, this stage had no code mistakes to log, only a documentation/justification gap.

## Stage 4 — Query API

- **Asked AI for:** the SQL answering the research question, including the HbA1c threshold check.

- **What it got wrong:** Stage 2 flags an HbA1c row with an unexpected unit (e.g. not `%`) but never actually removes it from `observations_clean`/`observations_anon` — it stays in the table, just logged. The first version of the research-question query only checked `is_hba1c` and the value threshold, without also requiring `UNITS = '%'`. This meant a wrong-unit row (if one existed) would have been silently compared against the 5.7 threshold as if it were a percentage, producing an incorrect count. This had no effect on the current run only because the real dataset happened to have zero unexpected-unit rows.

- **What I did:** added an explicit `o.UNITS = '%'` condition to the query, ensuring that a flagged-but-not-removed row can never silently count toward the answer, regardless of what a different data folder's dataset might contain.

## Stage 5 — Bad Input Tests

- **Asked AI for:** a test script to check the 3+ bad inputs are handled correctly.
- **What it got wrong:** the broken-date test failed — turned out `metformin_missing_start` was only ever counted into the report, never actually written into the `normalization_rejects` log. The date was being handled safely (no crash), just not logged, which the brief requires.
- **What I did:** added the missing `INSERT INTO normalization_rejects` for that rule. Re-ran — all 4 tests pass.

## Dashboard & Date Shifting

- **Asked AI for:** a cleaner, more insightful redesign of the self-contained HTML quality dashboard (`dashboard/quality_report.py`).
- **What it got wrong:** nothing structurally broken, though the initial report only showed total loaded/clean/flagged counts without checking if they actually reconciled—hiding a **40-row gap** in `observations` (`1,480,409 raw − 1,479,120 clean − 1,249 logged = 40`) caused by rows collapsing after timestamp truncation to `DATE`.
- **What I did:** kept the zero-dependency single-HTML approach, added a cohort attrition waterfall (`3,539 → 66`), HbA1c distribution histogram with `< 10` suppression hatching, an offline threshold explorer, per-table reconciliation (surfacing the 40-row delta), and the date-shift invariance check (`66 → 66`).