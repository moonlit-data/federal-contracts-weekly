"""Business rules: new-vs-mod, vehicle parsing, upsert idempotency,
expiring-contract window edges, agency include/exclude."""
from datetime import date

import pytest

from fedreport import collect, db
from fedreport.collect import parent_piid, tx_row


def _raw(mod, **kw):
    base = {
        "internal_id": 1, "generated_internal_id": "CONT_AWD_A_1_-NONE-_-NONE-",
        "Award ID": "A", "Mod": mod, "Action Date": "2026-11-10",
        "Transaction Amount": 1.0,
    }
    base.update(kw)
    return base


def test_new_award_is_mod_zero():
    assert tx_row(_raw("0"), "w", date(2026, 11, 15), "t")["is_new_award"] is True
    assert tx_row(_raw("00"), "w", date(2026, 11, 15), "t")["is_new_award"] is True
    assert tx_row(_raw("P00003"), "w", date(2026, 11, 15), "t")["is_new_award"] is False
    assert tx_row(_raw("5"), "w", date(2026, 11, 15), "t")["is_new_award"] is False


def test_parent_piid_parses_vehicle():
    assert parent_piid("CONT_AWD_X_1_VEHICLE9_1") == "VEHICLE9"
    assert parent_piid("CONT_AWD_X_1_-NONE-_-NONE-") is None
    assert parent_piid(None) is None


def test_upsert_idempotent(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    row = tx_row(_raw("0"), "2026-W46", date(2026, 11, 15), "2026-11-16T00:00:00+00:00")
    db.upsert_transactions(con, [row])
    db.upsert_transactions(con, [row])          # same row again
    assert con.execute("SELECT count(*) FROM transactions").fetchone()[0] == 1


def test_expire_window_edges(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    for aid, end in [("LO", "2027-05-15"), ("HI", "2027-11-15"),
                     ("EARLY", "2027-05-14"), ("LATE", "2027-11-16")]:
        db.upsert_awards(con, [{
            "generated_internal_id": f"g-{aid}", "snapshot_week": "2026-W46",
            "award_id": aid,
            "recipient": "X", "start_date": "2024-01-01", "end_date": end,
            "award_amount": 1.0, "awarding_agency": "A", "awarding_sub_agency": "a",
            "funding_agency": "F", "contract_award_type": "DELIVERY ORDER",
            "description": "", "naics": "541511", "last_modified": None,
            "fetched_at": "2026-11-16T00:00:00+00:00",
        }])
    # week ending 2026-11-15: window = 2027-05-15 .. 2027-11-15 inclusive
    from fedreport.report import query_week
    from fedreport.config import Config
    cfg = Config(naics_codes=["541511"], states=["FL"],
                 reports_dir=tmp_path / "r", results_dir=tmp_path / "res",
                 data_dir=tmp_path / "d", logs_dir=tmp_path / "l", docs_dir=tmp_path / "doc")
    ctx = query_week(con, cfg, date(2026, 11, 15))
    ids = {r["award_id"] for r in ctx["expiring"]}
    assert ids == {"LO", "HI"}                   # both bounds inclusive


def test_agency_include_exclude(tmp_path):
    from fedreport.config import Config
    from fedreport.report import _agency_filter
    cfg = Config(naics_codes=["x"], states=["FL"],
                 agencies_exclude=["Department of Defense"])
    rows = [{"awarding_agency": "Department of Defense"},
            {"awarding_agency": "Department of Energy"}]
    assert _agency_filter(cfg, rows) == [{"awarding_agency": "Department of Energy"}]
    cfg2 = Config(naics_codes=["x"], states=["FL"],
                  agencies_include=["Department of Energy"])
    assert _agency_filter(cfg2, rows) == [{"awarding_agency": "Department of Energy"}]


def test_disp_name_casing():
    from fedreport.report import disp_name
    assert disp_name("L3HARRIS TECHNOLOGIES, INC.") == "L3Harris Technologies, Inc."
    assert disp_name("QSA-LLC") == "Qsa-LLC"
    assert disp_name(None) == "—"
