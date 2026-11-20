# Walkthrough — explaining this project in an interview

A plain-English tour in the order the code runs, then the hard design decisions,
then likely questions with model answers that cite the real numbers from the
last backfill (data pulled 2026-11-20, weeks 2026-W35 → 2026-W46).

## The tour, in run order

1. **`config.yml` / `fedreport/config.py`** — everything market-specific is data,
   not code: the five NAICS codes, the state list, the 6–12 month expiry window,
   the 24-month look-back, the 12-week trend window, agency include/exclude.
   `load_config` resolves paths relative to the config file so the scheduler can
   run it from anywhere. Change the YAML and the same tool reports on Texas or a
   different NAICS mix.
2. **`fedreport/cli.py`** — argparse with three commands: `run --week-ending`,
   `backfill --weeks`, `latest`. Each opens the log file (rotating, in `logs/`),
   connects DuckDB, builds the API client, and returns exit code 0/1/2 — a
   scheduler alerts on non-zero, and the `runs` table records what happened.
3. **`fedreport/week.py`** — all week math is plain `datetime.date`, no time
   zones. A week is ISO Monday–Sunday; `latest` picks the most recent Sunday
   strictly before today.
4. **`fedreport/api.py`** — the USAspending client. `post()` does retry with
   exponential backoff on 429/5xx, caches each response in `data/raw/` keyed by
   request SHA-256, and stamps it `fetched_at`. `fetch_transactions` pages with
   `page`/`hasNext`; `fetch_awards` uses `last_record_*` continuation, needed for
   deep pages; `fetch_contract_count` hits the `*_count` endpoint as the
   data-quality baseline. Session and sleeper are injectable, so tests fake them.
5. **`fedreport/collect.py`** — builds the filter (time period + NAICS + states +
   contract award types), calls the client, normalises every row (including
   pulling the contract vehicle — the parent IDV PIID — out of
   `generated_internal_id`), marks `is_new_award` from `Mod`, and writes the
   week atomically — a complete, count-verified fetch also deletes rows the
   source stopped returning. `collect_week` handles one ISO week;
   `collect_award_snapshot` scans the last 24 months of award activity for
   that week's expiring list.
6. **`fedreport/db.py`** — DuckDB with five tables: `runs`, `raw_requests`,
   `transactions`, `awards` (keyed per `snapshot_week`), `pull_log` (every
   fetch's scope + time, so each week's freshness is its own). Writes are
   `INSERT OR REPLACE` inside one transaction per batch, so re-running a week
   changes nothing and a failed batch leaves nothing behind.
7. **`sql/*.sql`** — the report queries live as files with header comments:
   `new_actions`, `expiring_contracts`, `trend_agency`, `trend_naics`,
   `top_recipients`, `week_totals`. Every `ORDER BY` has a tie-break.
8. **`fedreport/quality.py`** — the checks printed in every report footer: rows
   fetched vs. the API's own count, duplicates, missing recipient/NAICS and
   negative obligations. Reporting lag is deliberately *not* measured — the API
   has no per-transaction reported timestamp — so weeks close to the pull date
   are instead flagged "still being reported" everywhere they appear.
9. **`fedreport/charts.py`** — matplotlib, light and dark PNG at 200 DPI, fixed
   categorical palette, >6 categories folded into "Other", titles that state the
   finding computed from the data (e.g. "Obligations peaked at $108.6M in
   2026-W40").
10. **`fedreport/report.py`** — `build_report` runs the SQL, renders the
    email-friendly `report.html` (inline CSS, 680px, PNGs embedded as base64),
    `report.xlsx` (one sheet per section via openpyxl), `report.md`, refreshes
    `reports/latest/` and `docs/index.html`, and writes `results/` — the only
    place public numbers come from.
11. **`fedreport/emailer.py`** — optional SMTP; reads `FEDREPORT_*` env vars only.
12. **`scripts/`** — `render_report_png.py` screenshots the HTML with headless
    Chrome for the README; `verify_raw.py` SHA-256-checks the raw cache.
13. **`tests/`** — offline pytest with recorded fixtures.

## The hard decisions and why

1. **What is a "new award"?** `Mod == '0'` — the FPDS base action. Alternatives
   (Action Type) are often null and mix semantics.
2. **Transaction identity.** `internal_id` is per-*award*, not per-action —
   the same id repeats on every modification, and keying on it dropped 40 real
   rows (243 fetched → 203 stored). The key is a hash of
   `generated_internal_id` + `Mod` + `internal_id` — amount and date are left
   out so a source correction updates the row instead of double-counting it.
3. **How to find expiring contracts** when the API can't filter by end date:
   scan awards with any activity in the last 24 months and filter `End Date`
   locally. Deliberately documented as an approximation.
4. **Reporting lag is shown, not measured.** The transaction API has no
   per-transaction reported/modified timestamp (verified against the
   `fields` valid-values list; `Issued Date` is the base award's date and does
   not move with mods). Rather than fake a proxy, any week ending within
   `incomplete_days` (21) of the pull date is marked "still being reported" —
   hatched in charts, flagged in tables, excluded from peak statements. Weekly
   re-runs of the backfill accumulate the real lag evidence.
5. **Determinism.** `results/` contains no wall-clock values; pull date comes
   from the stored `fetched_at`; every ORDER BY has a tie-break; the test runs
   the pipeline twice and byte-compares.
6. **Cache over live calls.** Past weeks are immutable data, so caching raw
   responses makes re-runs free, polite and reproducible; `--refresh` opts out.
7. **HTML for email.** Inline styles, table layout, ≤680px, charts as base64
   PNG — no external resources, verified by a test.
8. **Filter agencies at query time**, not fetch time — raw data stays
   complete, and the include/exclude list is a SQL filter on every aggregate
   (week totals, trends, recipients, expiring), recorded in `summary.json`.
9. **One awards snapshot per report week** — the expiring window is anchored
   at each week's own Sunday, so a single snapshot at the newest week would
   mis-answer every older week's recompete list. Each snapshot is tagged
   `snapshot_week` and reconciled independently; a short or count-mismatched
   award fetch aborts the run instead of publishing a wrong pipeline.
10. **`results/` as the source of truth** for every public number — a test
    cross-checks the README against `summary.json`. `summary.json` also records
    `incomplete_weeks`, the complete-week `peak_week`, and
    `expiring_value_excluding_largest` so the README's dominance claim
    (a $827.6M GSA order is nearly half the $1.70B pipeline) is checkable.

## Likely interview questions

1. **What does the tool do?** A weekly report for an IT services company selling
   to federal agencies: last week's actions, expiring contracts, trends, top
   recipients — 243 actions and $242.9M in obligations in the last 12 weeks.
2. **Why DuckDB?** Embedded, zero-admin, fast for this size — 243 transactions
   and 2,719 awards — and SQL stays in `sql/` where a reviewer can read it.
3. **How is "new award" defined?** FPDS base action — `Mod = '0'`; everything
   else is a modification. 84 of 243 actions were new awards.
4. **How are recompete leads found?** An award-level scan over 24 months of
   activity, filtered to period-of-performance ends in 6–12 months — found 285
   contracts worth $1.70B, the largest a $827.6M GSA order ending 2027-05-16.
5. **How do you stay polite to a public API?** 100-row pages, pause between
   requests, exponential backoff on 429/5xx, a descriptive User-Agent, and a
   response cache so re-runs make zero calls.
6. **What breaks at scale?** The awards scan grows with `lookback_months`; the
   continuation-token pagination and the cache are what keep it tractable.
7. **How is it deterministic?** No wall-clock in `results/`, tie-broken ORDER BYs,
   hashed-row upserts, `fetched_at` from the cache — a test byte-compares two runs.
8. **What are the data's limits?** DoD lag up to ~90 days, `End Date` moves with
   modifications, obligations are net not ceilings, and NAICS codes are noisy.
9. **How would you extend it?** Point `config.yml` at another state or NAICS
   list — nothing else changes; add `--refresh` to a cron to catch late rows.
10. **Where could numbers be wrong?** The expiring list misses awards idle >24
    months, and `End Date` can move — both called out in Limitations and the
    report's data-quality footer.
11. **How is it tested without network?** Recorded API fixtures plus an injected
    session/sleeper — the suite covers pagination, retries, idempotency,
    boundary rules, week-status flagging, a full report build, and a
    regression test per item of the last independent review
    (docs/review_response.md).
12. **What would you do next?** Re-run the backfill weekly to turn the "still
    being reported" flags into a measured lag curve (W44–W46 sit under the flag
    now), and add recipient-parent rollups. The other shape in the data is
    seasonal, not lag: W39–W40 produced $132.4M around the Sep-30 fiscal-year
    end, and W41 opened FY2027 with 7 bookkeeping actions for net −$12.7K.
