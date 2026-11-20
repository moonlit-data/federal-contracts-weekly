"""DuckDB storage layer.

Tables
------
runs            one row per CLI execution (started/finished/rows/status/error)
raw_requests    one row per distinct API request (hash-keyed, keeps fetched_at)
transactions    one row per contract action, PK tx_key (stable transaction id)
awards          one row per award per snapshot week,
                PK (generated_internal_id, snapshot_week)
pull_log        one row per successful fetch: (scope, fetched_at, rows,
                api_total). Scope is ``tx:<week_label>`` for a weekly
                transaction pull or ``awards:<week_label>`` for an award
                snapshot, so every week's data freshness is judged by its own
                pull time - including zero-row pulls - and the append-only log
                is the evidence base for late-reported rows arriving on re-runs.

Writes are atomic: ``replace_week_transactions`` / ``replace_snapshot_awards``
wrap the whole batch in one transaction that also deletes stale rows the
source no longer returns (corrections, rescinded actions, reclassified rows).
Re-fetching the same week rewrites the same rows and changes nothing, which is
what makes a repeated ``run`` idempotent.
"""
from __future__ import annotations

import json
from pathlib import Path

import duckdb

TX_COLUMNS = [
    "tx_key", "internal_id", "generated_internal_id", "award_id", "mod", "is_new_award",
    "recipient", "recipient_uei", "action_date", "issued_date", "action_type",
    "amount", "awarding_agency", "awarding_sub_agency", "funding_agency",
    "naics", "naics_desc", "psc", "award_type", "description",
    "parent_piid", "pop_state", "pop_city", "last_date_to_order",
    "week_label", "week_end", "fetched_at",
]

AWARD_COLUMNS = [
    "generated_internal_id", "snapshot_week", "award_id", "recipient",
    "start_date", "end_date", "award_amount", "awarding_agency",
    "awarding_sub_agency", "funding_agency", "contract_award_type",
    "description", "naics", "last_modified", "fetched_at",
]

SCHEMA = [
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id INTEGER PRIMARY KEY,
        command VARCHAR,
        week_label VARCHAR,
        started_at TIMESTAMP,
        finished_at TIMESTAMP,
        rows_fetched INTEGER,
        status VARCHAR,
        error VARCHAR
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS raw_requests (
        request_hash VARCHAR PRIMARY KEY,
        endpoint VARCHAR,
        payload_json VARCHAR,
        fetched_at TIMESTAMP,
        rows_in_response INTEGER
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS transactions (
        tx_key VARCHAR PRIMARY KEY,
        internal_id BIGINT,
        generated_internal_id VARCHAR,
        award_id VARCHAR,
        mod VARCHAR,
        is_new_award BOOLEAN,
        recipient VARCHAR,
        recipient_uei VARCHAR,
        action_date DATE,
        issued_date DATE,
        action_type VARCHAR,
        amount DECIMAL(18,2),
        awarding_agency VARCHAR,
        awarding_sub_agency VARCHAR,
        funding_agency VARCHAR,
        naics VARCHAR,
        naics_desc VARCHAR,
        psc VARCHAR,
        award_type VARCHAR,
        description VARCHAR,
        parent_piid VARCHAR,
        pop_state VARCHAR,
        pop_city VARCHAR,
        last_date_to_order DATE,
        week_label VARCHAR,
        week_end DATE,
        fetched_at TIMESTAMP
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS awards (
        generated_internal_id VARCHAR,
        snapshot_week VARCHAR,
        award_id VARCHAR,
        recipient VARCHAR,
        start_date DATE,
        end_date DATE,
        award_amount DECIMAL(18,2),
        awarding_agency VARCHAR,
        awarding_sub_agency VARCHAR,
        funding_agency VARCHAR,
        contract_award_type VARCHAR,
        description VARCHAR,
        naics VARCHAR,
        last_modified TIMESTAMP,
        fetched_at TIMESTAMP,
        PRIMARY KEY (generated_internal_id, snapshot_week)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pull_log (
        scope VARCHAR,
        fetched_at TIMESTAMP,
        rows_fetched INTEGER,
        api_total INTEGER
    )
    """,
    "CREATE SEQUENCE IF NOT EXISTS run_id_seq START 1",
]


def _migrate(con) -> None:
    """Upgrade tables created by older versions.

    The awards table gained a ``snapshot_week`` column (one snapshot per report
    week instead of one shared snapshot). Old snapshot rows have no meaningful
    snapshot_week, so the table is rebuilt and re-fetched on the next run.
    """
    cols = {r[1] for r in con.execute("PRAGMA table_info('awards')").fetchall()}
    if cols and "snapshot_week" not in cols:
        con.execute("DROP TABLE awards")
        for stmt in SCHEMA:
            if "CREATE TABLE IF NOT EXISTS awards" in stmt:
                con.execute(stmt)


def connect(db_path: Path) -> duckdb.DuckDBPyConnection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    for stmt in SCHEMA:
        con.execute(stmt)
    _migrate(con)
    return con


def _insert_or_replace(con, table: str, columns: list[str], rows: list[dict]) -> int:
    col_list = ", ".join(columns)
    placeholders = ", ".join(f"${c}" for c in columns)
    stmt = f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})"
    for row in rows:
        con.execute(stmt, {c: row.get(c) for c in columns})
    return len(rows)


def upsert_transactions(con, rows: list[dict]) -> int:
    """Plain upsert; used by tests. Re-fetches should use
    ``replace_week_transactions`` so stale rows are reconciled away."""
    if not rows:
        return 0
    return _insert_or_replace(con, "transactions", TX_COLUMNS, rows)


def upsert_awards(con, rows: list[dict]) -> int:
    if not rows:
        return 0
    return _insert_or_replace(con, "awards", AWARD_COLUMNS, rows)


def _atomic(con, batch) -> None:
    """Run ``batch()`` inside one transaction; any row failure rolls back
    everything so the database never holds a half-written batch."""
    con.execute("BEGIN TRANSACTION")
    try:
        batch()
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def replace_week_transactions(con, week_label: str, rows: list[dict],
                              reconcile: bool = True) -> int:
    """Atomically store one week's transactions.

    ``reconcile`` is only set when the fetch completed AND the row count
    matched the API's own count endpoint: then rows the source no longer
    returns (corrected, rescinded or reclassified) are deleted, and an empty
    result correctly clears the week. A partial/short fetch upserts only, so a
    truncated response can never delete good rows.
    """
    for r in rows:
        if r.get("week_label") != week_label:
            raise ValueError(f"row for {r.get('week_label')} passed to {week_label}")
    keys = [r["tx_key"] for r in rows]

    def batch():
        if reconcile:
            if keys:
                con.execute(
                    "DELETE FROM transactions WHERE week_label = $wk "
                    "AND tx_key NOT IN (SELECT unnest($keys))",
                    {"wk": week_label, "keys": keys})
            else:
                con.execute("DELETE FROM transactions WHERE week_label = $wk",
                            {"wk": week_label})
        if rows:
            _insert_or_replace(con, "transactions", TX_COLUMNS, rows)

    _atomic(con, batch)
    return len(rows)


def replace_snapshot_awards(con, snapshot_week: str, rows: list[dict],
                            reconcile: bool = True) -> int:
    """Atomically store one snapshot week's award list.

    Same reconcile rule as ``replace_week_transactions``: on a complete,
    count-verified fetch, awards the source no longer returns inside this
    snapshot's market/lookback window are removed so stale amounts and end
    dates cannot leak into the expiring list.
    """
    for r in rows:
        if r.get("snapshot_week") != snapshot_week:
            raise ValueError(
                f"row for snapshot {r.get('snapshot_week')} passed to {snapshot_week}")
    keys = [r["generated_internal_id"] for r in rows]

    def batch():
        if reconcile:
            if keys:
                con.execute(
                    "DELETE FROM awards WHERE snapshot_week = $sw "
                    "AND generated_internal_id NOT IN (SELECT unnest($keys))",
                    {"sw": snapshot_week, "keys": keys})
            else:
                con.execute("DELETE FROM awards WHERE snapshot_week = $sw",
                            {"sw": snapshot_week})
        if rows:
            _insert_or_replace(con, "awards", AWARD_COLUMNS, rows)

    _atomic(con, batch)
    return len(rows)


def record_pull(con, scope: str, fetched_at: str, rows_fetched: int,
                api_total: int | None) -> None:
    """Append one successful fetch to the pull log (see module docstring)."""
    con.execute(
        "INSERT INTO pull_log (scope, fetched_at, rows_fetched, api_total) "
        "VALUES ($s, $t, $r, $a)",
        {"s": scope, "t": fetched_at, "r": rows_fetched, "a": api_total})


def pull_times(con) -> dict:
    """``{scope: latest fetched_at (datetime)}`` across every recorded pull."""
    return {
        r[0]: r[1]
        for r in con.execute(
            "SELECT scope, max(fetched_at) FROM pull_log GROUP BY scope").fetchall()
    }


def record_raw(con, request_hash: str, endpoint: str, payload: dict, fetched_at: str, n_rows: int) -> None:
    con.execute(
        """
        INSERT OR REPLACE INTO raw_requests
        (request_hash, endpoint, payload_json, fetched_at, rows_in_response)
        VALUES ($h, $e, $p, $t, $n)
        """,
        {
            "h": request_hash,
            "e": endpoint,
            "p": json.dumps(payload, sort_keys=True),
            "t": fetched_at,
            "n": n_rows,
        },
    )


def run_start(con, command: str, week_label: str) -> int:
    run_id = con.execute("SELECT nextval('run_id_seq')").fetchone()[0]
    con.execute(
        """
        INSERT INTO runs (run_id, command, week_label, started_at, status)
        VALUES ($id, $cmd, $wk, now(), 'running')
        """,
        {"id": run_id, "cmd": command, "wk": week_label},
    )
    return run_id


def run_finish(con, run_id: int, rows_fetched: int, status: str, error: str | None = None) -> None:
    con.execute(
        """
        UPDATE runs SET finished_at = now(), rows_fetched = $r,
            status = $s, error = $e
        WHERE run_id = $id
        """,
        {"r": rows_fetched, "s": status, "e": error, "id": run_id},
    )
