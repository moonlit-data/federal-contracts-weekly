# Data notes — USAspending.gov API v2

Source: `api.usaspending.gov`, public, no key. Endpoints used:

- `POST /api/v2/search/spending_by_transaction/` — one row per contract *action*
  (base award or modification). Page `limit` max 100; paginate with `page` until
  `page_metadata.hasNext` is false.
- `POST /api/v2/search/spending_by_award/` — one row per award. Page `limit` max
  100; deep pages require echoing `last_record_unique_id` and
  `last_record_sort_value` from `page_metadata` into the next request.
- `POST /api/v2/search/spending_by_transaction_count/` and
  `…/spending_by_award_count/` — the API's own row count for the same filters;
  used as the baseline in the data-quality check.

Official docs: https://api.usaspending.gov/docs/ and the USAspending data
dictionary. Known limits and lags that matter for this report:

- **DoD reporting delay.** Defense contract actions can lag up to ~90 days before
  they appear in USAspending; other agencies are typically days to a few weeks.
  A weekly run therefore undercounts recent weeks; the missing rows show up
  later. Re-run a week with `--refresh` to pick them up.
- **Reporting lag cannot be measured from one pull.** `Action Date` is when the
  contracting officer signed the action; the record can reach the API days or
  months later, and the transaction endpoint exposes *no* per-transaction
  "date reported"/modified timestamp (verified against the API's
  `fields` valid-values list — the closest, `Issued Date`, is the *base award's*
  issue date and does not move with modifications). So this project does not
  pretend to measure lag: every week ending within `incomplete_days` (default
  21) of *that week's own pull date* (tracked per fetch in the `pull_log`
  table) is marked **"still being reported"** — hatched in the charts, flagged
  in the tables, excluded from peak/WoW statements. A week never fetched is
  "not fetched"; "past reporting threshold" means the threshold passed, not
  that reporting finished. Re-running the backfill weekly accumulates the real
  lag evidence.
- **`Award Amount` in the award search is obligations to date**, not the
  contract ceiling and not remaining value; and `End Date` is the
  period-of-performance *current* end date, which moves with modifications.
- **Modifications vs. new awards.** A transaction with `Mod = '0'` is the base
  action; all other mods are later changes (exercise of options, funding,
  de-obligations). Summing transaction amounts is net obligation change, not
  contract count.
- **Negative obligations.** De-obligation mods carry negative
  `Transaction Amount`. They are kept (they are real money leaving) and counted
  in the data-quality footer.
- **`internal_id` is award-level**, not transaction-level. Every modification of
  one award repeats it — deduplicating on it loses rows. Transactions are
  keyed on a hash of `generated_internal_id` + `Mod` + `internal_id`; amount
  and action date are deliberately excluded so a corrected transaction
  updates its row rather than inserting a duplicate.
- **NAICS coding quality.** The code on an award is the primary one the
  contracting officer assigned; work that is really software development can be
  coded under a neighbour NAICS. The configured five-code list is the market
  definition, not a complete census.
- **Records can move backwards.** Corrections and rescissions mean a re-fetch
  of a week can return rows changed *or gone*. Week writes are atomic, and
  when the API's own count matches the fetch, rows no longer returned are
  deleted — stale data can't linger. A partial fetch only upserts, so a
  truncated response never deletes good rows.
- **Rate limits.** Not formally published; the client treats 429/5xx as
  retryable with exponential backoff and jitter, sends a descriptive
  User-Agent, pauses between pages, and caches raw responses so re-runs make
  zero calls.
