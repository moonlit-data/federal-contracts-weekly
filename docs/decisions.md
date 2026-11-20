# Decisions

Choices made where the task left room. Simplest reasonable option was chosen each
time; rationale in one line.

## Report semantics

- **"New award" = modification number `0`** (or `00`): the FPDS base action that
  creates the award. Every other `Mod` value is a modification. The transaction
  `Action Type` is not used because the field is often null and mixes creation
  and funding actions; `Mod` is the documented FPDS convention.
- **"Contract vehicle"** = the parent IDV PIID parsed out of
  `generated_internal_id` (`CONT_AWD_<piid>_<agcy>_<parent_piid>_<parent_agcy>`)
  for orders and BPA calls; `-NONE-` means a standalone award, in which case the
  report shows the contract award type instead.
- **Week = ISO Monday–Sunday.** `--week-ending` accepts any date and snaps to the
  Sunday ending that ISO week (labeled `YYYY-Www`). `latest` uses the most recent
  Sunday *strictly before* today, so a Monday cron covers the week that just closed
  and a Sunday run never reports a week still in progress.
- **Expiring-contract window** is `[week_end + expire_min_months, week_end +
  expire_max_months]` on the award's current end date, both bounds inclusive.
  The value shown is obligations to date (the API's `Award Amount`), not the
  contract ceiling.
- **Recent weeks are marked "still being reported".** A week is incomplete when
  it ended fewer than `incomplete_days` (default 21) before its *own* pull date
  (`pull_log`, one entry per fetched week — so refreshing one week never makes
  an unfetched week look current) — 21 chosen because most civilian agencies
  report within ~2–3 weeks while DoD can lag ~90 days, so it catches the bulk
  of the drop-off without marking the whole window suspect. Weeks without a
  pull are labelled `not fetched`. These are status labels, not completeness
  claims: "past reporting threshold" means the threshold passed, not that
  reporting finished. Incomplete weeks are hatched in charts, flagged in tables
  (CSV `status` column, HTML/XLSX notes), and excluded from peak/WoW claims —
  with no week past the threshold the peak is reported as `null`, never a
  fallback. The API has no per-transaction reported timestamp, so lag is not
  estimated — the check states that plainly instead of faking a proxy.
- **Amounts are net obligations** — de-obligations stay negative rather than being
  filtered out; the data-quality footer counts them.

## Fetching

- **New actions** come from `spending_by_transaction` filtered to the week, the
  NAICS list, the states and contract award-type codes A–D.
- **Expiring contracts** come from `spending_by_award` over the last
  `lookback_months` (default 24) of activity, filtered locally on `End Date`. The
  transaction search has no end-date field and the award search cannot filter by
  it, so a bounded look-back is the documented approximation — see
  `docs/data_notes.md`.
- **Transactions are keyed by a hash** of (`generated_internal_id`, `Mod`,
  `internal_id`) — the stable FPDS action identity. `internal_id` identifies
  the *award*, not the action, so all modifications of one award share it; and
  amount/date are deliberately left out of the key so a corrected transaction
  updates in place rather than double-counting.
- **Weeks are stored atomically and reconciled.** Each week's pages land in one
  transaction (`replace_week_transactions`); when the fetch is complete and the
  row count matches the API's own count endpoint, rows the source no longer
  returns are deleted, so rescinded or corrected actions can't linger. A
  partial fetch only upserts — a truncated response never deletes good rows.
- **Award snapshots are per report week**, stored as
  `(generated_internal_id, snapshot_week)` and reconciled the same way, because
  the expiring window is anchored at each week's own Sunday — one snapshot at
  the newest week cannot answer an older week's window.
- **Raw responses are cached** in `data/raw/` by request SHA-256; each cached
  file stores its `fetched_at`, which is what the report quotes as the pull date.
  Pages of one fetch are staged (`*.staging`) and committed only when the whole
  fetch succeeds, so a failed refresh can never mix old and new pages. Re-runs
  are free, deterministic and polite to the API. `--refresh` bypasses the cache
  when fresh numbers matter.
- **Pagination**: transactions page with `page` + `hasNext`; awards page with
  `last_record_unique_id` / `last_record_sort_value` continuation, which is
  required for deep result sets.

## Outputs

- **`reports/latest/` is a copy** of the newest weekly folder, so links are
  stable; `docs/index.html` lists every week for GitHub Pages.
- **`results/` holds every number** quoted publicly (README, report). Nothing in
  `results/` depends on wall-clock time, so two runs on the same data are
  byte-identical; pull date comes from the stored `fetched_at`, not the clock.
- **Agencies include/exclude is applied at query time**, not fetch time — the raw
  data stays complete and the filter is a presentation choice.
- **Email is opt-in** (`email.enabled` or `--email`) and credentials come only
  from `FEDREPORT_*` environment variables.

## Scheduling

- The GitHub Actions workflow ships at `deploy/github-actions-weekly.yml`
  rather than `.github/workflows/` — a fresh account cannot push workflow files
  without extra permissions, so the README tells the user to copy it into place.

## Testing

- Fixtures are trimmed real responses plus synthetic edge pages; the API client
  accepts an injected session/sleeper/cache so retry logic is tested without
  network or real sleeps.
- `internal_id` colliding across rows is tested implicitly by the fixture that
  carries the same award twice — the pipeline test asserts all four rows survive.
