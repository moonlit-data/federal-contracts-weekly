"""Build report outputs for one week: report.html / report.xlsx / report.md,
chart PNGs, reports/latest/, docs/index.html and the results/ files every
public number is quoted from.

Determinism: nothing in results/ depends on wall-clock time. ``data_pulled``
comes from the ``fetched_at`` stored with the cached API responses, so running
the pipeline twice on the same data writes byte-identical files.
"""
from __future__ import annotations

import base64
import csv
import html as _html
import json
import logging
import re
import shutil
from datetime import date, timedelta
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import charts, db, quality
from .week import add_months, week_label, week_start_for

log = logging.getLogger("fedreport.report")

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def _sql(name: str) -> str:
    return (SQL_DIR / f"{name}.sql").read_text(encoding="utf-8")


MINUS = "\u2212"   # real minus sign, not a hyphen


def money(x) -> str:
    return f"${x:,.0f}".replace("-", MINUS)


_KEEP_UPPER = {"LLC", "LLP", "LP", "JV", "IT", "US", "USA", "II", "III", "IV"}
_KEEP_LOWER = {"of", "the", "and", "for", "at", "in", "on", "de", "la", "y"}


def _title_word(word: str, first: bool) -> str:
    bare = word.strip(",.;")
    if not bare:
        return word
    if bare.upper() in _KEEP_UPPER:
        return word.replace(bare, bare.upper())
    if any(c.isdigit() for c in bare):
        # 'L3HARRIS' -> 'L3Harris': capitalise the alpha run after each digit run
        parts = re.findall(r"[A-Za-z]+|[0-9]+", bare)
        fixed = "".join(p.capitalize() if p.isalpha() else p for p in parts)
        return word.replace(bare, fixed)
    if not first and bare.lower() in _KEEP_LOWER:
        return word.replace(bare, bare.lower())
    # capitalise each hyphenated part, preserving known suffixes: 'QSA-LLC' -> 'Qsa-LLC'
    parts = [p if p.upper() in _KEEP_UPPER else p.capitalize() for p in bare.split("-")]
    return word.replace(bare, "-".join(parts))


def disp_name(name: str | None) -> str:
    """'L3HARRIS TECHNOLOGIES, INC.' -> 'L3Harris Technologies, Inc.'"""
    if not name:
        return "—"
    words = name.split()
    return " ".join(_title_word(w, i == 0) for i, w in enumerate(words))


def money_m(x) -> str:
    sign = MINUS if x < 0 else ""
    return f"{sign}${abs(x) / 1_000_000:,.1f}M"


def _agency_ok(cfg, agency: str) -> bool:
    """Reference implementation of the include/exclude rule; the SQL files
    apply the same filter to every aggregate (see the ``$inc``/``$exc``
    params in ``query_week``). Kept for tests and for callers filtering rows
    they already fetched."""
    if cfg.agencies_include and agency not in cfg.agencies_include:
        return False
    return agency not in cfg.agencies_exclude


def _agency_filter(cfg, rows: list[dict]) -> list[dict]:
    return [r for r in rows if _agency_ok(cfg, r.get("awarding_agency") or "")]


def query_week(con, cfg, week_end: date) -> dict:
    """All report inputs for the week ending ``week_end``."""
    wk = week_label(week_end)
    trend_start = week_start_for(week_end - timedelta(weeks=cfg.trend_weeks - 1))
    expire_lo = add_months(week_end, cfg.expire_min_months)
    expire_hi = add_months(week_end, cfg.expire_max_months)
    p = {
        "week": wk,
        "week_end": week_end.isoformat(),
        "trend_start": trend_start.isoformat(),
        "expire_lo": expire_lo.isoformat(),
        "expire_hi": expire_hi.isoformat(),
        "top_n": cfg.top_n,
        # agency include/exclude applies to EVERY aggregate and ranking,
        # before truncation - one market definition, one set of numbers
        "has_inc": 1 if cfg.agencies_include else 0,
        "inc": cfg.agencies_include or [""],
        "exc": cfg.agencies_exclude or [""],
    }

    def rows(name):
        sql = _sql(name)
        wanted = set(re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", sql))
        used = {k: v for k, v in p.items() if k in wanted}
        cur = con.execute(sql, used)
        return [dict(zip([c[0] for c in cur.description], r)) for r in cur.fetchall()]

    actions = rows("new_actions")
    trend_agency = rows("trend_agency")
    trend_naics = rows("trend_naics")
    expiring = rows("expiring_contracts")
    top_recipients = rows("top_recipients")
    week_totals = rows("week_totals")
    return {
        "week": wk,
        "week_end": week_end,
        "week_start": week_start_for(week_end),
        "trend_start": trend_start,
        "expire_lo": expire_lo,
        "expire_hi": expire_hi,
        "actions": actions,
        "new_awards": [r for r in actions if r["is_new_award"]],
        "mods": [r for r in actions if not r["is_new_award"]],
        "trend_agency": trend_agency,
        "trend_naics": trend_naics,
        "expiring": expiring,
        "top_recipients": top_recipients,
        "week_totals": week_totals,
    }


STATUS_REPORTING = "still being reported"       # fetched, inside the lag window
STATUS_PAST = "past reporting threshold"        # fetched, older than the lag window
STATUS_UNFETCHED = "not fetched"                # in the trend window, never pulled


def week_calendar(week_end: date, n_weeks: int) -> list[date]:
    """The ``n_weeks`` report weeks ending at ``week_end``, oldest first.
    The trend window is a full calendar: a week with zero actions still
    appears (and still gets a status) instead of silently disappearing."""
    first = week_end - timedelta(weeks=n_weeks - 1)
    return [first + timedelta(weeks=i) for i in range(n_weeks)]


def is_incomplete(week_end: date, pulled: date, days: int) -> bool:
    """A week is still filling up if its own pull happened fewer than ``days``
    after the week ended (federal reporting lag; see docs/data_notes.md).
    This is a time threshold, not a completeness proof."""
    return (pulled - week_end).days < days


def week_status(week_end: date, pulled: date | None, days: int) -> str:
    """Status of one trend week, judged by ITS OWN pull time - a fresh pull
    of one week must not make an unfetched or stale week look current."""
    if pulled is None:
        return STATUS_UNFETCHED
    return STATUS_REPORTING if is_incomplete(week_end, pulled, days) else STATUS_PAST


def _pull_date(v) -> date | None:
    if v is None:
        return None
    if hasattr(v, "date"):
        return v.date()
    return date.fromisoformat(str(v)[:10])


def build_charts(ctx, cfg, img_dir: Path) -> dict[str, dict[str, str]]:
    """Render light+dark PNG charts; returns {name: {'light': path, 'dark': path}}."""
    img_dir.mkdir(parents=True, exist_ok=True)
    labels = [r["week_label"] for r in ctx["week_totals"]]
    hatched = [r["status"] != STATUS_PAST for r in ctx["week_totals"]]
    values_m = [float(r["amount"]) / 1e6 for r in ctx["week_totals"]]
    # peak statements only ever compare weeks past the reporting threshold;
    # with none, there is no peak to claim
    pool = [i for i, r in enumerate(ctx["week_totals"]) if r["status"] == STATUS_PAST]
    out = img_dir / "weekly_obligations"
    if pool:
        peak_i = max(pool, key=lambda i: values_m[i])
        n_span = len(pool)
        span = (f"{n_span} weeks past the {cfg.incomplete_days}-day "
                f"reporting threshold" if any(hatched) else f"{n_span} weeks")
        title = (f"Obligations peaked at {money_m(values_m[peak_i]*1e6)} "
                 f"in {labels[peak_i]} over {span}")
    else:
        title = f"No week past the {cfg.incomplete_days}-day reporting threshold yet"
    charts.weekly_totals_bars(labels, values_m, out, title, incomplete=hatched)

    # stacked by agency: top-5 agencies + Other
    agency_totals: dict[str, float] = {}
    for r in ctx["trend_agency"]:
        agency_totals[r["awarding_agency"]] = agency_totals.get(r["awarding_agency"], 0) + float(r["amount"])
    cats = charts.fold_other(agency_totals)
    by_cat = {c: [0.0] * len(labels) for c in cats}
    idx = {l: i for i, l in enumerate(labels)}
    for r in ctx["trend_agency"]:
        cat = r["awarding_agency"] if r["awarding_agency"] in by_cat else "Other"
        if cat in by_cat:
            by_cat[cat][idx[r["week_label"]]] += float(r["amount"]) / 1e6
    if agency_totals:
        top_agency, top_amt = max(agency_totals.items(), key=lambda kv: kv[1])
        pct = top_amt / sum(agency_totals.values()) * 100
        agency_title = f"{top_agency} drove {pct:.0f}% of obligations"
    else:
        agency_title = "No agency obligations in the trailing window"
    out2 = img_dir / "obligations_by_agency"
    charts.stacked_weekly(labels, by_cat, out2, agency_title, incomplete=hatched)

    months: dict[str, list] = {}
    for r in ctx["expiring"]:
        key = r["end_date"].strftime("%Y-%m")
        months.setdefault(key, [0.0, 0])
        months[key][0] += float(r["award_amount"])
        months[key][1] += 1
    mkeys = sorted(months)
    m_amt = [months[k][0] / 1e6 for k in mkeys]
    m_cnt = [months[k][1] for k in mkeys]
    n_exp = sum(m_cnt)
    tot_exp = sum(months[k][0] for k in mkeys)
    exp_title = (f"{n_exp} contracts worth {money_m(tot_exp)} expire within "
                 f"{cfg.expire_min_months}-{cfg.expire_max_months} months"
                 if n_exp else
                 f"No contracts expire within {cfg.expire_min_months}-"
                 f"{cfg.expire_max_months} months")
    out3 = img_dir / "expiring_by_month"
    charts.expiring_by_month(mkeys, m_amt, m_cnt, out3, exp_title)

    names = [disp_name(r["recipient"]) for r in ctx["top_recipients"]]
    vals = [float(r["amount"]) / 1e6 for r in ctx["top_recipients"]]
    rec_title = (f"{names[0]} led the market with {money_m(vals[0]*1e6)} "
                 f"in {cfg.trend_weeks} weeks" if names else
                 "No recipients in the trailing window")
    out4 = img_dir / "top_recipients"
    charts.top_recipients_hbar(names, vals, out4, rec_title)
    return {
        name: {"light": str(Path(str(img_dir / name) + "_light.png")),
               "dark": str(Path(str(img_dir / name) + "_dark.png"))}
        for name in ("weekly_obligations", "obligations_by_agency",
                     "expiring_by_month", "top_recipients")
    }


# ------------------------------------------------------------------ html ----

def _b64(path: str) -> str:
    return base64.b64encode(Path(path).read_bytes()).decode()


def _img(path: str, alt: str) -> str:
    return (f'<img src="data:image/png;base64,{_b64(path)}" alt="{alt}" '
            'style="width:100%;max-width:640px;height:auto;display:block;margin:8px 0;" />')


e = _html.escape


def _recipient_display(r) -> str:
    """Label for a ranked recipient: the name for a real UEI, an explicit
    '(no recipient UEI)' bucket otherwise so unidentifiable rows are never
    ranked as a company."""
    if not r.get("recipient_uei"):
        return "(no recipient UEI)"
    return disp_name(r["recipient"])


def _table(headers: list[str], body_rows: list[list[str]], widths=None) -> str:
    th = "".join(
        f'<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e1e0d9;'
        f'font-size:12px;color:#52514e;{f"width:{w}" if widths else ""}">{h}</th>'
        for h, w in zip(headers, widths or [None] * len(headers)))
    trs = []
    for row in body_rows:
        tds = "".join(
            f'<td style="padding:6px 8px;border-bottom:1px solid #e1e0d9;font-size:13px;'
            f'color:#0b0b0b;vertical-align:top">{e(str(c))}</td>' for c in row)
        trs.append(f"<tr>{tds}</tr>")
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" '
            f'style="width:100%;border-collapse:collapse;margin:8px 0 16px;">'
            f"<thead><tr>{th}</tr></thead><tbody>{''.join(trs)}</tbody></table>")


def _h2(text) -> str:
    return (f'<h2 style="font-size:16px;color:#0b0b0b;margin:22px 0 6px;'
            f'font-family:Arial,Helvetica,sans-serif">{text}</h2>')


def _p(text) -> str:
    return (f'<p style="font-size:13px;color:#0b0b0b;line-height:1.5;margin:6px 0;'
            f'font-family:Arial,Helvetica,sans-serif">{text}</p>')


def render_html(ctx, cfg, chart_paths: dict, dq: dict, data_pulled: str) -> str:
    new_obl = sum(float(r["amount"]) for r in ctx["actions"])
    mods_obl = sum(float(r["amount"]) for r in ctx["mods"])
    exp_total = sum(float(r["award_amount"]) for r in ctx["expiring"])

    parts = []
    parts.append(_p(
        f'<b style="font-size:18px">Federal contracts weekly — {e(ctx["week"])}</b><br/>'
        f'<span style="color:#52514e">Week ending {ctx["week_end"]} · '
        f'{e(", ".join("NAICS " + n for n in cfg.naics_codes))} · '
        f'performed in {e(", ".join(cfg.states))} · data pulled {e(data_pulled)}</span>'))

    parts.append(_h2("New contract actions this week"))
    parts.append(_p(
        f'{len(ctx["new_awards"])} new awards and {len(ctx["mods"])} modifications, '
        f'{money(new_obl)} in net obligations '
        f'({money(mods_obl)} from modifications).'))
    if ctx["new_awards"]:
        parts.append(_table(
            ["Award", "Recipient", "Agency", "NAICS", "Vehicle", "Amount"],
            [[r["award_id"], disp_name(r["recipient"]),
              r["awarding_sub_agency"] or r["awarding_agency"], r["naics"],
              r["parent_piid"] or r["award_type"], money(float(r["amount"]))]
             for r in ctx["new_awards"][: cfg.top_n]],
            widths=["16%", "26%", "22%", "9%", "15%", "12%"]))
    parts.append(_img(chart_paths["weekly_obligations"]["light"],
                      "Bar chart of weekly contract obligations"))
    parts.append(_img(chart_paths["obligations_by_agency"]["light"],
                      "Stacked bar chart of obligations by agency"))

    parts.append(_h2(f'Contracts expiring in {cfg.expire_min_months}–{cfg.expire_max_months} months'))
    parts.append(_p(
        f'{len(ctx["expiring"])} contracts worth {money(exp_total)} in obligations '
        f'to date (not ceilings) end between {ctx["expire_lo"]} and '
        f'{ctx["expire_hi"]} — recompete leads, ranked by value.'))
    if ctx["expiring"]:
        big = max(ctx["expiring"], key=lambda r: float(r["award_amount"]))
        if len(ctx["expiring"]) > 1:
            parts.append(_p(
                f'The largest is a {e(str(big["awarding_agency"]))} '
                f'{e(str(big["contract_award_type"]).lower())} '
                f'to {e(disp_name(big["recipient"]))} at {money(float(big["award_amount"]))}; '
                f'without it the pipeline is '
                f'{money(exp_total - float(big["award_amount"]))} across '
                f'{len(ctx["expiring"]) - 1} contracts.'))
    if ctx["expiring"]:
        parts.append(_table(
            ["Award", "Recipient", "Agency", "Ends", "Value"],
            [[r["award_id"], disp_name(r["recipient"]),
              r["awarding_sub_agency"] or r["awarding_agency"],
              str(r["end_date"]), money(float(r["award_amount"]))]
             for r in ctx["expiring"][: cfg.top_n]],
            widths=["18%", "30%", "24%", "12%", "16%"]))
        parts.append(_img(chart_paths["expiring_by_month"]["light"],
                          "Bar chart of expiring contract value by month"))

    parts.append(_h2(f'Trailing {cfg.trend_weeks}-week trend'))
    if ctx["incomplete_weeks"] or ctx["not_fetched_weeks"]:
        notes = []
        if ctx["incomplete_weeks"]:
            notes.append(
                f'{", ".join(sorted(ctx["incomplete_weeks"]))} were pulled '
                f'within {cfg.incomplete_days} days of their week-end and are '
                f'still being reported — totals may still change')
        if ctx["not_fetched_weeks"]:
            notes.append(
                f'{", ".join(sorted(ctx["not_fetched_weeks"]))} were never '
                f'fetched in this database')
        parts.append(_p(
            f'<i>{"; ".join(notes)}. Hatched in the charts and left out of '
            f'peak statements. The threshold is a time mark, not a '
            f'completeness proof.</i>'))
    agency_totals: dict[str, float] = {}
    for r in ctx["trend_agency"]:
        agency_totals[r["awarding_agency"]] = agency_totals.get(r["awarding_agency"], 0) + float(r["amount"])
    top_ag = sorted(agency_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    parts.append(_table(
        ["Agency", "Actions", "Net obligations"],
        [[a, f'{sum(r["actions"] for r in ctx["trend_agency"] if r["awarding_agency"] == a)}', money(v)]
         for a, v in top_ag],
        widths=["52%", "16%", "32%"]))
    naics_totals: dict[str, float] = {}
    for r in ctx["trend_naics"]:
        naics_totals[r["naics"]] = naics_totals.get(r["naics"], 0) + float(r["amount"])
    parts.append(_table(
        ["NAICS", "Actions", "Net obligations"],
        [[n, f'{sum(r["actions"] for r in ctx["trend_naics"] if r["naics"] == n)}', money(v)]
         for n, v in sorted(naics_totals.items(), key=lambda kv: (-kv[1], kv[0]))],
        widths=["52%", "16%", "32%"]))

    parts.append(_h2(f'Top recipients — trailing {cfg.trend_weeks} weeks'))
    if ctx["top_recipients"]:
        parts.append(_img(chart_paths["top_recipients"]["light"],
                          "Bar chart of top recipients"))
        parts.append(_table(
            ["Recipient", "Actions", "Net obligations"],
            [[_recipient_display(r), str(r["actions"]), money(float(r["amount"]))]
             for r in ctx["top_recipients"]],
            widths=["52%", "16%", "32%"]))

    dq_rows = [
        ("Rows fetched vs API count", f'{dq["rows_fetched"]} / {dq["api_total"]}'),
        ("This week's transactions pulled", e(str(dq.get("tx_pulled", "unknown")))),
        ("Award snapshot pulled", e(str(dq.get("awards_pulled", "unknown")))),
        ("Duplicate rows in API response", str(dq.get("duplicates_in_response", 0))),
        ("Missing recipient", str(dq["missing_recipient"])),
        ("Missing NAICS", str(dq["missing_naics"])),
        ("Negative obligations (de-obligations)",
         f'{dq["negative_rows"]} rows, {money(float(dq["negative_amount"]))}'),
        ("This week's data",
         (f'within the {cfg.incomplete_days}-day reporting threshold — totals may still change'
          if ctx["week_incomplete"] else
          f'past the {cfg.incomplete_days}-day reporting threshold — may still be revised')),
        ("New awards / modifications", f'{dq["new_awards"]} / {dq["modifications"]}'),
    ]
    parts.append(_h2("Data quality"))
    parts.append(_table(["Check", "Value"], [[k, v] for k, v in dq_rows],
                        widths=["60%", "40%"]))
    parts.append(
        f'<p style="font-size:11px;color:#52514e;margin-top:18px;'
        f'font-family:Arial,Helvetica,sans-serif">'
        f'Source: USAspending.gov API v2 · generated by fedreport · '
        f'amounts are net obligations (de-obligations negative)<br/>'
        f'Reporting lag cannot be measured from a single pull — the API exposes no '
        f'per-transaction reported/modified timestamp; re-running weekly builds '
        f'that evidence.</p>')

    body = "".join(parts)
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>Federal contracts weekly {ctx["week"]}</title></head>'
        '<body style="margin:0;padding:0;background:#fcfcfb;">'
        '<div style="max-width:680px;margin:0 auto;padding:16px;'
        'font-family:Arial,Helvetica,sans-serif;background:#fcfcfb;">'
        f'{body}</div></body></html>')


# ------------------------------------------------------------------ xlsx ----

def _needs_formula_guard(v) -> bool:
    """A text value a spreadsheet could read as a formula or link.

    '=-5' and other numeric-looking strings are safe; the dangerous leads are
    = + @ tab CR, and '-' followed by a non-digit."""
    if not isinstance(v, str) or not v:
        return False
    c = v[0]
    if c in ("=", "+", "@", "\t", "\r"):
        return True
    return c == "-" and not v[1:2].isdigit()


def _sheet(wb, title, headers, rows_, money_cols=()):
    ws = wb.create_sheet(title)
    bold = Font(bold=True)
    fill = PatternFill("solid", fgColor="EFEFEC")
    for j, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=j, value=h)
        c.font = bold
        c.fill = fill
    for i, row in enumerate(rows_, 2):
        for j, v in enumerate(row, 1):
            c = ws.cell(row=i, column=j, value=v)
            if _needs_formula_guard(v):
                # openpyxl would store a leading '=' as a formula; force a
                # plain string cell so external text can't inject formulas
                c.data_type = "s"
            if j in money_cols:
                c.number_format = '#,##0'
    for j, h in enumerate(headers, 1):
        width = max(len(str(h)) + 2, *(len(str(r[j - 1])) + 2 for r in rows_[:200])) if rows_ else len(str(h)) + 2
        ws.column_dimensions[get_column_letter(j)].width = min(width, 60)
    ws.freeze_panes = "A2"
    return ws


def build_xlsx(ctx, cfg, dq: dict, path: Path) -> None:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    _sheet(wb, "Summary", ["Metric", "Value"], [
        ["Week", ctx["week"]],
        ["Week ending", str(ctx["week_end"])],
        ["This week still being reported", "yes" if ctx["week_incomplete"] else "no"],
        ["Transactions pulled", str(dq.get("tx_pulled", "unknown"))],
        ["Award snapshot pulled", str(dq.get("awards_pulled", "unknown"))],
        ["New actions", len(ctx["actions"])],
        ["New awards", len(ctx["new_awards"])],
        ["Modifications", len(ctx["mods"])],
        ["Net obligations", sum(float(r["amount"]) for r in ctx["actions"])],
        ["Expiring contracts", len(ctx["expiring"])],
        ["Expiring value (obligations to date)", sum(float(r["award_amount"]) for r in ctx["expiring"])],
    ], money_cols=(2,))
    _sheet(wb, "New awards",
           ["Award ID", "Recipient", "Agency", "Sub-agency", "NAICS", "Award type",
            "Vehicle", "Action date", "Amount", "Description"],
           [[r["award_id"], r["recipient"], r["awarding_agency"], r["awarding_sub_agency"],
             r["naics"], r["award_type"], r["parent_piid"], str(r["action_date"]),
             float(r["amount"]), r["description"]] for r in ctx["new_awards"]],
           money_cols=(9,))
    _sheet(wb, "Modifications",
           ["Award ID", "Recipient", "Agency", "Mod", "Action date", "Amount"],
           [[r["award_id"], r["recipient"], r["awarding_sub_agency"] or r["awarding_agency"],
             r["mod"], str(r["action_date"]), float(r["amount"])] for r in ctx["mods"]],
           money_cols=(6,))
    _sheet(wb, "Expiring contracts",
           ["Award ID", "Recipient", "Agency", "Type", "NAICS", "End date", "Value"],
           [[r["award_id"], r["recipient"], r["awarding_sub_agency"] or r["awarding_agency"],
             r["contract_award_type"], r["naics"], str(r["end_date"]),
             float(r["award_amount"])] for r in ctx["expiring"]],
           money_cols=(7,))
    status = lambda wk: ctx["week_status"].get(wk, STATUS_UNFETCHED)
    _sheet(wb, "Trend by agency",
           ["Week", "Status", "Agency", "Actions", "Net obligations"],
           [[r["week_label"], status(r["week_label"]), r["awarding_agency"], r["actions"],
             float(r["amount"])]
            for r in ctx["trend_agency"]], money_cols=(5,))
    _sheet(wb, "Trend by NAICS",
           ["Week", "Status", "NAICS", "Description", "Actions", "Net obligations"],
           [[r["week_label"], status(r["week_label"]), r["naics"], r["naics_desc"],
             r["actions"], float(r["amount"])]
            for r in ctx["trend_naics"]], money_cols=(6,))
    _sheet(wb, "Top recipients",
           ["Recipient", "UEI", "Actions", "Net obligations"],
           [[_recipient_display(r), r["recipient_uei"], r["actions"],
             float(r["amount"])] for r in ctx["top_recipients"]],
           money_cols=(4,))
    _sheet(wb, "Data quality",
           ["Check", "Value"],
           [["Rows fetched vs API count", f'{dq["rows_fetched"]} / {dq["api_total"]}'],
            ["Award rows fetched vs API count",
             f'{dq.get("award_rows_fetched", "n/a")} / {dq.get("award_api_total", "n/a")}'],
            ["Duplicate rows in API response", dq.get("duplicates_in_response", 0)],
            ["Extra rows stored (key collisions)", dq["stored"] - dq["distinct_ids"]],
            ["Missing recipient", dq["missing_recipient"]],
            ["Missing NAICS", dq["missing_naics"]],
            ["Negative rows", dq["negative_rows"]],
            ["Negative amount", float(dq["negative_amount"])],
            ["This week still being reported", "yes" if ctx["week_incomplete"] else "no"],
            ["New awards / modifications", f'{dq["new_awards"]} / {dq["modifications"]}']])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


# -------------------------------------------------------------------- md ----

def render_md(ctx, cfg, dq: dict, data_pulled: str) -> str:
    new_obl = sum(float(r["amount"]) for r in ctx["actions"])
    exp_total = sum(float(r["award_amount"]) for r in ctx["expiring"])
    lines = [
        f'# Federal contracts weekly — {ctx["week"]}',
        f'Week ending {ctx["week_end"]} · NAICS {", ".join(cfg.naics_codes)} · '
        f'{", ".join(cfg.states)} · data pulled {data_pulled}',
        "",
        f'* **{len(ctx["actions"])} new actions** ({len(ctx["new_awards"])} new awards, '
        f'{len(ctx["mods"])} modifications), {money(new_obl)} net obligated',
        f'* **{len(ctx["expiring"])} contracts worth {money(exp_total)}** expire '
        f'{ctx["expire_lo"]}–{ctx["expire_hi"]} (recompete leads)',
        "",
        "## New awards",
    ]
    for r in ctx["new_awards"][: cfg.top_n]:
        lines.append(f'* {r["award_id"]} — {disp_name(r["recipient"])} — '
                     f'{r["awarding_sub_agency"] or r["awarding_agency"]} — {money(float(r["amount"]))}')
    lines += ["", "## Top recipients (trailing window)"]
    for r in ctx["top_recipients"][:5]:
        lines.append(f'* {_recipient_display(r)} — {money(float(r["amount"]))} '
                     f'({r["actions"]} actions)')
    lines += [
        "",
        "## Data quality",
        f'* Fetched {dq["rows_fetched"]} rows vs API count {dq["api_total"]} '
        f'(pulled {dq.get("tx_pulled", "unknown")}); award snapshot pulled '
        f'{dq.get("awards_pulled", "unknown")}; '
        f'{dq.get("duplicates_in_response", 0)} duplicate rows in the response; '
        f'{dq["negative_rows"]} negative rows ({money(float(dq["negative_amount"]))}); '
        + (f'this week is within the {cfg.incomplete_days}-day reporting '
           f'threshold — totals may still change. Reporting lag is not '
           f'measurable from a single pull (the API has no per-transaction '
           f'reported timestamp); re-running weekly builds the evidence.'
           if ctx["week_incomplete"] else
           f'this week is past the {cfg.incomplete_days}-day reporting '
           f'threshold — a threshold, not a completeness proof; data may '
           f'still be revised.'),
        "",
        "Source: USAspending.gov API v2.",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- results ---

def write_results(ctx, cfg, dq: dict, data_pulled: str, results_dir: Path) -> dict:
    """results/ files: every public number comes from these."""
    results_dir.mkdir(parents=True, exist_ok=True)
    new_obl = sum(float(r["amount"]) for r in ctx["actions"])
    exp_total = sum(float(r["award_amount"]) for r in ctx["expiring"])

    agency_totals: dict[str, float] = {}
    for r in ctx["trend_agency"]:
        agency_totals[r["awarding_agency"]] = agency_totals.get(r["awarding_agency"], 0) + float(r["amount"])
    top_agencies = sorted(agency_totals.items(), key=lambda kv: (-kv[1], kv[0]))[:5]

    # peak statements only ever compare weeks past the reporting threshold;
    # when none qualify the peak is null - never silently widened to all weeks
    past_rows = [r for r in ctx["week_totals"] if r["status"] == STATUS_PAST]
    peak = max(past_rows, key=lambda r: float(r["amount"]), default=None)
    largest = max(ctx["expiring"], key=lambda r: float(r["award_amount"]), default=None)

    summary = {
        "week": ctx["week"],
        "week_ending": str(ctx["week_end"]),
        "data_pulled": data_pulled,
        "market": {
            "naics": cfg.naics_codes,
            "states": cfg.states,
            "agencies_include": cfg.agencies_include,
            "agencies_exclude": cfg.agencies_exclude,
        },
        "new_actions": len(ctx["actions"]),
        "new_awards": len(ctx["new_awards"]),
        "modifications": len(ctx["mods"]),
        "net_obligations": round(new_obl, 2),
        "expiring_contracts": len(ctx["expiring"]),
        "expiring_value": round(exp_total, 2),
        "expiring_value_excluding_largest": (
            round(exp_total - float(largest["award_amount"]), 2) if largest else 0.0),
        "largest_expiring": (
            {"award_id": largest["award_id"], "recipient": largest["recipient"],
             "agency": largest["awarding_agency"], "type": largest["contract_award_type"],
             "end_date": str(largest["end_date"]),
             "value": round(float(largest["award_amount"]), 2)} if largest else None),
        "expire_window_months": [cfg.expire_min_months, cfg.expire_max_months],
        "trend_weeks": cfg.trend_weeks,
        "trend_obligations": round(sum(agency_totals.values()), 2),
        "incomplete_days": cfg.incomplete_days,
        "incomplete_weeks": sorted(ctx["incomplete_weeks"]),
        "unfetched_weeks": sorted(ctx["not_fetched_weeks"]),
        "weeks_past_threshold": len(past_rows),
        "peak_week": peak["week_label"] if peak else None,
        "peak_week_net_obligations": round(float(peak["amount"]), 2) if peak else None,
        "top_agencies": [
            {"agency": a, "net_obligations": round(v, 2)} for a, v in top_agencies
        ],
        "top_recipients": [
            {"recipient": _recipient_display(r), "recipient_uei": r["recipient_uei"],
             "actions": r["actions"],
             "net_obligations": round(float(r["amount"]), 2)}
            for r in ctx["top_recipients"][:5]
        ],
        "data_quality": {
            "rows_fetched": dq["rows_fetched"],
            "api_total": dq["api_total"],
            "tx_pulled": str(dq.get("tx_pulled", "unknown")),
            "awards_pulled": str(dq.get("awards_pulled", "unknown")),
            "award_rows_fetched": dq.get("award_rows_fetched"),
            "award_api_total": dq.get("award_api_total"),
            "duplicates_in_response": dq.get("duplicates_in_response", 0),
            "extra_rows_stored": dq["stored"] - dq["distinct_ids"],
            "missing_recipient": dq["missing_recipient"],
            "missing_naics": dq["missing_naics"],
            "negative_rows": dq["negative_rows"],
            "week_incomplete": ctx["week_incomplete"],
        },
    }
    (results_dir / "summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8",
        newline="\n")

    def _safe(v):
        """CSV formula-injection guard: text a spreadsheet could read as a
        formula gets a leading apostrophe."""
        return "'" + v if _needs_formula_guard(v) else v

    def wcsv(name, header, iterrows):
        with open(results_dir / name, "w", newline="\n", encoding="utf-8") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(header)
            for row in iterrows:
                w.writerow([_safe(v) for v in row])

    wcsv("weekly_trends.csv",
         ["week", "status", "actions", "new_awards", "net_obligations"],
         [(r["week_label"], r["status"],
           r["actions"], r["new_awards"], f'{float(r["amount"]):.2f}')
          for r in ctx["week_totals"]])
    wcsv("top_recipients.csv", ["recipient", "uei", "actions", "net_obligations"],
         [(_recipient_display(r), r["recipient_uei"] or "", r["actions"],
           f'{float(r["amount"]):.2f}')
          for r in ctx["top_recipients"]])
    wcsv("expiring_contracts.csv",
         ["award_id", "recipient", "agency", "type", "naics", "end_date", "value"],
         [(r["award_id"], r["recipient"], r["awarding_sub_agency"] or r["awarding_agency"],
           r["contract_award_type"], r["naics"], str(r["end_date"]),
           f'{float(r["award_amount"]):.2f}') for r in ctx["expiring"]])
    wcsv("new_awards_latest.csv",
         ["award_id", "recipient", "agency", "naics", "vehicle", "action_date", "amount"],
         [(r["award_id"], r["recipient"], r["awarding_sub_agency"] or r["awarding_agency"],
           r["naics"], r["parent_piid"], str(r["action_date"]), f'{float(r["amount"]):.2f}')
          for r in ctx["new_awards"]])
    return summary


def _fy_audit(con, ctx, cfg) -> dict:
    """Evidence numbers for the fiscal-year finding in the README, computed
    from the same rows the report uses so they can never drift from it.

    Looks at the 30 September that falls inside the trend window (the federal
    fiscal-year end): the net obligations signed in its last three days, the
    two weeks straddling it, and a breakdown of the week right after it.
    """
    cur = con.execute(
        """
        SELECT week_label, action_date, amount, is_new_award
        FROM transactions
        WHERE action_date BETWEEN $ts AND $we
          AND ($has_inc = 0 OR awarding_agency IN (SELECT unnest($inc)))
          AND (awarding_agency IS NULL OR awarding_agency NOT IN (SELECT unnest($exc)))
        """,
        {
            "ts": ctx["trend_start"].isoformat(),
            "we": ctx["week_end"].isoformat(),
            "has_inc": 1 if cfg.agencies_include else 0,
            "inc": cfg.agencies_include or [""],
            "exc": cfg.agencies_exclude or [""],
        }).fetchall()
    fy = None
    for y in range(ctx["trend_start"].year - 1, ctx["week_end"].year + 1):
        cand = date(y, 9, 30)
        if ctx["trend_start"] <= cand <= ctx["week_end"]:
            fy = cand
    audit = {
        "fy_end": fy.isoformat() if fy else None,
        "fy_final3_net": None,
        "fy_straddle_weeks": [],
        "fy_straddle_net": None,
        "post_fy_week": None,
    }
    if fy:
        straddle = {week_label(fy - timedelta(days=7)), week_label(fy)}
        post = week_label(fy + timedelta(days=7))
        final3 = sum(float(a) for _w, d, a, _n in cur
                     if d and fy - timedelta(days=2) <= d <= fy)
        post_rows = [r for r in cur if r[0] == post]
        audit.update({
            "fy_final3_net": round(final3, 2),
            "fy_straddle_weeks": sorted(straddle),
            "fy_straddle_net": round(
                sum(float(a) for w, _d, a, _n in cur if w in straddle), 2),
            "post_fy_week": {
                "week": post,
                "actions": len(post_rows),
                "net_obligations": round(sum(float(r[2]) for r in post_rows), 2),
                "new_awards": sum(1 for r in post_rows if r[3]),
                "largest_new_award": round(
                    max((float(r[2]) for r in post_rows if r[3]), default=0.0), 2),
                "deobligation_mods": sum(1 for r in post_rows if not r[3] and r[2] < 0),
                "zero_dollar_mods": sum(1 for r in post_rows if not r[3] and r[2] == 0),
            } if post_rows or post in ctx["week_status"] else None,
        })
    audit["transactions_in_window"] = len(cur)
    return audit


def write_audit(con, ctx, cfg, results_dir: Path) -> dict:
    """results/audit.json: the backing numbers for the README's narrative
    findings (FY-end spike, post-FY hangover) plus inventory counts - every
    public number is generated, never typed by hand."""
    audit = _fy_audit(con, ctx, cfg)
    audit["awards_scanned"] = con.execute(
        "SELECT count(*) FROM awards WHERE snapshot_week = $w",
        {"w": ctx["week"]}).fetchone()[0]
    # cache inventory is machine-local, so it goes to the run log, not results/
    raw = list(cfg.raw_dir.glob("*.json")) if cfg.raw_dir.exists() else []
    log.info("raw cache: %d files, %d bytes", len(raw),
             sum(p.stat().st_size for p in raw))
    (results_dir / "audit.json").write_text(
        json.dumps(audit, indent=1, sort_keys=True) + "\n", encoding="utf-8",
        newline="\n")
    return audit


# ------------------------------------------------------------------ index ---

def write_index(reports_dir: Path, docs_dir: Path) -> None:
    weeks = sorted(
        (p.name for p in reports_dir.iterdir()
         if p.is_dir() and p.name != "latest" and (p / "report.html").exists()),
        reverse=True)
    items = "\n".join(
        f'<li><a href="../reports/{w}/report.html">{w}</a> '
        f'(<a href="../reports/{w}/report.xlsx">xlsx</a>, '
        f'<a href="../reports/{w}/report.md">md</a>)</li>' for w in weeks)
    html = (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<title>Federal contracts weekly — archive</title>'
        '<style>body{font-family:Arial,sans-serif;max-width:680px;margin:2em auto;'
        'color:#0b0b0b;background:#fcfcfb}h1{font-size:1.4em}</style></head>'
        f'<body><h1>Federal contracts weekly — archive</h1><ul>\n{items}\n</ul>'
        '<p>Generated by fedreport from USAspending.gov public data.</p>'
        '</body></html>')
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "index.html").write_text(html, encoding="utf-8", newline="\n")


# --------------------------------------------------------------- orchestrate

def data_pulled(con, wk: str) -> str:
    """Pull date quoted on the report: the newest pull among the fetches this
    report actually used (this week's transactions and award snapshot)."""
    row = con.execute(
        """
        SELECT max(fetched_at)::date FROM pull_log
        WHERE scope IN ($tx, $aw)
        """,
        {"tx": f"tx:{wk}", "aw": f"awards:{wk}"}).fetchone()
    if row and row[0]:
        return str(row[0])
    # databases from before the pull log existed
    row = con.execute("SELECT max(fetched_at)::date FROM transactions").fetchone()
    return str(row[0]) if row and row[0] else "unknown"


def build_report(con, cfg, week_end: date, dq: dict, write_results_files: bool = True) -> dict:
    """Write all outputs for the week ending ``week_end``; returns the summary dict."""
    ctx = query_week(con, cfg, week_end)

    # every trend week gets a status from ITS OWN pull time: a fresh pull of
    # one week must never make an unfetched or stale week look current.
    pulls = db.pull_times(con)
    tx_fallback = {
        r[0]: r[1] for r in con.execute(
            "SELECT week_label, max(fetched_at) FROM transactions "
            "GROUP BY week_label").fetchall()
    }
    by_label = {r["week_label"]: r for r in ctx["week_totals"]}
    ctx["week_status"] = {}
    ctx["week_totals"] = []
    for e in week_calendar(week_end, cfg.trend_weeks):
        wk = week_label(e)
        pulled = _pull_date(pulls.get(f"tx:{wk}") or tx_fallback.get(wk))
        st = week_status(e, pulled, cfg.incomplete_days)
        ctx["week_status"][wk] = st
        row = dict(by_label.get(wk) or
                   {"week_label": wk, "week_end": e, "actions": 0,
                    "new_awards": 0, "amount": 0.0})
        row["status"] = st
        ctx["week_totals"].append(row)
    ctx["incomplete_weeks"] = {
        wk for wk, st in ctx["week_status"].items() if st == STATUS_REPORTING}
    ctx["not_fetched_weeks"] = {
        wk for wk, st in ctx["week_status"].items() if st == STATUS_UNFETCHED}
    ctx["week_incomplete"] = ctx["week_status"].get(ctx["week"]) == STATUS_REPORTING

    # per-scope freshness disclosed in the data-quality block
    tx_pulled = _pull_date(pulls.get(f"tx:{ctx['week']}"))
    aw_pulled = _pull_date(pulls.get(f"awards:{ctx['week']}"))
    dq = dict(dq)
    dq["tx_pulled"] = tx_pulled or "unknown"
    dq["awards_pulled"] = aw_pulled or "unknown"

    pulled = data_pulled(con, ctx["week"])

    out_dir = cfg.reports_dir / ctx["week"]
    img_dir = out_dir / "img"
    chart_paths = build_charts(ctx, cfg, img_dir)

    (out_dir / "report.html").write_text(
        render_html(ctx, cfg, chart_paths, dq, pulled), encoding="utf-8",
        newline="\n")
    build_xlsx(ctx, cfg, dq, out_dir / "report.xlsx")
    (out_dir / "report.md").write_text(render_md(ctx, cfg, dq, pulled), encoding="utf-8", newline="\n")

    latest = cfg.reports_dir / "latest"
    if latest.exists():
        shutil.rmtree(latest)
    shutil.copytree(out_dir, latest)

    write_index(cfg.reports_dir, cfg.docs_dir)
    if write_results_files:
        summary = write_results(ctx, cfg, dq, pulled, cfg.results_dir)
        write_audit(con, ctx, cfg, cfg.results_dir)
    else:
        summary = {"week": ctx["week"]}
    summary["report_dir"] = str(out_dir)
    summary["charts"] = chart_paths
    log.info("report written to %s", out_dir)
    return summary
