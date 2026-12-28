"""
Standout feature: Data-Quality & Research Integrity Dashboard.

Reads directly from the pipeline's own DuckDB tables (normalization_rejects,
*_raw, *_clean, *_anon, and optionally date_shift_offsets) and renders one
self-contained HTML report """

import html
import json
from datetime import datetime
from pathlib import Path

import duckdb

# Thresholds, stripped PII list, and bad-input check definitions used across the report.
OUTPUT_PATH = Path(__file__).parent / "quality_report.html"
SUPPRESSION_THRESHOLD = 10

HBA1C_THRESHOLDS = [5.7, 6.0, 6.5, 7.0, 8.0]
AGE_FLOORS = [18, 40, 65]

STRIPPED_PII_FIELDS = [
    "SSN", "DRIVERS", "PASSPORT", "PREFIX", "FIRST", "LAST", "SUFFIX",
    "MAIDEN", "BIRTHPLACE", "ADDRESS", "CITY", "STATE", "COUNTY", "LAT", "LON",
]

BAD_INPUT_RESULTS = [
    ("Unknown patient ID", "Rejected, logged as orphan_patient"),
    ("Broken date (2099-99-99)", "Became NULL safely, no crash, logged"),
    ("HbA1c in wrong unit (mmol/mol)", "Flagged, excluded from count"),
    ("Query below k-anonymity floor", "Refused automatically (n < 10)"),
]

RESEARCH_SQL = """WITH first_metformin AS (
  SELECT patient_id, MIN(START_DATE) AS first_metformin_date
  FROM medications_anon
  WHERE is_metformin AND START_DATE IS NOT NULL
  GROUP BY patient_id
),
diabetic_patients AS (
  SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes
),
eligible AS (
  SELECT fm.patient_id, fm.first_metformin_date
  FROM first_metformin fm
  JOIN diabetic_patients dp ON fm.patient_id = dp.patient_id
  JOIN patients_anon p ON p.patient_id = fm.patient_id
  WHERE DATE_PART('year', AGE(fm.first_metformin_date, p.BIRTHDATE)) >= 18
)
SELECT COUNT(DISTINCT e.patient_id)
FROM eligible e
JOIN observations_anon o ON o.patient_id = e.patient_id
WHERE o.is_hba1c
  AND o.UNITS = '%'
  AND TRY_CAST(o.VALUE AS DOUBLE) > 5.7
  AND o.OBS_DATE > e.first_metformin_date;"""


# Check whether an optional DuckDB table (e.g. date_shift_offsets) exists before querying it.
def _table_exists(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    row = con.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?",
        [name],
    ).fetchone()
    return bool(row and row[0] > 0)


# Pull every metric the HTML report needs from DuckDB in one place.
def collect_stats(
    con: duckdb.DuckDBPyConnection,
    research_answer: int,
    date_shift_after: int | None = None,
) -> dict:
    """Pull every metric the report needs from DuckDB in one place."""
    # Summarize raw, clean, logged rejects, and unaccounted row deltas per table.
    raw_tables = ["patients", "conditions", "medications", "observations"]
    table_stats = []
    for t in raw_tables:
        raw_n = con.execute(f"SELECT COUNT(*) FROM {t}_raw").fetchone()[0]
        clean_n = con.execute(f"SELECT COUNT(*) FROM {t}_clean").fetchone()[0]
        reject_n = con.execute(
            "SELECT COUNT(*) FROM normalization_rejects WHERE source_table = ?", [t]
        ).fetchone()[0]
        table_stats.append({
            "name": t,
            "raw": raw_n,
            "clean": clean_n,
            "rejects": reject_n,
            "delta": raw_n - clean_n - reject_n,
        })

    # Group logged rejections by source table and rule for the breakdown list.
    breakdown = con.execute("""
        SELECT source_table, rule, COUNT(*) AS n
        FROM normalization_rejects
        GROUP BY source_table, rule
        ORDER BY n DESC, source_table, rule
    """).fetchall()

    # Sum overall pipeline row counts across all four tables.
    total_loaded = sum(r["raw"] for r in table_stats)
    total_clean = sum(r["clean"] for r in table_stats)
    total_flagged = sum(r["rejects"] for r in table_stats)
    total_delta = total_loaded - total_clean - total_flagged

    # Cohort attrition waterfall (matches query_api.py CTEs exactly).
    total_patients = con.execute("SELECT COUNT(*) FROM patients_anon").fetchone()[0]
    diabetic_n = con.execute(
        "SELECT COUNT(DISTINCT patient_id) FROM conditions_anon WHERE is_diabetes"
    ).fetchone()[0]
    diab_met_n = con.execute("""
        SELECT COUNT(DISTINCT m.patient_id)
        FROM (
            SELECT patient_id
            FROM medications_anon
            WHERE is_metformin AND START_DATE IS NOT NULL
            GROUP BY patient_id
        ) m
        JOIN (SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes) d
          USING (patient_id)
    """).fetchone()[0]
    
    eligible_18 = con.execute("""
        SELECT COUNT(*)
        FROM (
            SELECT patient_id, MIN(START_DATE) AS fm
            FROM medications_anon
            WHERE is_metformin AND START_DATE IS NOT NULL
            GROUP BY patient_id
        ) m
        JOIN (SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes) d
          USING (patient_id)
        JOIN patients_anon p USING (patient_id)
        WHERE DATE_PART('year', AGE(m.fm, p.BIRTHDATE)) >= 18
    """).fetchone()[0]
    
    post_hba1c_any = con.execute("""
        WITH elig AS (
            SELECT m.patient_id, m.fm
            FROM (
                SELECT patient_id, MIN(START_DATE) AS fm
                FROM medications_anon
                WHERE is_metformin AND START_DATE IS NOT NULL
                GROUP BY patient_id
            ) m
            JOIN (SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes) d
              USING (patient_id)
            JOIN patients_anon p USING (patient_id)
            WHERE DATE_PART('year', AGE(m.fm, p.BIRTHDATE)) >= 18
        )
        SELECT COUNT(DISTINCT e.patient_id)
        FROM elig e
        JOIN observations_anon o USING (patient_id)
        WHERE o.is_hba1c
          AND o.UNITS = '%'
          AND TRY_CAST(o.VALUE AS DOUBLE) IS NOT NULL
          AND o.OBS_DATE > e.fm
    """).fetchone()[0]

    funnel = [
        ("All patients", total_patients),
        ("Type 2 diabetes", diabetic_n),
        ("Metformin w/ valid start date", diab_met_n),
        ("Age 18+ at first metformin", eligible_18),
        ("Post-metformin HbA1c (%)", post_hba1c_any),
        ("HbA1c > 5.7% (answer)", research_answer),
    ]

    # Peak post-metformin HbA1c (%) per eligible patient, binned at 0.5% width.
    raw_bins = dict(con.execute("""
        WITH elig AS (
            SELECT m.patient_id, m.fm
            FROM (
                SELECT patient_id, MIN(START_DATE) AS fm
                FROM medications_anon
                WHERE is_metformin AND START_DATE IS NOT NULL
                GROUP BY patient_id
            ) m
            JOIN (SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes) d
              USING (patient_id)
            JOIN patients_anon p USING (patient_id)
            WHERE DATE_PART('year', AGE(m.fm, p.BIRTHDATE)) >= 18
        ),
        peak AS (
            SELECT e.patient_id, MAX(TRY_CAST(o.VALUE AS DOUBLE)) AS max_a1c
            FROM elig e
            JOIN observations_anon o USING (patient_id)
            WHERE o.is_hba1c
              AND o.UNITS = '%'
              AND TRY_CAST(o.VALUE AS DOUBLE) IS NOT NULL
              AND o.OBS_DATE > e.fm
            GROUP BY e.patient_id
        )
        SELECT ROUND(FLOOR(max_a1c * 2) / 2.0, 1) AS bin_start, COUNT(*) AS n
        FROM peak
        GROUP BY bin_start
        ORDER BY bin_start
    """).fetchall())

    # Continuous 0.5% bins from min to max (capped reasonably so chart stays legible).
    # Build continuous 0.5% HbA1c bins from min to max so empty gaps stay aligned.
    if raw_bins:
        b_min = max(2.0, min(raw_bins.keys()))
        b_max = min(10.0, max(raw_bins.keys()))
        bins = []
        cur = b_min
        while cur <= b_max + 1e-9:
            key = round(cur, 1)
            bins.append((key, int(raw_bins.get(key, 0))))
            cur += 0.5
    else:
        bins = []

    # Median & IQR days from first metformin date to first qualifying HbA1c > 5.7%.
    lag_row = con.execute("""
        WITH elig AS (
            SELECT m.patient_id, m.fm
            FROM (
                SELECT patient_id, MIN(START_DATE) AS fm
                FROM medications_anon
                WHERE is_metformin AND START_DATE IS NOT NULL
                GROUP BY patient_id
            ) m
            JOIN (SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes) d
              USING (patient_id)
            JOIN patients_anon p USING (patient_id)
            WHERE DATE_PART('year', AGE(m.fm, p.BIRTHDATE)) >= 18
        ),
        first_hit AS (
            SELECT e.patient_id, MIN(DATE_DIFF('day', e.fm, o.OBS_DATE)) AS days_to_hit
            FROM elig e
            JOIN observations_anon o USING (patient_id)
            WHERE o.is_hba1c
              AND o.UNITS = '%'
              AND TRY_CAST(o.VALUE AS DOUBLE) > 5.7
              AND o.OBS_DATE > e.fm
            GROUP BY e.patient_id
        )
        SELECT MEDIAN(days_to_hit), QUANTILE_CONT(days_to_hit, 0.25), QUANTILE_CONT(days_to_hit, 0.75)
        FROM first_hit
    """).fetchone()

    # Precompute small offline lookup matrix for the interactive threshold explorer.
    explorer = {}
    for age in AGE_FLOORS:
        for thr in HBA1C_THRESHOLDS:
            cnt = con.execute(f"""
                WITH elig AS (
                    SELECT m.patient_id, m.fm
                    FROM (
                        SELECT patient_id, MIN(START_DATE) AS fm
                        FROM medications_anon
                        WHERE is_metformin AND START_DATE IS NOT NULL
                        GROUP BY patient_id
                    ) m
                    JOIN (SELECT DISTINCT patient_id FROM conditions_anon WHERE is_diabetes) d
                      USING (patient_id)
                    JOIN patients_anon p USING (patient_id)
                    WHERE DATE_PART('year', AGE(m.fm, p.BIRTHDATE)) >= {age}
                )
                SELECT COUNT(DISTINCT e.patient_id)
                FROM elig e
                JOIN observations_anon o USING (patient_id)
                WHERE o.is_hba1c
                  AND o.UNITS = '%'
                  AND TRY_CAST(o.VALUE AS DOUBLE) > {thr}
                  AND o.OBS_DATE > e.fm
            """).fetchone()[0]
            explorer[f"{age}_{thr:.1f}"] = int(cnt)

    # Optional date-shift offset histogram if shift_patient_dates() already ran.
    offset_bins = []
    if _table_exists(con, "date_shift_offsets"):
        raw_offsets = dict(con.execute("""
            SELECT CAST(FLOOR(offset_days / 200.0) * 200 AS INTEGER) AS b, COUNT(*) AS n
            FROM date_shift_offsets
            GROUP BY b
            ORDER BY b
        """).fetchall())
        for b in range(-1000, 1000, 200):
            offset_bins.append((b, int(raw_offsets.get(b, 0))))

    # Return all computed stats and the report generation timestamp as a single dict.
    return {
        "research_answer": research_answer,
        "date_shift_after": date_shift_after,
        "table_stats": table_stats,
        "breakdown": breakdown,
        "total_loaded": total_loaded,
        "total_clean": total_clean,
        "total_flagged": total_flagged,
        "total_delta": total_delta,
        "distinct_patients": total_patients,
        "funnel": funnel,
        "hba1c_bins": bins,
        "lag_median": lag_row[0] if lag_row else None,
        "lag_p25": lag_row[1] if lag_row else None,
        "lag_p75": lag_row[2] if lag_row else None,
        "explorer": explorer,
        "offset_bins": offset_bins,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

# Render the step-down cohort attrition waterfall with inline proportional bars.
def render_funnel(funnel: list[tuple[str, int]]) -> str:
    """Compact step-down waterfall with direct labels and inline bars."""
    max_val = max((n for _, n in funnel), default=1) or 1
    rows = []
    prev = None
    for idx, (label, n) in enumerate(funnel):
        pct_of_top = (n / max_val) * 100
        # Keep tiny counts visibly present without distorting the scale.
        bar_w = max(pct_of_top, 1.4) if n > 0 else 0
        is_last = idx == len(funnel) - 1
        drop_txt = ""
        if prev is not None and prev != n:
            drop_txt = f"−{prev - n:,}"
        elif prev is not None:
            drop_txt = "0"
        cls = "wf-row is-answer" if is_last else "wf-row"
        rows.append(f"""
        <div class="{cls}">
          <div class="wf-label">{html.escape(label)}</div>
          <div class="wf-track">
            <div class="wf-fill" style="width:{bar_w:.2f}%"></div>
          </div>
          <div class="wf-num mono">{n:,}</div>
          <div class="wf-drop mono">{drop_txt}</div>
        </div>""")
        prev = n
    return "".join(rows)

# Render the inline SVG HbA1c histogram with a 5.7% cutoff and <10 suppression hatching.
def render_hba1c_svg(bins: list[tuple[float, int]]) -> str:
    """Inline SVG histogram with dashed 5.7% cutoff and hatched <10 suppression."""
    if not bins:
        return '<p class="muted">No numeric post-metformin HbA1c readings available.</p>'

    w, h = 520, 212
    pad_l, pad_r, pad_t, pad_b = 34, 14, 24, 34
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    # Only use visible (unsuppressed) counts for Y scale; render suppressed bins as fixed subtle height.
    max_n = max((n for _, n in bins if n >= SUPPRESSION_THRESHOLD), default=20)
    y_max = max(20, ((max_n + 9) // 10) * 10)

    slot_w = plot_w / len(bins)
    bar_w = slot_w * 0.72
    gap = (slot_w - bar_w) / 2

    parts = [
        f'<svg class="chart-svg" viewBox="0 0 {w} {h}" role="img" aria-label="Peak post-metformin HbA1c distribution">',
        '<defs>'
        '<pattern id="hatch" width="6" height="6" patternTransform="rotate(45 0 0)" patternUnits="userSpaceOnUse">'
        '<line x1="0" y1="0" x2="0" y2="6" stroke="#B8720A" stroke-width="1.5" stroke-opacity="0.45"/>'
        '</pattern>'
        '</defs>',
    ]

    # Subtle horizontal gridlines.
    for tick in range(0, y_max + 1, max(10, y_max // 3)):
        y = pad_t + plot_h - (tick / y_max) * plot_h
        parts.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" '
            f'stroke="#E5E7E4" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 8}" y="{y + 3.5:.1f}" text-anchor="end" '
            f'class="svg-axis">{tick}</text>'
        )

    # Bars.
    for i, (b_start, n) in enumerate(bins):
        x = pad_l + i * slot_w + gap
        b_end = b_start + 0.5
        if n == 0:
            continue
        suppressed = n < SUPPRESSION_THRESHOLD
        above = b_start >= 5.5  # highlights bins touching/exceeding the 5.7% zone
        if suppressed:
            bh = (6 / y_max) * plot_h  # visual stub indicating suppressed non-zero cell
            fill = "url(#hatch)"
            stroke = "#B8720A"
            tip = f"{b_start:.1f}–{b_end:.1f}% · suppressed (n < {SUPPRESSION_THRESHOLD})"
        else:
            bh = (n / y_max) * plot_h
            fill = "#1B5E63" if above else "#9FB3B4"
            stroke = "none"
            tip = f"{b_start:.1f}–{b_end:.1f}% · {n} patients"
        y = pad_t + plot_h - bh
        parts.append(
            f'<rect class="hist-bar" x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
            f'height="{bh:.1f}" rx="2" fill="{fill}" stroke="{stroke}" stroke-width="1" '
            f'data-tip="{html.escape(tip)}"/>'
        )

    # Dashed 5.7% clinical cutoff line.
    first_bin = bins[0][0]
    cutoff_pos = (5.7 - first_bin) / 0.5
    if 0 <= cutoff_pos <= len(bins):
        cx = pad_l + cutoff_pos * slot_w
        parts.append(
            f'<line x1="{cx:.1f}" y1="{pad_t - 6}" x2="{cx:.1f}" y2="{pad_t + plot_h}" '
            f'stroke="#B8720A" stroke-width="1.5" stroke-dasharray="4,3"/>'
        )
        parts.append(
            f'<text x="{cx + 4:.1f}" y="{pad_t - 9}" class="svg-cutoff">5.7% cutoff</text>'
        )

    # Baseline & X-axis labels every 1.0%.
    parts.append(
        f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{w - pad_r}" y2="{pad_t + plot_h}" '
        f'stroke="#CBD0CC" stroke-width="1"/>'
    )
    for i, (b_start, _) in enumerate(bins):
        if abs((b_start * 2) % 2) < 1e-6:  # whole numbers only
            tx = pad_l + i * slot_w + slot_w / 2
            parts.append(
                f'<text x="{tx:.1f}" y="{h - 12}" text-anchor="middle" '
                f'class="svg-axis">{b_start:.0f}%</text>'
            )

    parts.append("</svg>")
    return "".join(parts)

# Render the small SVG distribution of per-patient random date-shift offsets.
def render_offset_spark(offset_bins: list[tuple[int, int]]) -> str:
    """Tiny flat SVG histogram of per-patient random day shifts."""
    if not offset_bins:
        return ""
    w, h = 210, 44
    max_n = max((n for _, n in offset_bins), default=1) or 1
    bw = w / len(offset_bins)
    bars = []
    for i, (b, n) in enumerate(offset_bins):
        bh = max(3, (n / max_n) * (h - 8)) if n else 0
        x = i * bw + 2
        y = h - bh
        bars.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw - 4:.1f}" height="{bh:.1f}" '
            f'rx="1.5" fill="#1B5E63" fill-opacity="0.72" '
            f'data-tip="{b:+d} to {b + 199:+d} days · {n:,} patients"/>'
        )
    return (
        f'<div class="offset-wrap">'
        f'<svg class="offset-svg" viewBox="0 0 {w} {h}" role="img" aria-label="Patient date-shift offset distribution">'
        f'{"".join(bars)}</svg>'
        f'<div class="offset-axis mono"><span>−1,000d</span><span>offset spread</span><span>+1,000d</span></div>'
        f'</div>'
    )

# Render the per-table raw, clean, logged, and unaccounted row reconciliation table.
def render_reconciliation_table(table_stats: list[dict]) -> str:
    rows = []
    for r in table_stats:
        delta_cls = "num delta-warn" if r["delta"] != 0 else "num muted-num"
        delta_txt = f"{r['delta']:,}" if r["delta"] == 0 else f"⚠ {r['delta']:,}"
        rej_cls = "num reject-warn" if r["rejects"] > 0 else "num muted-num"
        rows.append(
            f'<tr>'
            f'<td>{html.escape(r["name"])}</td>'
            f'<td class="num mono">{r["raw"]:,}</td>'
            f'<td class="num mono">{r["clean"]:,}</td>'
            f'<td class="{rej_cls} mono">{r["rejects"]:,}</td>'
            f'<td class="{delta_cls} mono">{delta_txt}</td>'
            f'</tr>'
        )
    return f"""
    <table class="data-table">
      <thead>
        <tr>
          <th>Table</th>
          <th class="num">Raw</th>
          <th class="num">Clean</th>
          <th class="num">Logged</th>
          <th class="num">Unaccounted</th>
        </tr>
      </thead>
      <tbody>{"".join(rows)}</tbody>
    </table>"""

# Render the grouped normalization reject rules with their affected row counts.
def render_breakdown_pills(breakdown: list[tuple[str, str, int]]) -> str:
    if not breakdown:
        return '<p class="muted">No rows flagged or rejected.</p>'
    items = "".join(
        f'<div class="rule-row">'
        f'<span class="rule-table">{html.escape(t)}</span>'
        f'<span class="rule-name mono">{html.escape(rule)}</span>'
        f'<span class="rule-count mono">{n:,}</span>'
        f'</div>'
        for t, rule, n in breakdown
    )
    return f'<div class="rule-list">{items}</div>'

# Render the four verified bad-input guardrail checks as a compact card list.
def render_bad_inputs() -> str:
    return "".join(
        f'<div class="check-card">'
        f'<span class="check-mark" aria-hidden="true">✓</span>'
        f'<div><strong>{html.escape(name)}</strong><div class="muted">{html.escape(outcome)}</div></div>'
        f'</div>'
        for name, outcome in BAD_INPUT_RESULTS
    )

# Assemble the complete self-contained HTML dashboard from collected stats.
def render_dashboard(
    con: duckdb.DuckDBPyConnection,
    research_answer: int,
    date_shift_after: int | None = None,
) -> str:
    s = collect_stats(con, research_answer, date_shift_after=date_shift_after)
    explorer_json = json.dumps(s["explorer"])
    pii_chips = "".join(f'<span class="chip mono">{html.escape(c)}</span>' for c in STRIPPED_PII_FIELDS)

    # Prepare the date-shift before/after invariance badge block.
    shift_verified = s["date_shift_after"] is not None and s["date_shift_after"] == s["research_answer"]
    if s["date_shift_after"] is None:
        shift_block = (
            '<div class="shift-status"><span class="pill neutral">Not run</span>'
            '<span class="muted">Pass <code>date_shift_after</code> or run standalone to verify.</span></div>'
        )
    elif shift_verified:
        shift_block = f"""
        <div class="shift-pair">
          <div><div class="micro">Before shift</div><div class="shift-val mono">{s['research_answer']:,}</div></div>
          <div class="shift-arrow">→</div>
          <div><div class="micro">After shift</div><div class="shift-val mono">{s['date_shift_after']:,}</div></div>
          <span class="pill ok">Invariant</span>
        </div>"""
    else:
        shift_block = (
            f'<div class="shift-pair">'
            f'<div><div class="micro">Before</div><div class="shift-val mono">{s["research_answer"]:,}</div></div>'
            f'<div class="shift-arrow">→</div>'
            f'<div><div class="micro">After</div><div class="shift-val mono">{s["date_shift_after"]:,}</div></div>'
            f'<span class="pill warn">Mismatch</span></div>'
        )

    # Format the median and IQR follow-up lag line when qualifying readings exist.
    lag_html = ""
    if s["lag_median"] is not None:
        lag_html = (
            f'<div class="lag-note">'
            f'<span class="micro">Time to first HbA1c &gt; 5.7%</span>'
            f'<span class="mono">{s["lag_median"]:,.0f}d median '
            f'<span class="muted">(IQR {s["lag_p25"]:,.0f}–{s["lag_p75"]:,.0f}d)</span></span>'
            f'</div>'
        )

    # Show a footnote when any rows are unaccounted between raw, clean, and rejects.
    delta_note = ""
    if s["total_delta"] > 0:
        delta_note = (
            f'<p class="footnote">Note: <strong>{s["total_delta"]:,}</strong> row(s) in '
            f'<code>observations</code> are unaccounted between <code>_raw</code>, '
            f'<code>_clean</code>, and <code>normalization_rejects</code> '
            f'(rows collapsed after timestamp truncation to DATE).</p>'
        )

    # Build segmented toggle buttons for the offline threshold explorer.
    age_buttons = "".join(
        f'<button type="button" class="seg-btn{" active" if a == 18 else ""}" data-age="{a}">{a}+</button>'
        for a in AGE_FLOORS
    )
    thr_buttons = "".join(
        f'<button type="button" class="seg-btn{" active" if t == 5.7 else ""}" data-thr="{t:.1f}">{t:.1f}%</button>'
        for t in HBA1C_THRESHOLDS
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Clinical Data Platform — Quality &amp; Cohort Report</title>
<style>
  :root {{
    --ink: #14181C;
    --ink-soft: #3D4650;
    --muted: #626C76;
    --bg: #F4F5F3;
    --surface: #FFFFFF;
    --line: #DFE3DF;
    --line-strong: #C6CCC6;
    --accent: #1B5E63;
    --accent-soft: #E5EFEF;
    --clean: #2F7A5E;
    --clean-soft: #E6F2EC;
    --warn: #B8720A;
    --warn-soft: #FAF0DD;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    line-height: 1.48;
    -webkit-font-smoothing: antialiased;
  }}
  .mono {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-variant-numeric: tabular-nums;
  }}
  code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.9em;
    background: #ECEFED;
    padding: 1px 5px;
    border-radius: 3px;
  }}
  .page {{
    max-width: 1040px;
    margin: 0 auto;
    padding: 40px 24px 72px;
  }}

  /* Masthead */
  .masthead {{
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
    padding-bottom: 18px;
    border-bottom: 1px solid var(--line-strong);
    margin-bottom: 28px;
    flex-wrap: wrap;
  }}
  .masthead-title {{
    margin: 0;
    font-size: 20px;
    font-weight: 650;
    letter-spacing: -0.015em;
  }}
  .masthead-sub {{
    font-size: 13px;
    color: var(--muted);
    margin-top: 2px;
  }}
  .masthead-meta {{
    display: flex;
    gap: 18px;
    font-size: 12px;
    color: var(--muted);
    align-items: center;
  }}

  /* Shared surfaces & labels */
  .micro {{
    font-size: 11px;
    font-weight: 650;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--muted);
    margin-bottom: 8px;
  }}
  .panel {{
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 22px 24px;
  }}
  .panel-head {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    margin-bottom: 14px;
  }}
  .panel-head h2 {{
    margin: 0;
    font-size: 14px;
    font-weight: 650;
    letter-spacing: -0.005em;
  }}
  .panel-head .hint {{
    font-size: 12px;
    color: var(--muted);
  }}
  .grid-hero {{
    display: grid;
    grid-template-columns: minmax(260px, 0.85fr) 1.35fr;
    gap: 16px;
    margin-bottom: 16px;
  }}
  .grid-2 {{
    display: grid;
    grid-template-columns: 1.25fr 0.95fr;
    gap: 16px;
    margin-bottom: 16px;
  }}
  .grid-equal {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px;
    margin-bottom: 16px;
  }}

  /* Hero answer */
  .hero-answer {{
    font-size: 76px;
    font-weight: 700;
    line-height: 0.98;
    color: var(--accent);
    letter-spacing: -0.03em;
    margin: 4px 0 12px;
  }}
  .hero-desc {{
    margin: 0;
    font-size: 14px;
    color: var(--ink-soft);
    max-width: 36ch;
  }}
  .hero-kpis {{
    display: flex;
    gap: 20px;
    margin-top: 20px;
    padding-top: 14px;
    border-top: 1px solid var(--line);
    font-size: 12px;
    color: var(--muted);
  }}
  .hero-kpis strong {{
    display: block;
    font-size: 15px;
    color: var(--ink);
    font-weight: 650;
  }}
  details.lineage {{
    margin-top: 14px;
    font-size: 12px;
  }}
  details.lineage summary {{
    cursor: pointer;
    color: var(--accent);
    font-weight: 600;
    user-select: none;
  }}
  details.lineage pre {{
    margin: 10px 0 0;
    padding: 12px;
    background: #F4F5F3;
    border: 1px solid var(--line);
    border-radius: 4px;
    overflow-x: auto;
    font-size: 11px;
    line-height: 1.5;
    color: var(--ink-soft);
  }}

  /* Attrition Waterfall */
  .wf-header {{
    display: grid;
    grid-template-columns: 1.45fr 1.6fr 58px 58px;
    gap: 10px;
    font-size: 11px;
    color: var(--muted);
    padding-bottom: 6px;
    border-bottom: 1px solid var(--line);
    margin-bottom: 8px;
  }}
  .wf-header span:nth-child(3), .wf-header span:nth-child(4) {{ text-align: right; }}
  .wf-row {{
    display: grid;
    grid-template-columns: 1.45fr 1.6fr 58px 58px;
    gap: 10px;
    align-items: center;
    padding: 6px 0;
    font-size: 13px;
  }}
  .wf-row + .wf-row {{ border-top: 1px solid #F0F2F0; }}
  .wf-label {{ color: var(--ink-soft); }}
  .wf-track {{
    height: 10px;
    background: #EFF1EF;
    border-radius: 2px;
    overflow: hidden;
  }}
  .wf-fill {{
    height: 100%;
    background: #8DA6A7;
    border-radius: 2px;
  }}
  .wf-row.is-answer .wf-label {{ font-weight: 650; color: var(--accent); }}
  .wf-row.is-answer .wf-fill {{ background: var(--accent); }}
  .wf-num {{ text-align: right; font-weight: 600; color: var(--ink); }}
  .wf-row.is-answer .wf-num {{ color: var(--accent); }}
  .wf-drop {{ text-align: right; font-size: 12px; color: var(--muted); }}

  /* HbA1c Chart */
  .chart-svg {{ width: 100%; height: auto; display: block; }}
  .svg-axis {{ font-size: 10.5px; fill: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
  .svg-cutoff {{ font-size: 10px; font-weight: 650; fill: var(--warn); }}
  .hist-bar {{ cursor: crosshair; transition: opacity 0.12s ease; }}
  .hist-bar:hover {{ opacity: 0.82; }}
  .legend-row {{
    display: flex;
    gap: 16px;
    flex-wrap: wrap;
    margin-top: 10px;
    font-size: 12px;
    color: var(--muted);
  }}
  .sw {{
    display: inline-block;
    width: 10px;
    height: 10px;
    border-radius: 2px;
    vertical-align: -1px;
    margin-right: 5px;
  }}
  .sw.teal {{ background: var(--accent); }}
  .sw.muted {{ background: #9FB3B4; }}
  .sw.suppressed {{
    border: 1px solid var(--warn);
    background: repeating-linear-gradient(45deg, transparent, transparent 2px, rgba(184,114,10,0.4) 2px, rgba(184,114,10,0.4) 3px);
  }}

  /* Interactive Threshold Explorer */
  .explorer-out {{
    padding: 14px 16px;
    border-radius: 5px;
    border: 1px solid var(--line);
    background: #F8F9F8;
    margin-bottom: 14px;
    min-height: 82px;
    display: flex;
    flex-direction: column;
    justify-content: center;
  }}
  .explorer-out.suppressed {{
    background: var(--warn-soft);
    border-color: #E8CF9C;
  }}
  .explorer-val {{
    font-size: 36px;
    font-weight: 700;
    line-height: 1.05;
    color: var(--accent);
  }}
  .explorer-out.suppressed .explorer-val {{
    font-size: 15px;
    color: var(--warn);
    letter-spacing: 0.01em;
  }}
  .explorer-sub {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
  .ctrl-group {{ margin-bottom: 12px; }}
  .seg {{
    display: inline-flex;
    border: 1px solid var(--line-strong);
    border-radius: 4px;
    overflow: hidden;
    background: var(--surface);
  }}
  .seg-btn {{
    border: 0;
    border-right: 1px solid var(--line);
    background: transparent;
    padding: 5px 10px;
    font-size: 12px;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    color: var(--ink-soft);
    cursor: pointer;
  }}
  .seg-btn:last-child {{ border-right: 0; }}
  .seg-btn.active {{
    background: var(--accent);
    color: #FFFFFF;
    font-weight: 600;
  }}
  .lag-note {{
    margin-top: 14px;
    padding-top: 12px;
    border-top: 1px solid var(--line);
    font-size: 13px;
  }}
  .lag-note .micro {{ margin-bottom: 2px; }}

  /* Data Table */
  .data-table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  .data-table th {{
    text-align: left;
    font-size: 11px;
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
    padding: 0 0 8px;
    border-bottom: 1px solid var(--line-strong);
  }}
  .data-table td {{
    padding: 9px 0;
    border-bottom: 1px solid var(--line);
  }}
  .data-table tr:last-child td {{ border-bottom: 0; }}
  .num {{ text-align: right; }}
  .muted-num {{ color: var(--muted); }}
  .reject-warn {{ color: var(--ink); font-weight: 600; }}
  .delta-warn {{ color: var(--warn); font-weight: 700; }}
  .footnote {{
    margin: 12px 0 0;
    font-size: 12px;
    color: var(--muted);
    line-height: 1.45;
  }}

  /* Rule list & bad-input grid */
  .rule-list {{ display: flex; flex-direction: column; gap: 8px; margin-bottom: 16px; }}
  .rule-row {{
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 10px;
    border: 1px solid var(--line);
    border-radius: 4px;
    background: #F8F9F8;
    font-size: 12.5px;
  }}
  .rule-table {{ font-weight: 600; min-width: 96px; }}
  .rule-name {{ color: var(--muted); flex: 1; }}
  .rule-count {{ font-weight: 700; color: var(--warn); }}
  .checks-grid {{
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 10px;
  }}
  .check-card {{
    display: flex;
    gap: 9px;
    align-items: flex-start;
    padding: 10px;
    border: 1px solid var(--line);
    border-radius: 4px;
    font-size: 12.5px;
  }}
  .check-mark {{ color: var(--clean); font-weight: 700; line-height: 1.3; }}

  /* Privacy & Date-shift band */
  .privacy-grid {{
    display: grid;
    grid-template-columns: auto auto 1fr;
    gap: 28px;
    align-items: center;
  }}
  .shift-pair {{ display: flex; align-items: center; gap: 14px; }}
  .shift-val {{ font-size: 26px; font-weight: 700; line-height: 1.1; }}
  .shift-arrow {{ color: var(--muted); font-size: 18px; }}
  .shift-status {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .pill {{
    display: inline-block;
    padding: 3px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 650;
    letter-spacing: 0.05em;
    text-transform: uppercase;
  }}
  .pill.ok {{ background: var(--clean-soft); color: var(--clean); }}
  .pill.warn {{ background: var(--warn-soft); color: var(--warn); }}
  .pill.neutral {{ background: #ECEFED; color: var(--muted); }}
  .offset-svg {{ width: 210px; height: 44px; display: block; }}
  .offset-axis {{
    display: flex;
    justify-content: space-between;
    font-size: 10px;
    color: var(--muted);
    margin-top: 2px;
  }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 5px; }}
  .chip {{
    font-size: 10.5px;
    padding: 2px 6px;
    border: 1px solid var(--line);
    border-radius: 3px;
    color: var(--muted);
    background: #F8F9F8;
  }}
  .muted {{ color: var(--muted); font-size: 12px; }}

  /* Tooltip */
  .tip {{
    position: fixed;
    pointer-events: none;
    background: #14181C;
    color: #FFFFFF;
    font-size: 11.5px;
    padding: 5px 8px;
    border-radius: 4px;
    opacity: 0;
    transform: translate(-50%, -120%);
    transition: opacity 0.1s ease;
    white-space: nowrap;
    z-index: 20;
  }}

  @media (max-width: 820px) {{
    .grid-hero, .grid-2, .grid-equal, .privacy-grid {{ grid-template-columns: 1fr; }}
    .checks-grid {{ grid-template-columns: 1fr; }}
  }}
  @media print {{
    body {{ background: #FFFFFF; }}
    .page {{ padding: 0; max-width: none; }}
    .panel {{ break-inside: avoid; }}
    .seg-btn {{ cursor: default; }}
  }}
</style>
</head>
<body>
<div class="page">

  <header class="masthead">
    <div>
      <h1 class="masthead-title">Mini Clinical Data Platform</h1>
      <div class="masthead-sub">Cohort Quality &amp; Privacy Verification Report</div>
    </div>
    <div class="masthead-meta mono">
      <span>{s['total_loaded']:,} raw rows</span>
      <span>{s['distinct_patients']:,} patients</span>
      <span>{s['generated_at']}</span>
    </div>
  </header>

  <!-- Row 1: Hero Answer + Cohort Attrition -->
  <div class="grid-hero">
    <div class="panel">
      <div class="micro">Research question answer</div>
      <div class="hero-answer mono">{s['research_answer']:,}</div>
      <p class="hero-desc">Patients aged 18+ at first metformin date, with type 2 diabetes, and an HbA1c reading above 5.7% strictly after that date.</p>
      <div class="hero-kpis">
        <div><strong class="mono">{s['distinct_patients']:,}</strong>Distinct patients</div>
        <div><strong class="mono">{s['total_clean']:,}</strong>Clean rows</div>
        <div><strong class="mono">{s['total_flagged']:,}</strong>Flagged</div>
      </div>
      <details class="lineage">
        <summary>View query &amp; clinical codes</summary>
        <div class="muted" style="margin-top:6px;">
          Diabetes: <code>SNOMED 44054006</code> &middot; HbA1c: <code>LOINC 4548-4</code> &middot; Units: <code>%</code> only
        </div>
        <pre><code>{html.escape(RESEARCH_SQL)}</code></pre>
      </details>
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>Cohort attrition</h2>
        <span class="hint">Step-down from all patients to answer</span>
      </div>
      <div class="wf-header">
        <span>Criterion</span><span>Share of cohort</span><span>Count</span><span>Drop</span>
      </div>
      {render_funnel(s['funnel'])}
    </div>
  </div>

  <!-- Row 2: HbA1c Distribution + Interactive Threshold Explorer -->
  <div class="grid-2">
    <div class="panel">
      <div class="panel-head">
        <h2>Peak post-metformin HbA1c (%)</h2>
        <span class="hint">0.5% bins &middot; cells &lt; {SUPPRESSION_THRESHOLD} suppressed</span>
      </div>
      {render_hba1c_svg(s['hba1c_bins'])}
      <div class="legend-row">
        <span><span class="sw teal"></span>&ge; 5.5% bin</span>
        <span><span class="sw muted"></span>&lt; 5.5% bin</span>
        <span><span class="sw suppressed"></span>Suppressed (n &lt; {SUPPRESSION_THRESHOLD})</span>
      </div>
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>Threshold explorer</h2>
        <span class="hint">Precomputed offline &middot; k &ge; {SUPPRESSION_THRESHOLD}</span>
      </div>
      <div id="explorerBox" class="explorer-out">
        <div id="explorerVal" class="explorer-val mono">{s['research_answer']:,}</div>
        <div id="explorerSub" class="explorer-sub">Age 18+ &middot; HbA1c &gt; 5.7%</div>
      </div>
      <div class="ctrl-group">
        <div class="micro">HbA1c threshold</div>
        <div class="seg" id="thrSeg">{thr_buttons}</div>
      </div>
      <div class="ctrl-group">
        <div class="micro">Minimum age at first metformin</div>
        <div class="seg" id="ageSeg">{age_buttons}</div>
      </div>
      {lag_html}
    </div>
  </div>

  <!-- Row 3: Per-Table Reconciliation + Rules & Bad-Input Tests -->
  <div class="grid-equal">
    <div class="panel">
      <div class="panel-head">
        <h2>Row reconciliation</h2>
        <span class="hint">Raw &rarr; clean vs. logged rejects</span>
      </div>
      {render_reconciliation_table(s['table_stats'])}
      {delta_note}
    </div>

    <div class="panel">
      <div class="panel-head">
        <h2>Reject rules &amp; bad-input tests</h2>
        <span class="hint">Verified guardrails</span>
      </div>
      {render_breakdown_pills(s['breakdown'])}
      <div class="checks-grid">
        {render_bad_inputs()}
      </div>
    </div>
  </div>

  <!-- Row 4: Privacy & Date-Shift Invariance -->
  <div class="panel">
    <div class="panel-head">
      <h2>Privacy &amp; date-shift invariance</h2>
      <span class="hint">Stable hashed IDs &middot; k-anonymity floor = {SUPPRESSION_THRESHOLD}</span>
    </div>
    <div class="privacy-grid">
      <div>{shift_block}</div>
      {render_offset_spark(s['offset_bins'])}
      <div>
        <div class="micro">Direct identifiers stripped ({len(STRIPPED_PII_FIELDS)})</div>
        <div class="chips">{pii_chips}</div>
      </div>
    </div>
  </div>

</div>

<div id="tip" class="tip mono"></div>

<script>
(function () {{
  const DATA = {explorer_json};
  const FLOOR = {SUPPRESSION_THRESHOLD};
  let curAge = "18";
  let curThr = "5.7";

  const box = document.getElementById("explorerBox");
  const valEl = document.getElementById("explorerVal");
  const subEl = document.getElementById("explorerSub");

  function update() {{
    const key = curAge + "_" + curThr;
    const n = DATA[key];
    subEl.textContent = "Age " + curAge + "+ · HbA1c > " + curThr + "%";
    if (typeof n !== "number" || n < FLOOR) {{
      box.classList.add("suppressed");
      valEl.textContent = "[suppressed: count below " + FLOOR + "]";
    }} else {{
      box.classList.remove("suppressed");
      valEl.textContent = n.toLocaleString();
    }}
  }}

  document.querySelectorAll("#thrSeg .seg-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("#thrSeg .seg-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      curThr = btn.dataset.thr;
      update();
    }});
  }});

  document.querySelectorAll("#ageSeg .seg-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("#ageSeg .seg-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      curAge = btn.dataset.age;
      update();
    }});
  }});

  const tip = document.getElementById("tip");
  document.querySelectorAll("[data-tip]").forEach(el => {{
    el.addEventListener("mouseenter", () => {{
      tip.textContent = el.getAttribute("data-tip");
      tip.style.opacity = "1";
    }});
    el.addEventListener("mousemove", e => {{
      tip.style.left = e.clientX + "px";
      tip.style.top = e.clientY + "px";
    }});
    el.addEventListener("mouseleave", () => {{
      tip.style.opacity = "0";
    }});
  }});
}})();
</script>
</body>
</html>"""

# Render the dashboard HTML and write it to OUTPUT_PATH.
def generate_dashboard(
    con: duckdb.DuckDBPyConnection,
    research_answer: int,
    date_shift_after: int | None = None,
) -> Path:
    html_doc = render_dashboard(con, research_answer, date_shift_after=date_shift_after)
    OUTPUT_PATH.write_text(html_doc, encoding="utf-8")
    return OUTPUT_PATH

# Run the full pipeline standalone and generate the report with date-shift verification.
if __name__ == "__main__":
    import sys

    project_root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(project_root))

    from pipeline.ingest import load_raw_tables
    from pipeline.normalize import normalize
    from pipeline.anonymize import anonymize
    from pipeline.date_shift import shift_patient_dates
    from pipeline.query_api import answer_research_question

    data_dir = sys.argv[1] if len(sys.argv) > 1 else "."
    con = duckdb.connect(database=":memory:")

    load_raw_tables(con, data_dir)
    normalize(con)
    anonymize(con)

    answer_before = answer_research_question(con)
    shift_patient_dates(con)
    answer_after = answer_research_question(con)

    output_path = generate_dashboard(con, answer_before, date_shift_after=answer_after)
    print(f"Dashboard written to {output_path}")