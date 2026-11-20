"""Configuration loading. Everything market-specific lives in config.yml so the
same code works for another company, another state, or another NAICS mix."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Config:
    # Market definition
    naics_codes: list[str]
    states: list[str]
    pop_country: str = "USA"
    award_type_codes: list[str] = field(default_factory=lambda: ["A", "B", "C", "D"])

    # Report windows
    expire_min_months: int = 6     # recompete window opens this many months out
    expire_max_months: int = 12    # ... and closes this many months out
    lookback_months: int = 24      # award activity scan depth for the expiring list
    trend_weeks: int = 12          # trailing window for trends / top recipients
    top_n: int = 10                # rows shown in ranked tables
    # a week ending this many days before the pull date is still filling up and
    # is marked "still being reported" (excluded from peaks / WoW statements)
    incomplete_days: int = 21
    agencies_include: list[str] = field(default_factory=list)  # empty = all
    agencies_exclude: list[str] = field(default_factory=list)

    # Fetch behaviour
    request_pause_seconds: float = 0.5
    max_retries: int = 6
    timeout_seconds: int = 90
    cache_enabled: bool = True

    # Paths (resolved relative to the config file's directory)
    data_dir: Path = Path("data")
    reports_dir: Path = Path("reports")
    results_dir: Path = Path("results")
    logs_dir: Path = Path("logs")
    docs_dir: Path = Path("docs")

    # Optional email delivery. Credentials come only from environment variables.
    email_enabled: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "history.duckdb"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"


def load_config(path: str | Path) -> Config:
    path = Path(path)
    with open(path, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}

    base = path.resolve().parent
    cfg = Config(
        naics_codes=[str(c) for c in raw.get("naics_codes", [])],
        states=[str(s) for s in raw.get("states", [])],
        pop_country=raw.get("place_of_performance_country", "USA"),
        award_type_codes=[str(c) for c in raw.get("award_type_codes", ["A", "B", "C", "D"])],
        expire_min_months=int(raw.get("expire_min_months", 6)),
        expire_max_months=int(raw.get("expire_max_months", 12)),
        lookback_months=int(raw.get("lookback_months", 24)),
        trend_weeks=int(raw.get("trend_weeks", 12)),
        top_n=int(raw.get("top_n", 10)),
        incomplete_days=int(raw.get("incomplete_days", 21)),
        agencies_include=list(raw.get("agencies_include") or []),
        agencies_exclude=list(raw.get("agencies_exclude") or []),
        request_pause_seconds=float(raw.get("request_pause_seconds", 0.5)),
        max_retries=int(raw.get("max_retries", 6)),
        timeout_seconds=int(raw.get("timeout_seconds", 90)),
        cache_enabled=bool(raw.get("cache_enabled", True)),
        email_enabled=bool(raw.get("email", {}).get("enabled", False)),
    )
    for key in ("data_dir", "reports_dir", "results_dir", "logs_dir", "docs_dir"):
        # fall back to the dataclass default, not the key name itself
        setattr(cfg, key, (base / raw.get(key, getattr(cfg, key))).resolve())
    if not cfg.naics_codes:
        raise ValueError("config.yml must set at least one naics_codes entry")
    if not cfg.states:
        raise ValueError("config.yml must set at least one states entry")
    return cfg
