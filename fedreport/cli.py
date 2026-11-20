"""Command line interface.

    python -m fedreport run --week-ending 2026-11-15 [--config config.yml]
    python -m fedreport backfill --weeks 12
    python -m fedreport latest

Exit codes: 0 ok, 1 usage/config error, 2 data/API failure (schedulers alert on
non-zero).
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
from datetime import date, timedelta
from pathlib import Path

from . import api, collect, db, emailer, quality, report
from .config import load_config
from .week import most_recent_complete_week, week_end_for, week_label

log = logging.getLogger("fedreport")

EXIT_OK = 0
EXIT_CONFIG = 1
EXIT_API = 2


def _setup_logging(logs_dir: Path) -> None:
    logs_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        logs_dir / "fedreport.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    root.addHandler(logging.StreamHandler(sys.stderr))


def _client(cfg, no_cache: bool) -> api.Client:
    return api.Client(
        cache_dir=cfg.raw_dir,
        pause_seconds=cfg.request_pause_seconds,
        max_retries=cfg.max_retries,
        timeout_seconds=cfg.timeout_seconds,
        use_cache=cfg.cache_enabled and not no_cache,
    )


def _run_one(con, cfg, client, week_end: date, fetch_awards: bool, command: str) -> dict:
    run_id = db.run_start(con, command, week_label(week_end))
    rows_fetched = 0
    try:
        stats = collect.collect_week(con, client, cfg, week_end)
        rows_fetched += stats["rows_fetched"]
        if fetch_awards:
            a_stats = collect.collect_award_snapshot(
                con, client, cfg, week_end, week_label(week_end))
            rows_fetched += a_stats["rows_fetched"]
            award_dq = quality.award_checks(a_stats["api_total"], a_stats["rows_fetched"])
            if not award_dq["count_matches"]:
                # a short award fetch makes the whole expiring list wrong;
                # refuse to publish a report built on it
                raise api.ApiError(
                    f"award snapshot for {week_label(week_end)} returned "
                    f"{a_stats['rows_fetched']} rows but the API counts "
                    f"{a_stats['api_total']} - not generating a report")
        else:
            award_dq = None
        dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                                 stats["rows_fetched"], stats["duplicates_in_response"])
        if award_dq is not None:
            dq["award_rows_fetched"] = award_dq["rows_fetched"]
            dq["award_api_total"] = award_dq["api_total"]
        summary = report.build_report(con, cfg, stats["week_end"], dq)
        db.run_finish(con, run_id, rows_fetched, "ok")
        return summary
    except api.ApiError as exc:
        db.run_finish(con, run_id, rows_fetched, "error", str(exc)[:500])
        print(f"ERROR: USAspending API failure — {exc}", file=sys.stderr)
        raise


def _maybe_email(cfg, summary: dict, send: bool) -> None:
    if not (send or cfg.email_enabled):
        return
    out_dir = Path(summary["report_dir"])
    emailer.send_report(out_dir / "report.html", out_dir / "report.xlsx", summary["week"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fedreport", description=__doc__)
    parser.add_argument("--config", default="config.yml")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="fetch and report the ISO week containing --week-ending")
    p_run.add_argument("--week-ending", required=True, help="any date; its ISO week (Mon-Sun) is reported")
    p_run.add_argument("--refresh", action="store_true", help="ignore the raw-response cache")
    p_run.add_argument("--email", action="store_true", help="send the report via SMTP (env vars required)")

    p_back = sub.add_parser("backfill", help="fetch and report the last N complete weeks")
    p_back.add_argument("--weeks", type=int, required=True)
    p_back.add_argument("--refresh", action="store_true")
    p_back.add_argument("--email", action="store_true")

    p_latest = sub.add_parser("latest", help="fetch and report the most recent complete week")
    p_latest.add_argument("--refresh", action="store_true")
    p_latest.add_argument("--email", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "backfill" and args.weeks < 1:
        print("ERROR: --weeks must be at least 1", file=sys.stderr)
        return EXIT_CONFIG
    try:
        cfg = load_config(args.config)
    except Exception as exc:
        print(f"ERROR: cannot load config: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    _setup_logging(cfg.logs_dir)
    con = db.connect(cfg.db_path)
    client = _client(cfg, getattr(args, "refresh", False))

    today = date.today()
    try:
        if args.command == "run":
            week_end = week_end_for(date.fromisoformat(args.week_ending))
            summary = _run_one(con, cfg, client, week_end, fetch_awards=True, command="run")
            _maybe_email(cfg, summary, args.email)
            print(f"Report for {summary['week']} written to {summary['report_dir']}")
        elif args.command == "latest":
            week_end = most_recent_complete_week(today)
            summary = _run_one(con, cfg, client, week_end, fetch_awards=True, command="latest")
            _maybe_email(cfg, summary, args.email)
            print(f"Report for {summary['week']} written to {summary['report_dir']}")
        elif args.command == "backfill":
            newest = most_recent_complete_week(today)
            ends = [newest - timedelta(weeks=i) for i in range(args.weeks - 1, -1, -1)]
            # each week gets its OWN award snapshot (lookback window anchored
            # at that week), so an older week's expiring list is built on the
            # same window a standalone run of that week would use
            summary = None
            for i, end in enumerate(ends):
                last = i == len(ends) - 1
                try:
                    summary = _run_one(con, cfg, client, end,
                                       fetch_awards=True, command="backfill")
                except api.ApiError:
                    return EXIT_API
                if last:
                    _maybe_email(cfg, summary, args.email)
            print(f"Backfilled {len(ends)} weeks; latest report in {summary['report_dir']}")
    except api.ApiError:
        return EXIT_API
    return EXIT_OK
