"""Regression tests for the C-review findings — one per fixed item."""
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from fedreport import api, charts, cli, collect, db, emailer, quality, report
from fedreport.api import ApiError, ApiStatusError, Client
from fedreport.config import load_config
from fedreport.week import week_label

from conftest import FakeClient, load_fixture

WEEK_END = date(2026, 11, 15)
WK = "2026-W46"


def make_cfg(tmp_path, **kw):
    from fedreport.config import Config
    base = dict(
        naics_codes=["541511", "541512", "541513", "541519", "518210"],
        states=["FL"],
        data_dir=tmp_path / "data",
        reports_dir=tmp_path / "reports",
        results_dir=tmp_path / "results",
        logs_dir=tmp_path / "logs",
        docs_dir=tmp_path / "docs",
        request_pause_seconds=0.0,
    )
    base.update(kw)
    return Config(**base)


def tx_routes(extra=None):
    routes = {
        api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
        api.EP_AWARDS: ["awards_edge.json"],
        api.EP_TRANSACTION_COUNT: ["count_tx.json"],
        api.EP_AWARD_COUNT: ["count_awards.json"],
    }
    routes.update(extra or {})
    return routes


def tx_client(payload_rows, fetched="2026-11-16T12:00:00+00:00", count=None):
    """FakeClient serving one transaction page with the given rows."""
    return FakeClient({
        api.EP_TRANSACTIONS: [
            {"fetched_at": fetched,
             "payload": {"results": payload_rows,
                         "page_metadata": {"page": 1, "hasNext": False}}}],
        api.EP_TRANSACTION_COUNT: [
            {"fetched_at": fetched,
             "payload": {"results": {"contracts": len(payload_rows)
                                     if count is None else count}}}],
    })


def _tx_raw(**kw):
    base = {
        "internal_id": 1, "generated_internal_id": "CONT_AWD_A_1_-NONE-_-NONE-",
        "Award ID": "A", "Mod": "0", "Action Date": "2026-11-10",
        "Issued Date": "2026-11-10", "Transaction Amount": 100.0,
        "Recipient Name": "ACME INC", "Recipient UEI": "UEI1",
        "Awarding Agency": "Department of Energy", "naics_code": "541511",
    }
    base.update(kw)
    return base


# -- high: mutable tx_key made corrected amounts double-count ---------------

def test_corrected_amount_updates_in_place(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    raw = [_tx_raw(internal_id=i, generated_internal_id=f"G{i}",
                  **{"Transaction Amount": v})
           for i, v in enumerate([100.0, 200.0, 300.0], 1)]
    collect.collect_week(con, tx_client(raw), cfg, WEEK_END)
    # source corrects tx 1 from 100 to 80 and re-fetches
    raw2 = [dict(r) for r in raw]
    raw2[0]["Transaction Amount"] = 80.0
    collect.collect_week(con, tx_client(raw2, count=3), cfg, WEEK_END)
    n = con.execute("SELECT count(*) FROM transactions WHERE week_label=$w",
                    {"w": WK}).fetchone()[0]
    total = con.execute("SELECT sum(amount) FROM transactions WHERE week_label=$w",
                        {"w": WK}).fetchone()[0]
    assert n == 3                       # no new key for the corrected row
    assert float(total) == 80.0 + 200.0 + 300.0   # not 180 double-counted


def test_reconcile_deletes_stale_and_cleared_rows(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    raw = [_tx_raw(internal_id=i, generated_internal_id=f"G{i}")
           for i in range(1, 4)]
    collect.collect_week(con, tx_client(raw, count=3), cfg, WEEK_END)
    # source drops one row (rescinded) on re-fetch
    collect.collect_week(con, tx_client(raw[:2], count=2), cfg, WEEK_END)
    assert con.execute(
        "SELECT count(*) FROM transactions WHERE week_label=$w",
        {"w": WK}).fetchone()[0] == 2
    # and a legitimate zero-row fetch clears the week
    collect.collect_week(con, tx_client([], count=0), cfg, WEEK_END)
    assert con.execute(
        "SELECT count(*) FROM transactions WHERE week_label=$w",
        {"w": WK}).fetchone()[0] == 0
    # but the pull is still recorded - a zero-row week is a fetched week
    assert con.execute(
        "SELECT count(*) FROM pull_log WHERE scope='tx:2026-W46'").fetchone()[0] >= 3


# -- high: SMTP without a verifying SSL context ------------------------------

def test_smtp_uses_verifying_ssl_context(tmp_path, monkeypatch):
    html = tmp_path / "report.html"
    xlsx = tmp_path / "report.xlsx"
    html.write_text("<html></html>")
    xlsx.write_bytes(b"x")
    for k, v in {
        "FEDREPORT_SMTP_HOST": "smtp.example.com",
        "FEDREPORT_SMTP_PORT": "587",
        "FEDREPORT_SMTP_USER": "u",
        "FEDREPORT_SMTP_PASS": "p",
        "FEDREPORT_EMAIL_FROM": "a@b.c",
        "FEDREPORT_EMAIL_TO": "d@e.f",
    }.items():
        monkeypatch.setenv(k, v)

    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=None, context=None):
            captured["ctor_context"] = context

        def starttls(self, context=None):
            captured["starttls_context"] = context

        def login(self, u, p):
            pass

        def send_message(self, m):
            pass

        def quit(self):
            pass

    import smtplib
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    assert emailer.send_report(html, xlsx, "2026-W46") is True
    ctx = captured["starttls_context"]
    assert ctx is not None
    assert ctx.check_hostname is True
    import ssl
    assert ctx.verify_mode == ssl.CERT_REQUIRED


# -- high: agency include/exclude not applied to all aggregates --------------

def test_agency_filter_applies_to_all_aggregates(tmp_path):
    cfg = make_cfg(tmp_path, agencies_exclude=["Department of Defense"])
    con = db.connect(cfg.db_path)
    dod = _tx_raw(internal_id=1, generated_internal_id="GD",
                  **{"Awarding Agency": "Department of Defense",
                     "Transaction Amount": 999.0})
    va = _tx_raw(internal_id=2, generated_internal_id="GV",
                 **{"Awarding Agency": "Department of Veterans Affairs",
                    "Recipient Name": "GOOD INC", "Recipient UEI": "UEIG",
                    "Transaction Amount": 500.0})
    collect.collect_week(con, tx_client([dod, va], count=2), cfg, WEEK_END)
    ctx = report.query_week(con, cfg, WEEK_END)
    assert sum(r["actions"] for r in ctx["week_totals"]) == 1
    assert all(r["awarding_agency"] != "Department of Defense"
               for r in ctx["trend_agency"])
    assert sum(float(r["amount"]) for r in ctx["trend_naics"]) == 500.0
    assert len(ctx["top_recipients"]) == 1
    assert ctx["top_recipients"][0]["recipient_uei"] == "UEIG"
    assert len(ctx["actions"]) == 1


# -- high: a global fetched_at must not freshen a stale week ------------------

def test_week_status_uses_own_pull_time(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    older = WEEK_END - timedelta(weeks=1)           # 2026-W45
    # W45 pulled long after it ended; W46 pulled the day after it ended
    db.record_pull(con, "tx:2026-W45", "2026-12-01T00:00:00", 5, 5)
    db.record_pull(con, "tx:2026-W46", "2026-11-16T00:00:00", 4, 4)
    db.record_pull(con, "awards:2026-W46", "2026-11-16T00:00:10", 2, 2)
    dq = {"rows_fetched": 0, "api_total": 0, "distinct_ids": 0, "stored": 0,
          "missing_recipient": 0, "missing_naics": 0, "negative_rows": 0,
          "negative_amount": 0, "new_awards": 0, "modifications": 0,
          "duplicates_in_response": 0}
    summary = report.build_report(con, cfg, WEEK_END, dq)
    ctx_status = summary["data_quality"]
    assert ctx_status["tx_pulled"] == "2026-11-16"
    assert ctx_status["awards_pulled"] == "2026-11-16"
    import csv as _csv
    rows = {r["week"]: r["status"]
            for r in _csv.DictReader(open(cfg.results_dir / "weekly_trends.csv"))}
    assert rows["2026-W45"] == report.STATUS_PAST          # judged by own pull
    assert rows["2026-W46"] == report.STATUS_REPORTING
    assert rows["2026-W44"] == report.STATUS_UNFETCHED     # never pulled


# -- medium: cache pages must commit as one batch -----------------------------

def test_cache_batch_commits_all_or_nothing(tmp_path):
    cache = tmp_path / "raw"
    ok_page = {"results": [{"a": 1}],
               "page_metadata": {"page": 1, "hasNext": False}}

    class Flaky(Client):
        def __init__(self, outcomes, **kw):
            super().__init__(**kw)
            self.outcomes = list(outcomes)

        def _send(self, endpoint, payload):
            out = self.outcomes.pop(0)
            if isinstance(out, Exception):
                raise out
            return out

    c = Flaky([ok_page], cache_dir=cache, sleeper=lambda s: None)
    with c.cache_batch():
        rows, _, _ = api.fetch_transactions(c, {}, ["Action Date"])
    committed = sorted(p.name for p in cache.glob("*.json"))
    assert len(committed) == 1

    # a refresh that fails mid-fetch must not touch the committed batch
    c2 = Flaky([ApiStatusError(500, "x")] * 3, cache_dir=cache,
               use_cache=False, max_retries=3, sleeper=lambda s: None)
    with pytest.raises(ApiError):
        with c2.cache_batch():
            api.fetch_transactions(c2, {}, ["Action Date"])
    assert sorted(p.name for p in cache.glob("*.json")) == committed
    assert list(cache.glob("*.staging")) == []


# -- medium: stacked chart negatives overlap ----------------------------------

def test_stack_offsets_split_positive_and_negative():
    bottoms = charts.stack_offsets({
        "A": [5.0, -3.0],
        "B": [4.0, -2.0],
        "C": [1.0, 1.0],
    })
    # week 1: positives stack up 5,9,10
    assert bottoms["A"][0] == 0.0
    assert bottoms["B"][0] == 5.0
    assert bottoms["C"][0] == 9.0
    # week 2: negatives stack DOWN from zero, never covering positives
    assert bottoms["A"][1] == 0.0
    assert bottoms["B"][1] == -3.0
    assert bottoms["C"][1] == 0.0


# -- medium: expiring chart clipped negatives ---------------------------------

def test_expiring_bounds_include_negative_bars():
    lo, hi = charts._bounds([10.0, -20.0, 5.0])
    assert lo <= -20.0 * 1.10
    assert hi >= 10.0 * 1.10
    lo2, hi2 = charts._bounds([-5.0, -10.0])
    assert hi2 > 0 and lo2 <= -10.0 * 1.10     # all-negative doesn't flip axis


# -- medium: award snapshot accumulates stale rows / per-week scoping ---------

def _award_raw(gid, end="2027-06-01", amount=1.0):
    return {"generated_internal_id": gid, "Award ID": gid, "End Date": end,
            "Start Date": "2024-01-01", "Award Amount": amount,
            "Recipient Name": "X", "Awarding Agency": "A",
            "Contract Award Type": "DELIVERY ORDER", "naics_code": "541511"}


def award_client(rows, count=None, fetched="2026-11-16T00:00:00+00:00"):
    return FakeClient({
        api.EP_AWARDS: [
            {"fetched_at": fetched,
             "payload": {"results": rows,
                         "page_metadata": {"page": 1, "hasNext": False}}}],
        api.EP_AWARD_COUNT: [
            {"fetched_at": fetched,
             "payload": {"results": {"contracts": len(rows)
                                     if count is None else count}}}],
    })


def test_award_snapshot_reconciles_and_scopes_per_week(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    w45 = WEEK_END - timedelta(weeks=1)
    collect.collect_award_snapshot(
        con, award_client([_award_raw("G1"), _award_raw("G2")]),
        cfg, w45, "2026-W45")
    collect.collect_award_snapshot(
        con, award_client([_award_raw("G1"), _award_raw("G3")]),
        cfg, WEEK_END, "2026-W46")
    # each snapshot keeps its own membership
    got = {w: {r[0] for r in con.execute(
        "SELECT generated_internal_id FROM awards WHERE snapshot_week=$w",
        {"w": w}).fetchall()} for w in ("2026-W45", "2026-W46")}
    assert got["2026-W45"] == {"G1", "G2"}
    assert got["2026-W46"] == {"G1", "G3"}
    # re-pulling W46 with G3 removed reconciles it away
    collect.collect_award_snapshot(
        con, award_client([_award_raw("G1")]), cfg, WEEK_END, "2026-W46")
    got2 = {r[0] for r in con.execute(
        "SELECT generated_internal_id FROM awards WHERE snapshot_week='2026-W46'").fetchall()}
    assert got2 == {"G1"}
    assert got["2026-W45"] == {"G1", "G2"}   # sibling snapshot untouched


# -- medium: award count mismatch must stop the report ------------------------

def test_award_count_mismatch_aborts(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    client = FakeClient({
        api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
        api.EP_AWARDS: ["awards_edge.json"],
        api.EP_TRANSACTION_COUNT: ["count_tx.json"],
        api.EP_AWARD_COUNT: [
            {"fetched_at": "t", "payload": {"results": {"contracts": 999}}}],
    })
    with pytest.raises(api.ApiError):
        cli._run_one(con, cfg, client, WEEK_END, fetch_awards=True,
                     command="run")
    assert not (cfg.reports_dir / WK / "report.html").exists()


# -- medium: config dir defaults took the key name ----------------------------

def test_config_missing_dirs_use_dataclass_defaults(tmp_path):
    cfg_file = tmp_path / "config.yml"
    cfg_file.write_text(
        "naics_codes: ['541511']\nstates: ['FL']\n", encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.results_dir == tmp_path / "results"
    assert cfg.reports_dir == tmp_path / "reports"


# -- medium: batch writes need a transaction ----------------------------------

def test_upsert_rolls_back_entire_batch_on_bad_row(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    good = collect.tx_row(_tx_raw(), WK, WEEK_END, "t")
    bad = dict(good, tx_key="zzz", amount="not a number")
    with pytest.raises(Exception):
        db.replace_week_transactions(con, WK, [good, bad])
    assert con.execute(
        "SELECT count(*) FROM transactions").fetchone()[0] == 0


# -- medium: zero-transaction week must appear in the calendar ----------------

def test_zero_and_unfetched_weeks_in_calendar(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    # W46 with rows; W45 fetched but zero rows
    stats = collect.collect_week(
        con, FakeClient({
            api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
            api.EP_TRANSACTION_COUNT: ["count_tx.json"]}), cfg, WEEK_END)
    collect.collect_week(con, tx_client([], count=0), cfg, WEEK_END - timedelta(weeks=1))
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    summary = report.build_report(con, cfg, WEEK_END, dq)
    import csv as _csv
    rows = {r["week"]: r for r in _csv.DictReader(
        open(cfg.results_dir / "weekly_trends.csv"))}
    assert len(rows) == 12                     # full calendar, no gaps
    assert rows["2026-W45"]["actions"] == "0"  # fetched, zero rows, present
    assert rows["2026-W45"]["status"] == report.STATUS_REPORTING
    assert rows["2026-W44"]["status"] == report.STATUS_UNFETCHED


# -- medium: empty trend window must not crash on max() ------------------------

def test_empty_trend_window_still_reports(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    collect.collect_award_snapshot(
        con, award_client([_award_raw("G1")]), cfg, WEEK_END, WK)
    dq = {"rows_fetched": 0, "api_total": 0, "distinct_ids": 0, "stored": 0,
          "missing_recipient": 0, "missing_naics": 0, "negative_rows": 0,
          "negative_amount": 0, "new_awards": 0, "modifications": 0,
          "duplicates_in_response": 0}
    summary = report.build_report(con, cfg, WEEK_END, dq)
    assert summary["new_actions"] == 0
    assert summary["peak_week"] is None
    assert (cfg.reports_dir / WK / "report.html").exists()


# -- medium: no complete week -> peak is null, not a fallback ------------------

def test_peak_null_when_no_week_past_threshold(tmp_path):
    cfg = make_cfg(tmp_path, incomplete_days=10000)
    con = db.connect(cfg.db_path)
    stats = collect.collect_week(
        con, FakeClient({
            api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
            api.EP_TRANSACTION_COUNT: ["count_tx.json"]}), cfg, WEEK_END)
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    summary = report.build_report(con, cfg, WEEK_END, dq)
    assert summary["peak_week"] is None
    assert summary["peak_week_net_obligations"] is None
    assert summary["weeks_past_threshold"] == 0


# -- medium: duplicate metrics must agree across outputs -----------------------

def test_duplicates_reported_consistently(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    raw = [_tx_raw(internal_id=1, generated_internal_id="G1")]
    dup = dict(raw[0])                         # identical row, same key
    stats = collect.collect_week(
        con, tx_client(raw + [dup], count=2), cfg, WEEK_END)
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    summary = report.build_report(con, cfg, WEEK_END, dq)
    assert stats["duplicates_in_response"] == 1
    assert summary["data_quality"]["duplicates_in_response"] == 1
    html = (cfg.reports_dir / WK / "report.html").read_text()
    assert "Duplicate rows in API response" in html


# -- medium: html escape + formula injection -----------------------------------

def test_html_escapes_api_text(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    evil = _tx_raw(**{"Recipient Name": "ACME <em>CO</em> INC",
                      "Recipient UEI": "U1"})
    stats = collect.collect_week(con, tx_client([evil], count=1), cfg, WEEK_END)
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    report.build_report(con, cfg, WEEK_END, dq)
    html = (cfg.reports_dir / WK / "report.html").read_text()
    assert "<em>Co</em>" not in html
    assert "&lt;em&gt;" in html


def test_xlsx_and_csv_formula_guard(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    evil = _tx_raw(**{"Recipient Name": "=HYPERLINK(\"http://x\")",
                      "Recipient UEI": "U1"})
    stats = collect.collect_week(con, tx_client([evil], count=1), cfg, WEEK_END)
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    report.build_report(con, cfg, WEEK_END, dq)
    import openpyxl
    wb = openpyxl.load_workbook(cfg.reports_dir / WK / "report.xlsx")
    cell = wb["New awards"].cell(row=2, column=2)
    assert cell.data_type == "s"               # stored as string, not formula
    csv_text = (cfg.results_dir / "new_awards_latest.csv").read_text()
    assert "'=HYPERLINK" in csv_text


# -- medium: no 'fully reported' claim anywhere --------------------------------

def test_no_fully_reported_claims(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    stats = collect.collect_week(
        con, FakeClient({
            api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
            api.EP_TRANSACTION_COUNT: ["count_tx.json"]}), cfg, WEEK_END)
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    report.build_report(con, cfg, WEEK_END, dq)
    for p in [cfg.reports_dir / WK / "report.html",
              cfg.reports_dir / WK / "report.md",
              cfg.results_dir / "weekly_trends.csv",
              cfg.results_dir / "summary.json"]:
        assert "fully reported" not in p.read_text().lower()


# -- medium: top recipients grouped by UEI, not name ---------------------------

def test_top_recipients_grouped_by_uei(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)
    a = _tx_raw(internal_id=1, generated_internal_id="GA",
                **{"Recipient Name": "SAME NAME LLC", "Recipient UEI": "UEIA",
                   "Transaction Amount": 100.0})
    b = _tx_raw(internal_id=2, generated_internal_id="GB",
                **{"Recipient Name": "SAME NAME LLC", "Recipient UEI": "UEIB",
                   "Transaction Amount": 50.0})
    nou = _tx_raw(internal_id=3, generated_internal_id="GC",
                  **{"Recipient Name": "OTHER INC", "Recipient UEI": None,
                     "Transaction Amount": 10.0})
    collect.collect_week(con, tx_client([a, b, nou], count=3), cfg, WEEK_END)
    ctx = report.query_week(con, cfg, WEEK_END)
    ueis = [r["recipient_uei"] for r in ctx["top_recipients"]]
    assert ueis == ["UEIA", "UEIB", None]      # same name never merges
    names = [report._recipient_display(r) for r in ctx["top_recipients"]]
    assert names[2] == "(no recipient UEI)"    # unidentifiable rows labelled


# -- low: backfill --weeks 0 must fail before any collection -------------------

def test_backfill_weeks_zero_rejected(tmp_path, capsys):
    rc = cli.main(["--config", str(tmp_path / "c.yml"), "backfill", "--weeks", "0"])
    assert rc == cli.EXIT_CONFIG
    assert "weeks" in capsys.readouterr().err.lower()


# -- medium: same-db rerun produces byte-identical results ---------------------

def test_rerun_same_db_byte_identical(tmp_path):
    cfg = make_cfg(tmp_path)
    con = db.connect(cfg.db_path)

    def full_run():
        client = FakeClient(tx_routes())
        stats = collect.collect_week(con, client, cfg, WEEK_END)
        collect.collect_award_snapshot(con, client, cfg, WEEK_END, WK)
        dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                                 stats["rows_fetched"], stats["duplicates_in_response"])
        return report.build_report(con, cfg, WEEK_END, dq)

    full_run()
    names = ("summary.json", "weekly_trends.csv", "top_recipients.csv",
             "expiring_contracts.csv", "new_awards_latest.csv", "audit.json")
    before = {n: (cfg.results_dir / n).read_bytes() for n in names}
    tx_before = con.execute(
        "SELECT * FROM transactions ORDER BY tx_key").fetchall()
    full_run()
    for n in names:
        assert (cfg.results_dir / n).read_bytes() == before[n], n
    assert con.execute(
        "SELECT * FROM transactions ORDER BY tx_key").fetchall() == tx_before
