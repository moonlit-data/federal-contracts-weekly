"""Fetch + normalise + store.

* ``collect_week`` stores one report week's contract actions.
* ``collect_award_snapshot`` stores every award with recent activity in the
  market, which the expiring-contracts section filters by end date.

What counts as a "new award": a transaction whose ``Mod`` equals ``"0"`` is the
base action that creates the award; anything else is a modification. That is
the FPDS convention, and it is the rule this report uses.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date

from . import api, db
from .week import add_months, week_end_for, week_label, week_start_for

log = logging.getLogger("fedreport.collect")

TX_FIELDS = [
    "Award ID", "Mod", "Recipient Name", "Recipient UEI", "Action Date",
    "Issued Date", "Action Type", "Transaction Amount", "Award Type",
    "Awarding Agency", "Awarding Sub Agency", "Funding Agency",
    "naics_code", "naics_description", "product_or_service_code",
    "Transaction Description", "Last Date to Order",
    "pop_state_code", "pop_city_name",
    "generated_internal_id", "internal_id",
]

AWARD_FIELDS = [
    "Award ID", "Recipient Name", "Start Date", "End Date", "Award Amount",
    "Awarding Agency", "Awarding Sub Agency", "Funding Agency",
    "Contract Award Type", "Description", "naics_code",
    "Last Modified Date", "generated_internal_id",
]


def market_filters(cfg, start: date, end: date) -> dict:
    return {
        "time_period": [{"start_date": start.isoformat(), "end_date": end.isoformat()}],
        "award_type_codes": cfg.award_type_codes,
        "naics_codes": {"require": cfg.naics_codes},
        "place_of_performance_locations": [
            {"country": cfg.pop_country, "state": s} for s in cfg.states
        ],
    }


def parent_piid(generated_internal_id: str | None) -> str | None:
    """Parent IDV PIID inside 'CONT_AWD_<piid>_<agcy>_<parent>_<parent_agcy>'.

    For delivery/task orders this is the contract vehicle; '-NONE-' means the
    award is standalone.
    """
    if not generated_internal_id:
        return None
    parts = generated_internal_id.split("_")
    if len(parts) >= 6 and parts[4] and parts[4] != "-NONE-":
        return parts[4]
    return None


def tx_key(raw: dict) -> str:
    """Stable key for one contract action.

    The API's ``internal_id`` identifies the *award* - every modification of an
    award repeats it. ``generated_internal_id`` + ``Mod`` is the FPDS identity
    of the action (award + modification number), so the key is a hash of those
    plus ``internal_id``. Amount and action date are deliberately NOT in the
    key: when the source corrects them, the row is updated in place instead of
    leaving a stale duplicate that double-counts. Rows the source no longer
    returns are removed by the week-level reconcile in
    ``db.replace_week_transactions``.
    """
    parts = [
        str(raw.get("generated_internal_id")),
        str(raw.get("Mod") or "").strip(),
        str(raw.get("internal_id")),
    ]
    return hashlib.md5("|".join(parts).encode()).hexdigest()


def tx_row(raw: dict, wk_label: str, wk_end: date, fetched_at: str) -> dict:
    mod = (raw.get("Mod") or "").strip()
    return {
        "tx_key": tx_key(raw),
        "internal_id": raw.get("internal_id"),
        "generated_internal_id": raw.get("generated_internal_id"),
        "award_id": raw.get("Award ID"),
        "mod": mod,
        "is_new_award": mod in ("0", "00"),
        "recipient": raw.get("Recipient Name"),
        "recipient_uei": raw.get("Recipient UEI"),
        "action_date": raw.get("Action Date"),
        "issued_date": raw.get("Issued Date"),
        "action_type": raw.get("Action Type"),
        "amount": raw.get("Transaction Amount"),
        "awarding_agency": raw.get("Awarding Agency"),
        "awarding_sub_agency": raw.get("Awarding Sub Agency"),
        "funding_agency": raw.get("Funding Agency"),
        "naics": raw.get("naics_code"),
        "naics_desc": raw.get("naics_description"),
        "psc": raw.get("product_or_service_code"),
        "award_type": raw.get("Award Type"),
        "description": raw.get("Transaction Description"),
        "parent_piid": parent_piid(raw.get("generated_internal_id")),
        "pop_state": raw.get("pop_state_code"),
        "pop_city": raw.get("pop_city_name"),
        "last_date_to_order": raw.get("Last Date to Order"),
        "week_label": wk_label,
        "week_end": wk_end.isoformat(),
        "fetched_at": fetched_at,
    }


def award_row(raw: dict, snapshot_week: str, fetched_at: str) -> dict:
    return {
        "generated_internal_id": raw.get("generated_internal_id"),
        "snapshot_week": snapshot_week,
        "award_id": raw.get("Award ID"),
        "recipient": raw.get("Recipient Name"),
        "start_date": raw.get("Start Date"),
        "end_date": raw.get("End Date"),
        "award_amount": raw.get("Award Amount"),
        "awarding_agency": raw.get("Awarding Agency"),
        "awarding_sub_agency": raw.get("Awarding Sub Agency"),
        "funding_agency": raw.get("Funding Agency"),
        "contract_award_type": raw.get("Contract Award Type"),
        "description": raw.get("Description"),
        "naics": raw.get("naics_code"),
        "last_modified": raw.get("Last Modified Date"),
        "fetched_at": fetched_at,
    }


def collect_week(con, client: api.Client, cfg, week_ending: date) -> dict:
    """Fetch and store the transactions whose action_date falls in the ISO week
    ending on ``week_ending``. Returns stats for logging and the runs table.

    The whole fetch - every page plus the count call - is staged and committed
    to the response cache as one batch, then written to the database in one
    transaction that deletes stale rows (when the count check passed).
    """
    week_ending = week_end_for(week_ending)
    wk_start = week_start_for(week_ending)
    wk_label = week_label(week_ending)
    filters = market_filters(cfg, wk_start, week_ending)

    with client.cache_batch():
        raw_rows, fetched_at, pages = api.fetch_transactions(client, filters, TX_FIELDS)
        api_total = api.fetch_contract_count(client, api.EP_TRANSACTION_COUNT, filters)

    rows = [tx_row(r, wk_label, week_ending, fetched_at) for r in raw_rows]
    complete = api_total is None or len(raw_rows) == api_total
    n = db.replace_week_transactions(con, wk_label, rows, reconcile=complete)
    db.record_pull(con, f"tx:{wk_label}", fetched_at, len(raw_rows), api_total)
    log.info("week %s: %d transactions across %d page(s), %d stored (reconcile=%s)",
             wk_label, len(rows), pages, n, complete)
    dupes = len(rows) - len({r["tx_key"] for r in rows})
    return {
        "week_label": wk_label,
        "week_end": week_ending,
        "week_start": wk_start,
        "rows_fetched": len(rows),
        "pages": pages,
        "api_total": api_total,
        "fetched_at": fetched_at,
        "duplicates_in_response": dupes,
    }


def collect_award_snapshot(con, client: api.Client, cfg, as_of: date,
                           snapshot_week: str) -> dict:
    """Fetch and store the market's award snapshot *for one report week*.

    The scan covers awards with activity in the ``lookback_months`` before
    ``as_of``; the expiring section reads only the rows tagged
    ``snapshot_week``, so each report uses the snapshot built for its own
    week (backfill builds one per week) and never mixes windows.
    """
    start = add_months(as_of, -cfg.lookback_months)
    filters = market_filters(cfg, start, as_of)
    with client.cache_batch():
        raw_rows, fetched_at, pages = api.fetch_awards(client, filters, AWARD_FIELDS)
        api_total = api.fetch_contract_count(client, api.EP_AWARD_COUNT, filters)
    rows = [award_row(r, snapshot_week, fetched_at) for r in raw_rows]
    complete = api_total is None or len(raw_rows) == api_total
    n = db.replace_snapshot_awards(con, snapshot_week, rows, reconcile=complete)
    db.record_pull(con, f"awards:{snapshot_week}", fetched_at, len(raw_rows), api_total)
    log.info("award snapshot %s (as of %s): %d awards across %d page(s), %d stored",
             snapshot_week, as_of, len(rows), pages, n)
    return {
        "rows_fetched": len(rows),
        "pages": pages,
        "api_total": api_total,
        "fetched_at": fetched_at,
    }
