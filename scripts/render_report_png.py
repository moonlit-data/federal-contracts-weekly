#!/usr/bin/env python3
"""Render a report's HTML to a PNG for the README, using a headless
Chromium-family browser already on the machine.

    python scripts/render_report_png.py \
        --html reports/latest/report.html --out docs/img/report.png

Finds google-chrome / chromium / msedge on PATH or well-known locations, takes
a 700px-wide screenshot, then trims the uniform background with Pillow.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

BROWSERS = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
    "microsoft-edge", "msedge",
]
BG = (252, 252, 251)  # report background #fcfcfb


def find_browser() -> str:
    for name in BROWSERS:
        path = shutil.which(name)
        if path:
            return path
    sys.exit("no Chromium-family browser found; install google-chrome or chromium")


def trim(path: Path) -> None:
    img = Image.open(path).convert("RGB")
    w, h = img.size
    px = img.load()
    top = 0
    while top < h and all(px[x, top] == BG for x in range(w)):
        top += 1
    bottom = h - 1
    while bottom > top and all(px[x, bottom] == BG for x in range(w)):
        bottom -= 1
    img.crop((0, top, w, min(bottom + 1, h))).save(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--width", type=int, default=700)
    ap.add_argument("--height", type=int, default=3000)
    args = ap.parse_args()

    html = Path(args.html).resolve()
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    browser = find_browser()
    with tempfile.TemporaryDirectory() as td:
        shot = Path(td) / "shot.png"
        subprocess.run(
            [browser, "--headless=new", f"--screenshot={shot}",
             f"--window-size={args.width},{args.height}", "--hide-scrollbars",
             f"file://{html}"],
            check=True, capture_output=True)
        shot.replace(out)
    trim(out)
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
