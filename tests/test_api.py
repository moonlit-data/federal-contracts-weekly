"""Retry/backoff, cache, pagination."""
import json

import pytest

from fedreport import api
from fedreport.api import ApiError, ApiStatusError, Client

from conftest import FakeClient


class FlakyClient(Client):
    def __init__(self, outcomes, **kw):
        super().__init__(**kw)
        self.outcomes = list(outcomes)
        self.calls = 0

    def _send(self, endpoint, payload):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_retry_succeeds_after_429_and_500():
    sleeps = []
    c = FlakyClient(
        [ApiStatusError(429, "rate"), ApiStatusError(500, "boom"), {"ok": 1}],
        pause_seconds=0.5, max_retries=4, sleeper=sleeps.append)
    resp = c.post("/x", {"a": 1})
    assert resp.payload == {"ok": 1}
    assert c.calls == 3
    assert len(sleeps) == 2                      # retried twice
    assert sleeps[1] > sleeps[0]                 # exponential backoff grows


def test_non_retryable_status_fails_fast():
    c = FlakyClient([ApiStatusError(400, "bad")], max_retries=4, sleeper=lambda s: None)
    with pytest.raises(ApiError):
        c.post("/x", {})
    assert c.calls == 1


def test_exhaustion_raises_apierror():
    c = FlakyClient([ApiStatusError(500, "x")] * 3, max_retries=3, sleeper=lambda s: None)
    with pytest.raises(ApiError):
        c.post("/x", {})
    assert c.calls == 3


def test_cache_writes_then_serves(tmp_path):
    cache = tmp_path / "raw"
    c1 = FlakyClient([{"results": [1]}], cache_dir=cache, sleeper=lambda s: None)
    r1 = c1.post("/x", {"a": 1})
    assert not r1.from_cache
    files = list(cache.glob("*.json"))
    assert len(files) == 1
    stored = json.loads(files[0].read_text())
    assert stored["payload"] == {"results": [1]}
    assert stored["fetched_at"] == r1.fetched_at

    # a second client that would fail still returns the cached response
    c2 = FlakyClient([ApiStatusError(500, "down")], cache_dir=cache, sleeper=lambda s: None)
    r2 = c2.post("/x", {"a": 1})
    assert r2.from_cache
    assert r2.fetched_at == r1.fetched_at        # pull date is stable across runs
    assert c2.calls == 0


def test_transaction_pagination():
    c = FakeClient({api.EP_TRANSACTIONS: ["tx_edge.json", "tx_edge_p2.json"]})
    rows, fetched_at, pages = api.fetch_transactions(c, {}, ["Action Date"])
    assert pages == 2
    assert len(rows) == 4
    assert fetched_at == "2026-11-16T12:00:01+00:00"   # max across pages
    assert c.requests[0][1]["page"] == 1 and c.requests[1][1]["page"] == 2


def test_award_pagination_uses_continuation():
    c = FakeClient({api.EP_AWARDS: [
        {"fetched_at": "t1", "payload": {"results": [{"a": 1}],
         "page_metadata": {"page": 1, "hasNext": True,
                           "last_record_unique_id": 7,
                           "last_record_sort_value": "X"}}},
        {"fetched_at": "t2", "payload": {"results": [{"a": 2}],
         "page_metadata": {"page": 2, "hasNext": False}}},
    ]})
    rows, fetched_at, pages = api.fetch_awards(c, {}, ["Award Amount"])
    assert pages == 2 and len(rows) == 2 and fetched_at == "t2"
    assert c.requests[1][1]["last_record_unique_id"] == 7
    assert c.requests[1][1]["last_record_sort_value"] == "X"
