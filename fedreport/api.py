"""USAspending.gov API v2 client.

Public API, no key required. Behaviour the report relies on:

* page ``limit`` is capped at 100 on both search endpoints;
* ``spending_by_transaction`` paginates with ``page`` + ``hasNext``;
* ``spending_by_award`` paginates by echoing ``last_record_unique_id`` and
  ``last_record_sort_value`` back into the next request (deep pages 500 otherwise);
* ``spending_by_transaction_count`` / ``spending_by_award_count`` return the
  API's total row count for a filter, used for the data-quality check.

Every response is cached as ``data/raw/<endpoint>-<sha256>.json`` keyed on the
exact request payload, so re-running a week is free and deterministic. Each
cached file stores its own ``fetched_at`` timestamp; that timestamp is what the
report quotes as the pull date, and it survives re-runs.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import __version__

BASE_URL = "https://api.usaspending.gov"
EP_TRANSACTIONS = "/api/v2/search/spending_by_transaction/"
EP_AWARDS = "/api/v2/search/spending_by_award/"
EP_TRANSACTION_COUNT = "/api/v2/search/spending_by_transaction_count/"
EP_AWARD_COUNT = "/api/v2/search/spending_by_award_count/"
USER_AGENT = (
    f"federal-contracts-weekly/{__version__} "
    "(+https://github.com/moonlit-data/federal-contracts-weekly)"
)
PAGE_LIMIT = 100
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


class ApiError(Exception):
    """API unreachable or returning errors after all retries."""


class ApiStatusError(Exception):
    """One non-200 response; raised by _send and handled by post()."""

    def __init__(self, status: int, body: str):
        self.status = status
        super().__init__(f"HTTP {status}: {body[:300]}")


@dataclass
class RawResponse:
    payload: dict
    fetched_at: str  # ISO-8601 UTC timestamp of when the API answered
    request_hash: str
    from_cache: bool


class Client:
    def __init__(
        self,
        cache_dir: Path | None = None,
        pause_seconds: float = 0.5,
        max_retries: int = 6,
        timeout_seconds: int = 90,
        session: requests.Session | None = None,
        sleeper=time.sleep,
        use_cache: bool = True,
        logger: logging.Logger | None = None,
    ):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.pause_seconds = pause_seconds
        self.max_retries = max(1, max_retries)
        self.timeout_seconds = timeout_seconds
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self.sleeper = sleeper
        self.use_cache = use_cache
        self.log = logger or logging.getLogger("fedreport.api")
        self._staging: list[tuple[Path, Path]] | None = None
        if self.cache_dir:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    # -- batched cache writes --------------------------------------------

    @contextmanager
    def cache_batch(self):
        """Stage all cache writes and commit them atomically on success.

        Wrap one complete fetch (a week's pages plus its count call) in this
        context. If the fetch raises, staged files are discarded and the
        previously committed batch is untouched.
        """
        if self._staging is not None:
            yield
            return
        self._staging = []
        try:
            yield
        except BaseException:
            for staged, _final in self._staging:
                staged.unlink(missing_ok=True)
            self._staging = None
            raise
        else:
            for staged, final in self._staging:
                staged.replace(final)
            self._staging = None

    # -- low level -------------------------------------------------------

    @staticmethod
    def request_hash(endpoint: str, payload: dict) -> str:
        canonical = json.dumps(
            {"endpoint": endpoint, "payload": payload},
            sort_keys=True, separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _cache_path(self, endpoint: str, request_hash: str) -> Path:
        name = endpoint.strip("/").split("/")[-1] or "root"
        return self.cache_dir / f"{name}-{request_hash}.json"

    def _send(self, endpoint: str, payload: dict) -> dict:
        """One HTTP attempt. Tests stub this to exercise retry/cache logic."""
        resp = self.session.post(BASE_URL + endpoint, json=payload, timeout=self.timeout_seconds)
        if resp.status_code != 200:
            raise ApiStatusError(resp.status_code, resp.text)
        return resp.json()

    def post(self, endpoint: str, payload: dict) -> RawResponse:
        """POST with cache, retry and exponential backoff."""
        request_hash = self.request_hash(endpoint, payload)
        path = self._cache_path(endpoint, request_hash) if self.cache_dir else None
        if self.use_cache and path is not None and path.exists():
            cached = json.loads(path.read_text(encoding="utf-8"))
            return RawResponse(cached["payload"], cached["fetched_at"], request_hash, True)

        body = None
        for attempt in range(1, self.max_retries + 1):
            try:
                body = self._send(endpoint, payload)
                break
            except ApiStatusError as exc:
                if exc.status not in RETRYABLE_STATUSES:
                    raise ApiError(f"{endpoint} rejected the request: {exc}") from exc
                self._backoff(attempt, f"HTTP {exc.status}")
            except requests.RequestException as exc:
                self._backoff(attempt, str(exc))
        if body is None:
            raise ApiError(
                f"{endpoint} failed after {self.max_retries} attempts; "
                "see logs for the last error"
            )
        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if path is not None:
            contents = json.dumps(
                {"fetched_at": fetched_at, "payload": body}, sort_keys=True)
            if self._staging is not None:
                staged = path.with_name(path.name + ".staging")
                staged.write_text(contents, encoding="utf-8", newline="\n")
                self._staging.append((staged, path))
            else:
                path.write_text(contents, encoding="utf-8", newline="\n")
        return RawResponse(body, fetched_at, request_hash, False)

    def _backoff(self, attempt: int, why: str) -> None:
        if attempt >= self.max_retries:
            return
        delay = self.pause_seconds * (2 ** (attempt - 1)) + (attempt * 0.13)
        self.log.warning("attempt %d failed (%s); retrying in %.2fs", attempt, why, delay)
        self.sleeper(delay)

    def pause(self) -> None:
        if self.pause_seconds:
            self.sleeper(self.pause_seconds)


# -- pagination ----------------------------------------------------------


def fetch_transactions(client: Client, filters: dict, fields: list[str]) -> tuple[list[dict], str, int]:
    """All pages of spending_by_transaction for ``filters``."""
    rows: list[dict] = []
    page = 1
    fetched_at = ""
    while True:
        payload = {
            "filters": filters,
            "fields": fields,
            "limit": PAGE_LIMIT,
            "page": page,
            "sort": "Action Date",
            "order": "desc",
        }
        resp = client.post(EP_TRANSACTIONS, payload)
        fetched_at = max(fetched_at, resp.fetched_at)
        rows.extend(resp.payload.get("results", []))
        if not resp.payload.get("page_metadata", {}).get("hasNext"):
            return rows, fetched_at, page
        page += 1
        client.pause()


def fetch_awards(client: Client, filters: dict, fields: list[str]) -> tuple[list[dict], str, int]:
    """All pages of spending_by_award for ``filters``.

    Uses the last_record_unique_id / last_record_sort_value continuation from
    page 2 onward; plain page numbers stop working deep into the result set.
    """
    rows: list[dict] = []
    page = 1
    fetched_at = ""
    continuation: dict = {}
    while True:
        payload = {
            "filters": filters,
            "fields": fields,
            "limit": PAGE_LIMIT,
            "page": page,
            "sort": "Award Amount",
            "order": "desc",
            "subawards": False,
            **continuation,
        }
        resp = client.post(EP_AWARDS, payload)
        fetched_at = max(fetched_at, resp.fetched_at)
        rows.extend(resp.payload.get("results", []))
        meta = resp.payload.get("page_metadata", {})
        if not meta.get("hasNext"):
            return rows, fetched_at, page
        page += 1
        continuation = {
            "last_record_unique_id": meta["last_record_unique_id"],
            "last_record_sort_value": meta["last_record_sort_value"],
        }
        client.pause()


def fetch_contract_count(client: Client, endpoint: str, filters: dict) -> int:
    """API-side row count for a filter, used as the data-quality baseline."""
    resp = client.post(endpoint, {"filters": filters, "subawards": False})
    results = resp.payload.get("results", {})
    return int(results.get("contracts", 0))
