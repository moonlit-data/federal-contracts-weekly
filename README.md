# Federal contracts weekly

`python` `duckdb` `usaspending-api` `matplotlib` `openpyxl` `pytest` `github-actions`

A small company in Florida sells IT services to federal agencies. Every Monday this
tool builds one short report: last week's new contract actions in their market
(NAICS 541511/541512/541513/541519/518210 performed in FL), contracts whose period of
performance ends in 6–12 months (recompete leads, ranked by value), week-over-week and
trailing-12-week trends, and the top recipients. Everything is configured in
`config.yml`, so the same code works for another company or state.

## Results

Real data, pulled from USAspending.gov on 2026-11-20, for the 12 weeks ending
2026-11-15 (2026-W35 → 2026-W46). Every number below is written by the code into
`results/` first and quoted from there.

| Metric | Value |
|---|---|
| Contract actions over 12 weeks | 243 |
| New base awards over 12 weeks | 84 |
| Net obligations over 12 weeks | $242,856,144 |
| Contracts expiring in the next 6–12 months | 285 worth $1,699,141,414 in obligations to date |
| Top agency (12 wk) | Department of Veterans Affairs — $66,610,331 |
| Top recipient (12 wk) | Par Excellence Systems, Inc — $48,923,882 |

1. **$242.9M** was obligated across 243 contract actions in the last 12 weeks; 84 of
   those actions were new awards, the rest modifications.
2. **The spike lines up with the federal fiscal-year end.** FY2026 closed on
   2026-09-30, and the data shows the pattern that produces: the two weeks
   straddling it (W39–W40) produced $132.4M — W40 was the peak at $108.6M over
   the 9 weeks past the 21-day reporting threshold, with $104.4M signed in the
   FY's last three days. **W41 then looks like the FY2027 hangover**: only
   7 actions for a net −$12.7K — three de-obligations, two zero-dollar mods,
   one other mod — and the single new award was $30,775.
3. **285 contracts worth $1.70B in obligations to date** (not ceilings) end between
   2027-05-15 and 2027-11-15 — the recompete pipeline. One award dominates it: a GSA
   delivery order to Peraton worth $827.6M ending 2027-05-16. Without it, the
   pipeline is $871.5M across 284 contracts.
4. **Five agencies account for $214.8M of the trailing window** — VA, GSA, DHS, HHS
   and Treasury — and the single largest recipient is Par Excellence Systems, Inc at
   $48.9M.
5. **W44–W46 are still being reported** — they are hatched in the charts, flagged in
   the tables and excluded from peaks. The API exposes no per-transaction reported
   timestamp, so lag cannot be measured from one pull; the cut-off is any week ending
   within 21 days of the pull date (`incomplete_days` in `config.yml`), and re-running
   the backfill weekly builds the lag evidence.

The Monday report (see [reports/latest/report.html](reports/latest/report.html),
[xlsx](reports/latest/report.xlsx), [md](reports/latest/report.md)) rendered to PNG
by `scripts/render_report_png.py`:

![HTML email report for week 2026-W46: new actions, expiring contracts, trends and top recipients](docs/img/report_screenshot.png)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/weekly_obligations_dark.png">
  <img alt="Bar chart of weekly net obligations in $M over 12 weeks, peaking at $108.6M in 2026-W40; the last three weeks are hatched as still being reported" src="docs/img/weekly_obligations_light.png">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/expiring_by_month_dark.png">
  <img alt="Bar chart of contract obligations to date expiring per month between May and November 2027" src="docs/img/expiring_by_month_light.png">
</picture>

## How it works

```mermaid
flowchart LR
    S[Cron / GitHub Actions /<br/>Task Scheduler] --> R[python -m fedreport latest]
    R --> F[Fetch USAspending API v2<br/>retry + backoff + cache]
    F --> D[(data/history.duckdb<br/>raw JSON + normalised tables<br/>idempotent upserts)]
    D --> Q[Data-quality checks<br/>row counts vs API, dupes,<br/>missing fields, negatives]
    Q --> B[Build report<br/>SQL in sql/ + PNG charts<br/>lag weeks marked incomplete]
    B --> O[reports/YYYY-Www/<br/>html + xlsx + md<br/>reports/latest + results/]
    O --> E[optional email via SMTP<br/>env vars only, off by default]
```

Key decisions are in [docs/decisions.md](docs/decisions.md); a code tour for
interviews is in [docs/walkthrough.md](docs/walkthrough.md). In short: a "new award"
is a transaction with modification number `0` (the FPDS base action); everything
else is a modification. The expiring list comes from an award-level scan
(`spending_by_award`) over the last 24 months of activity, filtered to end dates in
the window — the transaction API exposes no end-date filter, so this is the
documented approximation.

## Data

- **Source:** [USAspending.gov API v2](https://api.usaspending.gov) — public, no key.
- **Licence/terms:** U.S. government public data; the API asks for a polite
  User-Agent and no bulk hammering — the client retries on 429/5xx with exponential
  backoff, pauses between pages, and caches raw responses in `data/raw/`
  (`scripts/verify_raw.py` checks the cache with SHA-256).
- **Date pulled:** 2026-11-20. Size: 243 transactions, 2,719 awards in the
  latest snapshot (one snapshot per report week); raw responses cached under
  `data/raw/` (count logged per run — it varies by machine).
- **Caveats:** data lags (especially DoD), no reported-timestamp field on
  transactions, and negative obligations are documented in
  [docs/data_notes.md](docs/data_notes.md).

## Reproduce

```bash
python -m venv .venv && source .venv/bin/activate   # or .venv\Scripts\activate on Windows
pip install -r requirements.txt
python -m fedreport backfill --weeks 12      # fetch last 12 complete weeks + build reports
python -m fedreport latest                   # weekly run: fetch + report the last complete week
python -m fedreport run --week-ending 2026-11-15   # any specific week
python -m fedreport backfill --weeks 12 --refresh  # re-fetch every week, revising history:
# rows agencies filed late appear, and rows the source stopped returning are dropped
```

Outputs land in `reports/<ISO week>/`, `reports/latest/`, `results/` and
`docs/index.html` (ready for GitHub Pages).

## Scheduling

Three documented options; all run `python -m fedreport latest` from the repo root.

1. **GitHub Actions** — `.github/workflows/weekly-report.yml` runs a Monday cron
   (`23 12 * * 1`, 07:23 EST) that installs deps, runs `latest`, and commits
   `reports/`, `results/` and `docs/index.html`. It can also be started by hand
   from the Actions tab (`workflow_dispatch`).
2. **Linux cron:**
   ```
   23 7 * * 1 cd /path/to/federal-contracts-weekly && .venv/bin/python -m fedreport latest --config config.yml >> logs/scheduler.log 2>&1
   ```
3. **Windows Task Scheduler:**
   ```
   schtasks /Create /SC WEEKLY /D MON /ST 07:23 /TN "FederalContractsWeekly" /TR "\"C:\path\to\federal-contracts-weekly\.venv\Scripts\python.exe\" -m fedreport latest --config \"C:\path\to\federal-contracts-weekly\config.yml\""
   ```

Optional email delivery: set `email.enabled: true` in `config.yml` or pass `--email`,
and provide credentials via environment variables only: `FEDREPORT_SMTP_HOST`,
`FEDREPORT_SMTP_PORT`, `FEDREPORT_SMTP_USER`, `FEDREPORT_SMTP_PASS`,
`FEDREPORT_EMAIL_FROM`, `FEDREPORT_EMAIL_TO`. Off by default; nothing is hard-coded.

## Tests

```bash
python -m pytest tests -q
```

47 tests, no network. Recorded API fixtures in `tests/fixtures/`; coverage includes
pagination, retry/backoff on 429/500, idempotent atomic week writes, stale-row
reconcile, the new-vs-modification rule, expiry-window edges, ISO week
boundaries, per-week status flagging, output escaping, an end-to-end report
build, the no-external-resources HTML rule, and byte-identical `results/` on
re-run. `docs/review_response.md` maps each regression test to the review
finding it covers.

## Repository layout

```
fedreport/        package: cli, api client, collect, db, quality, charts, report, emailer
sql/              the report queries, one file per section, header comment in each
reports/          committed outputs: <week>/{report.html,report.xlsx,report.md,img/}
results/          headline numbers the README quotes (summary.json + CSVs)
tests/            pytest suite + recorded API fixtures
docs/             decisions.md, data_notes.md, walkthrough.md, index.html, img/
scripts/          render_report_png.py, verify_raw.py
.github/workflows/ weekly-report.yml — the Monday report run
data/             gitignored: history.duckdb + raw API cache + manifest
```

## Limitations

- **Reporting lag.** DoD contract actions can take up to ~90 days to appear; recent
  weeks under-report until agencies catch up. Each week is flagged from its own
  pull date — "still being reported", "past reporting threshold", or "not
  fetched" — and incomplete weeks are excluded from peaks; "past the threshold"
  is a status, not a completeness guarantee. Lag itself cannot be measured from
  a single pull (no per-transaction reported timestamp) — re-running the
  backfill weekly accumulates that evidence.
- **Expiring list is an approximation.** It finds awards with any activity in the
  last 24 months; a contract that was untouched for 24+ months and ends in the
  window is missed. Values are obligations to date, not ceilings or remaining
  value, and the End Date can still move with future modifications.
- **Obligations are net**, not ceilings: de-obligations are negative by design.
- **NAICS coding is noisy** — awards carry the primary code the CO assigned, so a
  541519-coded award for software work still lands here.
