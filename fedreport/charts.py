"""Static charts for the report and README.

Style rules (fixed by project spec):
* categorical colours in the given order, never cycled; more than 6 categories
  fold into "Other";
* light and dark surfaces; every chart saved twice as ``*_light.png`` and
  ``*_dark.png`` at 2x DPI (matplotlib base 100 dpi -> 200);
* thin marks, light grid, no chart junk, no dual axes, no 3D;
* titles state a finding computed from the data, not the topic;
* weeks that are still being reported (federal reporting lag) are drawn
  hatched at reduced opacity with a note, and excluded from the peak the
  title claims.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter

MINUS = "\u2212"   # real minus sign for tick and value labels

PALETTE = {
    False: ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4",
            "#008300", "#6250d6", "#e34948"],
    True: ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181",
           "#008300", "#9085e9", "#e66767"],
}
SURFACE = {
    False: dict(bg="#fcfcfb", text="#0b0b0b", secondary="#52514e", grid="#e1e0d9"),
    True: dict(bg="#1a1a19", text="#f0efec", secondary="#c3c2b7", grid="#2c2c2a"),
}
DPI = 200
MAX_CATEGORIES = 6
INCOMPLETE_NOTE = "hatched = still being reported / not yet fetched"


def money_m(x, _pos=None):
    sign = MINUS if x < 0 else ""
    a = abs(x)
    if a >= 1:
        return f"{sign}${a:,.0f}M"
    return f"{sign}${a:,.1f}M" if a >= 0.05 else "$0"


def _new_fig(dark: bool, figsize=(7.0, 3.4)):
    s = SURFACE[dark]
    fig, ax = plt.subplots(figsize=figsize, dpi=DPI, facecolor=s["bg"])
    ax.set_facecolor(s["bg"])
    ax.grid(axis="y", color=s["grid"], linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(s["grid"])
    ax.tick_params(colors=s["secondary"], labelsize=9)
    return fig, ax, s


def _title(ax, s, text):
    ax.set_title(text, color=s["text"], fontsize=12, loc="left", pad=12)


def _save(fig, outbase: Path, dark: bool):
    suffix = "_dark.png" if dark else "_light.png"
    fig.savefig(Path(str(outbase) + suffix), bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)


def _incomplete_note(ax, s):
    ax.text(0.01, 0.97, INCOMPLETE_NOTE, transform=ax.transAxes, va="top",
            fontsize=8, color=s["secondary"], style="italic")


def fold_other(series: dict[str, float], max_categories: int = MAX_CATEGORIES):
    """Top ``max_categories`` keys by value; the rest fold into 'Other'."""
    ordered = sorted(series.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ordered) <= max_categories:
        return [k for k, _ in ordered]
    keep = [k for k, _ in ordered[: max_categories - 1]]
    return keep + ["Other"]


def weekly_totals_bars(labels: list[str], values_m: list[float], outbase: Path,
                       title: str, incomplete: list[bool] | None = None):
    """Bar chart: net obligations ($M) per ISO week; incomplete weeks hatched."""
    incomplete = incomplete or [False] * len(labels)
    for dark in (False, True):
        fig, ax, s = _new_fig(dark)
        x = list(range(len(labels)))
        base = PALETTE[dark][0]
        for i, v in enumerate(values_m):
            if incomplete[i]:
                ax.bar([x[i]], [v], width=0.7, color=base, alpha=0.35,
                       hatch="////", edgecolor=s["bg"], linewidth=0)
            else:
                ax.bar([x[i]], [v], width=0.7, color=base)
        ax.set_xticks(x, labels)
        ax.yaxis.set_major_formatter(FuncFormatter(money_m))
        _title(ax, s, title)
        ax.set_ylabel("Obligations", color=s["secondary"], fontsize=9)
        ax.tick_params(axis="x", rotation=45)
        for tick in ax.get_xticklabels():
            tick.set_ha("right")
        if any(incomplete):
            _incomplete_note(ax, s)
        _save(fig, outbase, dark)


def stack_offsets(by_cat: dict[str, list[float]]) -> dict[str, list[float]]:
    """Bar bottoms per category. Positives stack up from zero, negatives stack
    DOWN from zero - mixing them on one cumulative base would let a negative
    bar cover a positive segment and misstate both.

    Returns ``{cat: [bottom_i, ...]}`` in the same week order as the values."""
    if not by_cat:
        return {}
    n = len(next(iter(by_cat.values())))
    bottom_pos = [0.0] * n
    bottom_neg = [0.0] * n
    out: dict[str, list[float]] = {}
    for cat, vals in by_cat.items():
        bases = []
        for j, v in enumerate(vals):
            if v >= 0:
                bases.append(bottom_pos[j])
                bottom_pos[j] += v
            else:
                bases.append(bottom_neg[j])
                bottom_neg[j] += v
        out[cat] = bases
    return out


def stacked_weekly(weeks: list[str], by_cat: dict[str, list[float]], outbase: Path,
                   title: str, unit: str = "$M",
                   incomplete: list[bool] | None = None):
    """Stacked bars: weeks x categories. Categories already folded via fold_other."""
    incomplete = incomplete or [False] * len(weeks)
    cats = list(by_cat.keys())
    bottoms = stack_offsets(by_cat)
    for dark in (False, True):
        fig, ax, s = _new_fig(dark, figsize=(8.0, 3.4))
        x = list(range(len(weeks)))
        palette = PALETTE[dark]
        for i, cat in enumerate(cats):
            color = "#8a887f" if cat == "Other" else palette[i % len(palette)]
            vals = by_cat[cat]
            for j, v in enumerate(vals):
                base = bottoms[cat][j]
                if incomplete[j]:
                    ax.bar([x[j]], [v], bottom=[base], width=0.7, color=color,
                           alpha=0.35, hatch="////", edgecolor=s["bg"], linewidth=0)
                else:
                    ax.bar([x[j]], [v], bottom=[base], width=0.7, color=color)
        ax.set_xticks(x, weeks)
        ax.yaxis.set_major_formatter(FuncFormatter(money_m))
        _title(ax, s, title)
        ax.set_ylabel(unit, color=s["secondary"], fontsize=9)
        ax.tick_params(axis="x", rotation=45)
        for tick in ax.get_xticklabels():
            tick.set_ha("right")
        if len(cats) >= 2:
            # legend to the right, outside the plot, so it never covers bars
            handles = [
                Patch(facecolor="#8a887f" if c == "Other" else palette[i % len(palette)],
                      label=c)
                for i, c in enumerate(cats)]
            ax.legend(handles=handles, fontsize=8, frameon=False,
                      labelcolor=s["text"],
                      loc="upper left", bbox_to_anchor=(1.02, 1.0), borderaxespad=0)
        if any(incomplete):
            _incomplete_note(ax, s)
        _save(fig, outbase, dark)


def _bounds(vals: list[float], margin: float = 0.15) -> tuple[float, float]:
    """Y limits covering zero plus the value range, with headroom both ways so
    negative bars are never clipped and all-negative data can't flip the axis."""
    if not vals:
        return 0.0, 1.0
    lo = min(min(vals), 0.0)
    hi = max(max(vals), 0.0)
    span = hi - lo or max(abs(hi), 1.0)
    return lo - margin * span if lo else 0.0, hi + margin * span


def expiring_by_month(months: list[str], amounts_m: list[float], counts: list[int],
                      outbase: Path, title: str):
    """Single-series bar chart: value of contracts whose PoP ends in each month;
    every bar gets a count label."""
    lo, hi = _bounds(amounts_m)
    for dark in (False, True):
        fig, ax, s = _new_fig(dark)
        x = list(range(len(months)))
        ax.bar(x, amounts_m, width=0.7, color=PALETTE[dark][0])
        ax.set_xticks(x, months)
        ax.yaxis.set_major_formatter(FuncFormatter(money_m))
        for i, (v, c) in enumerate(zip(amounts_m, counts)):
            ax.text(i, v, f"{c}", ha="center", va="bottom" if v >= 0 else "top",
                    fontsize=8, color=s["secondary"])
        _title(ax, s, title)
        ax.set_ylabel("Obligations to date", color=s["secondary"], fontsize=9)
        ax.set_ylim(lo, hi)
        _save(fig, outbase, dark)


def top_recipients_hbar(names: list[str], values_m: list[float], outbase: Path, title: str):
    """Horizontal bars: top recipients by net obligations."""
    for dark in (False, True):
        fig, ax, s = _new_fig(dark, figsize=(7.0, 3.8))
        y = list(range(len(names)))[::-1]
        ax.barh(y, values_m, height=0.7, color=PALETTE[dark][0])
        ax.set_yticks(y, [n if len(n) <= 34 else n[:33] + "…" for n in names], fontsize=8)
        ax.grid(axis="y", visible=False)
        ax.grid(axis="x", color=s["grid"], linewidth=0.8)
        ax.xaxis.set_major_formatter(FuncFormatter(money_m))
        _title(ax, s, title)
        ax.set_xlabel("Net obligations", color=s["secondary"], fontsize=9)
        _save(fig, outbase, dark)
