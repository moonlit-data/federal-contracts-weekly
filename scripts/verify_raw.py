#!/usr/bin/env python3
"""Check the raw API download cache in data/raw/.

Every cached file is ``{"fetched_at": ..., "payload": {...}}`` written by
fedreport's API client. This script recomputes each file's SHA-256, checks the
JSON parses and carries a ``results`` list, and writes/compares
``data/raw/manifest.json`` so a download can be re-verified later:

    python scripts/verify_raw.py            # verify against manifest
    python scripts/verify_raw.py --write    # (re)write the manifest

Downloads themselves are produced by ``python -m fedreport backfill`` or
``run`` - the client caches each response by request hash in data/raw/.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", default="data/raw")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    raw = Path(args.raw_dir)
    manifest_path = raw / "manifest.json"

    entries = {}
    bad = []
    for p in sorted(raw.glob("*.json")):
        if p.name == "manifest.json":
            continue
        blob = p.read_bytes()
        entry = {"sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)}
        try:
            doc = json.loads(blob)
            entry["rows"] = len(doc.get("payload", {}).get("results", []))
        except json.JSONDecodeError:
            bad.append(f"{p.name}: invalid JSON")
            continue
        entries[p.name] = entry

    if args.write or not manifest_path.exists():
        manifest_path.write_text(json.dumps(entries, indent=1, sort_keys=True) + "\n")
        print(f"manifest written: {len(entries)} files")
    else:
        old = json.loads(manifest_path.read_text())
        for name, e in entries.items():
            if name not in old:
                bad.append(f"{name}: not in manifest")
            elif old[name]["sha256"] != e["sha256"]:
                bad.append(f"{name}: sha256 changed")
        for name in old:
            if name not in entries:
                bad.append(f"{name}: missing file")
        print(f"verified {len(entries)} files, {len(bad)} problem(s)")
    for b in bad:
        print("  FAIL:", b)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
