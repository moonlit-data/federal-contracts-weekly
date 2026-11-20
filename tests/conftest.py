import json
from contextlib import contextmanager
from pathlib import Path

import pytest

from fedreport.api import RawResponse
from fedreport.config import Config

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class FakeClient:
    """Duck-type stand-in for api.Client: serves canned fixture responses per
    endpoint in order and records every request payload."""

    def __init__(self, routes: dict[str, list[str | dict]], pause_seconds: float = 0.0):
        self.routes = {
            ep: [load_fixture(f) if isinstance(f, str) else f for f in files]
            for ep, files in routes.items()
        }
        self.requests: list[tuple[str, dict]] = []
        self.pause_seconds = pause_seconds
        self.use_cache = False

    def post(self, endpoint: str, payload: dict) -> RawResponse:
        self.requests.append((endpoint, payload))
        queue = self.routes[endpoint]
        fx = queue.pop(0) if len(queue) > 1 else queue[0]
        return RawResponse(fx["payload"], fx["fetched_at"], "fake", False)

    def pause(self) -> None:
        pass

    @contextmanager
    def cache_batch(self):
        yield


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(
        naics_codes=["541511", "541512"],
        states=["FL"],
        data_dir=tmp_path / "data",
        reports_dir=tmp_path / "reports",
        results_dir=tmp_path / "results",
        logs_dir=tmp_path / "logs",
        docs_dir=tmp_path / "docs",
        request_pause_seconds=0.0,
    )
