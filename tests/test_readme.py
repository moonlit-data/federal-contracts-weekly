"""Every README number is checked against results/ — with context.

The check composes the exact strings each metric must appear in (table row,
finding sentence), so a correct number next to the wrong label, or an amount
attributed to the wrong agency/recipient, fails. ``check_readme`` returns the
list of failures so the corruption tests can prove the check can fail.

Runs only when the committed artifacts exist (repo after a real backfill).
"""
import csv
import json
import re
from pathlib import Path

import pytest

from fedreport.report import MINUS, disp_name

ROOT = Path(__file__).resolve().parent.parent


def _load(name):
    p = ROOT / "results" / name
    return p.read_text() if p.exists() else None


pytestmark = pytest.mark.skipif(
    _load("summary.json") is None, reason="results/ not generated yet")


def check_readme(readme: str, summary: dict, audit: dict,
                 trend_rows: list[dict]) -> list[str]:
    """Return the list of README inconsistencies (empty == clean)."""
    missing = []

    def need(needle, what):
        if needle not in readme:
            missing.append(f"{what}: expected {needle!r}")

    tw = summary["trend_weeks"]
    tot_actions = sum(int(r["actions"]) for r in trend_rows)
    tot_new = sum(int(r["new_awards"]) for r in trend_rows)
    tot_obl = round(sum(float(r["net_obligations"]) for r in trend_rows))

    # the Results table: metric label and value must sit in the same row
    need(f"| Contract actions over {tw} weeks | {tot_actions} |", "actions row")
    need(f"| New base awards over {tw} weeks | {tot_new} |", "new-awards row")
    need(f"| Net obligations over {tw} weeks | ${tot_obl:,} |", "net row")
    need(f"| Contracts expiring in the next 6–12 months | "
         f"{summary['expiring_contracts']} worth ${summary['expiring_value']:,.0f} "
         f"in obligations to date |", "expiring row")
    top_agency = summary["top_agencies"][0]
    need(f"| Top agency (12 wk) | {disp_name(top_agency['agency'])} — "
         f"${top_agency['net_obligations']:,.0f} |", "top agency row")
    top_rec = summary["top_recipients"][0]
    need(f"| Top recipient (12 wk) | {disp_name(top_rec['recipient'])} — "
         f"${top_rec['net_obligations']:,.0f} |", "top recipient row")

    # pull date
    need(summary["data_pulled"], "pull date")

    # FY-end finding, backed by results/audit.json
    if audit.get("fy_end"):
        need(f"${audit['fy_final3_net']/1e6:.1f}M", "FY final-3-days figure")
        need(f"${audit['fy_straddle_net']/1e6:.1f}M", "FY straddle figure")
        post = audit.get("post_fy_week")
        if post:
            need(f"{post['actions']} actions", "post-FY action count")
            need(f"{MINUS}${abs(post['net_obligations'])/1e3:.1f}K",
                 "post-FY net figure")
            need(f"${post['largest_new_award']:,.0f}", "post-FY largest award")

    # expiring-without-largest figure
    if summary.get("expiring_value_excluding_largest"):
        need(f"${summary['expiring_value_excluding_largest']/1e6:.1f}M",
             "pipeline excluding largest")

    # inventory line backed by audit.json
    if audit.get("awards_scanned"):
        need(f"{audit['awards_scanned']:,} awards", "awards scanned")

    # weeks-past-threshold claim (uses the summary's own count)
    if summary.get("weeks_past_threshold"):
        need(f"{summary['weeks_past_threshold']} weeks past the "
             f"{summary['incomplete_days']}-day", "past-threshold count")

    # forbidden wording
    if "fully reported" in readme.lower():
        missing.append("'fully reported' claim present")
    return missing


def test_readme_numbers_match_results():
    readme = (ROOT / "README.md").read_text()
    summary = json.loads(_load("summary.json"))
    audit = json.loads(_load("audit.json") or "{}")
    rows = list(csv.DictReader(open(ROOT / "results" / "weekly_trends.csv")))
    failures = check_readme(readme, summary, audit, rows)
    assert failures == [], "README/results mismatches: " + "; ".join(failures)


def test_checker_fails_on_corruption():
    """The checker must actually fail - swap a number and a name."""
    readme = (ROOT / "README.md").read_text()
    summary = json.loads(_load("summary.json"))
    audit = json.loads(_load("audit.json") or "{}")
    rows = list(csv.DictReader(open(ROOT / "results" / "weekly_trends.csv")))
    # a wrong action count
    bad = check_readme(
        readme.replace(str(sum(int(r["actions"]) for r in rows)), "9999", 1),
        summary, audit, rows)
    assert bad, "wrong action count was not detected"
    # top agency amount attributed to the wrong subject
    ag = summary["top_agencies"][0]
    swapped = readme.replace(
        f"{disp_name(ag['agency'])} — ${ag['net_obligations']:,.0f}",
        f"Department of Energy — ${ag['net_obligations']:,.0f}")
    bad2 = check_readme(swapped, summary, audit, rows)
    assert bad2, "agency/amount swap was not detected"


def test_readme_links_exist():
    readme = (ROOT / "README.md").read_text()
    for target in re.findall(r"\]\(((?!http|mailto)[^)#\s]+)\)", readme):
        assert (ROOT / target).exists(), f"README link missing: {target}"
    for target in re.findall(r'src="([^"]+)"', readme):
        assert (ROOT / target).exists(), f"README image missing: {target}"
    for target in re.findall(r'srcset="([^"]+)"', readme):
        assert (ROOT / target).exists(), f"README dark image missing: {target}"
