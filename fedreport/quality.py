"""Data-quality checks computed on every run and printed in the report footer.

``rows_fetched`` vs ``api_total`` compares what the API returned against its own
count endpoint for the identical filter.

Reporting lag is deliberately NOT measured here: the transaction endpoint
exposes no per-transaction "date reported"/modified timestamp (verified against
the API's valid-fields list), so lag cannot be measured from a single pull.
Instead, weeks ending within ``cfg.incomplete_days`` of the pull date are flagged
"still being reported" in every chart and table, and rerunning the backfill
weekly accumulates the evidence of late-arriving rows. See docs/data_notes.md.
"""
from __future__ import annotations


def week_checks(con, week_label: str, api_total: int, rows_fetched: int,
                duplicates_in_response: int = 0) -> dict:
    row = con.execute(
        """
        SELECT
            count(*) AS stored,
            count(DISTINCT tx_key) AS distinct_ids,
            count(*) FILTER (recipient IS NULL) AS missing_recipient,
            count(*) FILTER (naics IS NULL) AS missing_naics,
            count(*) FILTER (amount < 0) AS negative_rows,
            coalesce(sum(amount) FILTER (amount < 0), 0) AS negative_amount,
            count(*) FILTER (is_new_award) AS new_awards,
            count(*) FILTER (NOT is_new_award) AS modifications
        FROM transactions WHERE week_label = $wk
        """,
        {"wk": week_label},
    ).fetchone()
    keys = [
        "stored", "distinct_ids", "missing_recipient", "missing_naics",
        "negative_rows", "negative_amount", "new_awards", "modifications",
    ]
    checks = dict(zip(keys, row))
    checks["rows_fetched"] = rows_fetched
    checks["api_total"] = api_total
    checks["count_matches"] = api_total is None or rows_fetched == api_total
    checks["duplicates_in_response"] = duplicates_in_response
    return checks


def award_checks(api_total: int, rows_fetched: int) -> dict:
    return {
        "rows_fetched": rows_fetched,
        "api_total": api_total,
        "count_matches": api_total is None or rows_fetched == api_total,
    }
