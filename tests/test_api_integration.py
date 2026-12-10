"""Opt-in API round trips against the guarded, isolated Phase 6 test target."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from egx_financial_web.api.app import APISettings, create_app
from egx_financial_web.api.service import DashboardService
from egx_financial_web.db.refresh import RefreshPolicy, refresh_company
from egx_financial_web.etl.models import StatementType

from .test_persistence import CASH, EXACT, _fixture, integration  # noqa: F401

POLICY = RefreshPolicy(60, 180, 30, 60)


def _provider_fixture(ticker, *, age=0, failures=()):
    return _fixture(ticker, observed=datetime.now(UTC) - timedelta(seconds=age), failures=failures)


def _client(provider):
    service = DashboardService(POLICY, refresh=partial(refresh_company, acquire=provider))
    return TestClient(create_app(settings=APISettings(), service=service))


def _url(ticker):
    return f"/api/v1/companies/EGX/{ticker}/dashboard"


def _ticker():
    return "API" + uuid4().hex[:10].upper()


def test_cold_to_fresh_and_numeric_roundtrip(integration):  # noqa: F811
    ticker = _ticker()
    provider = Mock(return_value=_provider_fixture(ticker))
    with _client(provider) as http:
        assert http.get("/health/ready").status_code == 200
        first = http.get(_url(ticker))
        second = http.get(_url(ticker))
    assert first.status_code == second.status_code == 200
    assert first.json()["data_status"]["cache_outcome"] == "refreshed"
    assert second.json()["data_status"]["cache_outcome"] == "hit"
    provider.assert_called_once_with("EGX", ticker)
    assert first.json()["statements"] == second.json()["statements"]
    assert first.json()["analysis"] == second.json()["analysis"]
    lines = second.json()["statements"]["income_statement"]["other_reported_lines"]
    points = {line["source_label"]: line["points"][0] for line in lines}
    assert points["Exact fixture amount"]["value"] == str(EXACT)


def test_stale_partial_and_cooldown_preserve_prior_statement(integration):  # noqa: F811
    ticker = _ticker()
    provider = Mock(
        side_effect=[
            _provider_fixture(ticker, age=120),
            _provider_fixture(ticker, failures=(CASH,)),
        ]
    )
    with _client(provider) as http:
        initial = http.get(_url(ticker))
        partial_response = http.get(_url(ticker))
        cooldown = http.get(_url(ticker))
    assert initial.status_code == partial_response.status_code == cooldown.status_code == 200
    assert provider.call_count == 2
    before = initial.json()
    updated = partial_response.json()
    retained = updated["statements"][CASH]
    assert retained["retained"]
    assert retained["series"] == before["statements"][CASH]["series"]
    assert retained["source"] == before["statements"][CASH]["source"]
    assert CASH not in updated["analysis"]["included_statements"]
    fcf = next(
        series for series in updated["analysis"]["metrics"] if series["metric"] == "free_cash_flow"
    )
    assert fcf["points"][0]["value"] is None
    assert cooldown.json()["data_status"]["cache_outcome"] == "fallback"


def test_failed_stale_refresh_keeps_every_pointer_and_cools_down(integration):  # noqa: F811
    ticker = _ticker()
    provider = Mock(
        side_effect=[
            _provider_fixture(ticker, age=120),
            _provider_fixture(ticker, failures=tuple(StatementType)),
        ]
    )
    with _client(provider) as http:
        initial = http.get(_url(ticker)).json()
        for _ in range(2):
            fallback = http.get(_url(ticker))
            assert fallback.status_code == 200
            assert fallback.json()["data_status"]["cache_outcome"] == "fallback"
            assert fallback.json()["statements"] == initial["statements"]
    assert provider.call_count == 2


def test_concurrent_cold_request_cannot_trigger_second_refresh(integration):  # noqa: F811
    ticker = _ticker()
    started = Event()
    release = Event()

    def acquire(*_):
        started.set()
        if not release.wait(8):
            raise AssertionError("concurrent request did not finish")
        return _provider_fixture(ticker)

    provider = Mock(side_effect=acquire)
    with _client(provider) as http, ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(http.get, _url(ticker))
        try:
            assert started.wait(5)
            pending = http.get(_url(ticker))
            assert pending.status_code == 202
            assert pending.headers["Retry-After"] == "2"
        finally:
            release.set()
        assert first.result(timeout=10).status_code == 200
    provider.assert_called_once()
