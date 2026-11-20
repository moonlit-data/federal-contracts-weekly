"""End-to-end pipeline over fixtures: numbers reconcile, report has no external
resources, re-running produces byte-identical results/."""
import filecmp
import json
import re
import shutil
from datetime import date
from pathlib import Path

from fedreport import api, collect, db, quality, report
from fedreport.config import Config

from conftest import FakeClient

WEEK_END = date(2026, 11, 15)


def make_cfg(tmp_path) -> Config:
    return Config(
        naics_codes=["541511", "541512", "541513", "541519", "518210"],
        states=["FL"],
        data_dir=tmp_path / "data",
        reports_dir=tmp_path / "reports",
        results_dir=tmp_path / "results",
        logs_dir=tmp_path / "logs",
        docs_dir=tmp_path / "docs",
        request_pause_seconds=0.0,
    )


def run_pipeline(tmp_path):
    cfg = make_cfg(tmp_path)
    client = FakeClient({
        api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
        api.EP_AWARDS: ["awards_edge.json"],
        api.EP_TRANSACTION_COUNT: ["count_tx.json"],
        api.EP_AWARD_COUNT: ["count_awards.json"],
    })
    con = db.connect(cfg.db_path)
    stats = collect.collect_week(con, client, cfg, WEEK_END)
    collect.collect_award_snapshot(con, client, cfg, WEEK_END, "2026-W46")
    dq = quality.week_checks(con, stats["week_label"], stats["api_total"],
                             stats["rows_fetched"], stats["duplicates_in_response"])
    summary = report.build_report(con, cfg, WEEK_END, dq)
    return cfg, con, stats, dq, summary


def test_pipeline_numbers(tmp_path):
    cfg, con, stats, dq, summary = run_pipeline(tmp_path)
    assert stats["rows_fetched"] == 4
    assert stats["api_total"] == 4
    assert summary["new_actions"] == 4
    assert summary["new_awards"] == 3            # Mod '0' + '00' + page-2 base
    assert summary["modifications"] == 1
    assert summary["net_obligations"] == 1000000.0 - 5000.0 + 250000.0 + 75000.0
    # expiring: LO (2027-05-15) and HI (2027-11-15) inside the window
    assert summary["expiring_contracts"] == 2
    assert summary["expiring_value"] == 500000.0 + 900000.0
    # data quality planted problems are all found
    assert dq["negative_rows"] == 1
    assert dq["missing_recipient"] == 1
    assert dq["missing_naics"] == 1
    assert dq["count_matches"] is True
    for name in ("report.html", "report.xlsx", "report.md"):
        assert (tmp_path / "reports" / summary["week"] / name).exists()
    for name in ("summary.json", "weekly_trends.csv", "top_recipients.csv",
                 "expiring_contracts.csv", "new_awards_latest.csv"):
        assert (cfg.results_dir / name).exists()
    assert (cfg.reports_dir / "latest" / "report.html").exists()
    assert (cfg.docs_dir / "index.html").exists()


def test_html_has_no_external_resources(tmp_path):
    cfg, *_ = run_pipeline(tmp_path)
    html = (tmp_path / "reports" / "2026-W46" / "report.html").read_text()
    external = re.findall(
        r'(?:src|href)\s*=\s*"(?!data:)[^"]+"|url\(\s*["\']?(?!data:)[^)]+\)', html)
    assert external == [], f"external resources found: {external}"
    assert 'data:image/png;base64' in html
    assert "max-width:680px" in html


def test_results_byte_identical(tmp_path):
    _, con1, *_ = run_pipeline(tmp_path / "a")
    cfg2, con2, *_ = run_pipeline(tmp_path / "b")
    for name in ("summary.json", "weekly_trends.csv", "top_recipients.csv",
                 "expiring_contracts.csv", "new_awards_latest.csv"):
        assert (tmp_path / "a" / "results" / name).read_bytes() == \
               (tmp_path / "b" / "results" / name).read_bytes(), name


def test_rerun_changes_nothing(tmp_path):
    cfg, con, *_ = run_pipeline(tmp_path)
    stats = collect.collect_week(con, FakeClient({
        api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"],
        api.EP_TRANSACTION_COUNT: ["count_tx.json"],
    }), cfg, WEEK_END)
    assert stats["rows_fetched"] == 4
    n = con.execute("SELECT count(*) FROM transactions").fetchone()[0]
    assert n == 4                                # upsert, not append


def test_incomplete_week_flagging(tmp_path):
    # fixtures fetched 2026-11-16, one day after the week ended -> incomplete
    cfg, con, stats, dq, summary = run_pipeline(tmp_path)
    assert report.is_incomplete(date(2026, 11, 15), date(2026, 11, 16), 21)
    assert not report.is_incomplete(date(2026, 11, 15), date(2026, 12, 6), 21)
    assert summary["data_quality"]["week_incomplete"] is True
    assert summary["incomplete_weeks"] == ["2026-W46"]
    import csv as _csv
    rows = list(_csv.DictReader(open(cfg.results_dir / "weekly_trends.csv")))
    assert rows[-1]["status"] == "still being reported"
    html = (tmp_path / "reports" / "2026-W46" / "report.html").read_text()
    assert "still being reported" in html


def test_money_uses_real_minus_sign():
    assert report.money(-472) == "$\u2212472"
    assert report.money(-1234567) == "$\u22121,234,567"
    assert report.money_m(-2500000) == "\u2212$2.5M"
