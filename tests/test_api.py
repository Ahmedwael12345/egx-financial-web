import logging
from dataclasses import replace
from unittest.mock import Mock

import psycopg
import pytest
from fastapi.testclient import TestClient

from egx_financial_web.api.app import APISettings, create_app
from egx_financial_web.api.service import DashboardFailure, DashboardService

from .test_api_service import POLICY, make_capture
from .test_persistence import CASH, EXACT

URL = "/api/v1/companies/egx/swdy/dashboard"
ORIGIN = "http://localhost:5173"


@pytest.fixture
def client():
    service = Mock()
    readiness = Mock()
    app = create_app(
        settings=APISettings(cors_allowed_origins=ORIGIN), service=service, readiness=readiness
    )
    with TestClient(app) as http:
        yield http, service, readiness


def test_health_probes(client):
    http, service, readiness = client
    assert http.get("/health/live").json() == {"status": "ok"}
    readiness.assert_not_called()
    assert http.get("/health/ready").json() == {"status": "ready"}
    readiness.assert_called_once()
    readiness.side_effect = psycopg.OperationalError("hidden")
    response = http.get("/health/ready")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    service.get_company_dashboard.assert_not_called()


@pytest.mark.parametrize(("level", "expect_info"), [("INFO", True), ("WARNING", False)])
def test_log_level_controls_dashboard_diagnostics(monkeypatch, caplog, level, expect_info):
    monkeypatch.setenv("LOG_LEVEL", level)
    state, capture = make_capture()
    service = DashboardService(POLICY, read_state=lambda *_: state, hydrate=lambda _: capture)
    logger = "egx_financial_web.api.app"
    with (
        caplog.at_level(logging.WARNING, logger=logger),
        TestClient(create_app(settings=APISettings(), service=service)) as http,
    ):
        caplog.handler.setLevel(logging.INFO)
        response = http.get(URL)

    assert response.status_code == 200
    messages = [record.getMessage() for record in caplog.records if record.name == logger]
    if expect_info:
        (message,) = messages
        assert f"request_id={response.headers['X-Request-ID']}" in message
        assert "company=('EGX', 'SWDY') status=200 cache=hit refresh=None duration_ms=" in message
    else:
        assert messages == []


@pytest.mark.parametrize("variant", ["fresh", "partial", "stale"])
def test_dashboard_contract(client, variant):
    http, service, _ = client
    state, capture = make_capture(
        age=60 if variant == "stale" else 0, failures=(CASH,) if variant == "partial" else ()
    )
    dashboard = DashboardService(
        POLICY,
        read_state=lambda *_: state,
        hydrate=lambda _: capture,
        refresh=lambda *_, **__: Mock(status="failed"),
    ).get_company_dashboard("EGX", "SWDY")
    if variant == "partial":
        dashboard = replace(dashboard, cache_outcome="refreshed")
    service.get_company_dashboard.return_value = dashboard
    response = http.get(URL, headers={"Origin": ORIGIN, "X-Request-ID": "client-supplied"})
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] != "client-supplied"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert "Retry-After" in response.headers["access-control-expose-headers"]
    assert (
        "access-control-allow-origin"
        not in http.get(URL, headers={"Origin": "https://other.example"}).headers
    )
    body = response.json()
    assert len(body["statements"]) == 3
    assert body["data_status"]["coverage"] == ("partial" if variant == "partial" else "complete")
    assert (
        body["data_status"]["cache_outcome"]
        == {"fresh": "hit", "partial": "refreshed", "stale": "fallback"}[variant]
    )
    series = body["statements"]["income_statement"]["other_reported_lines"]
    points = {line["source_label"]: line["points"][0] for line in series}
    assert points["Zero fixture amount"]["value"] == "0"
    assert points["Exact fixture amount"]["value"] == str(EXACT)
    metrics = {line["metric"]: line["points"][0] for line in body["analysis"]["metrics"]}
    assert metrics["operating_margin"]["value"].startswith("0.075")
    assert metrics["operating_margin"]["unit"]["kind"] == "ratio"
    if variant == "partial":
        assert metrics["free_cash_flow"]["value"] is None
        assert metrics["free_cash_flow"]["reason"] == "missing_input"


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (DashboardFailure("refresh_in_progress", retry_after=2), 202, "refresh_in_progress"),
        (DashboardFailure("provider_unavailable"), 503, "provider_unavailable"),
        (DashboardFailure("provider_timeout"), 504, "provider_timeout"),
        (DashboardFailure("invalid_provider_response"), 502, "invalid_provider_response"),
        (psycopg.OperationalError("private error text"), 503, "database_unavailable"),
        (RuntimeError("private error text"), 500, "internal_error"),
    ],
)
def test_http_error_mapping(client, failure, status, code):
    http, service, _ = client
    service.get_company_dashboard.side_effect = failure
    response = http.get(URL)
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    error = response.json()["error"]
    assert error["request_id"] == response.headers["X-Request-ID"]
    assert error["code"] == code
    assert "private error text" not in response.text
    if status == 202:
        assert response.headers["Retry-After"] == "2"


@pytest.mark.parametrize(
    ("market", "ticker", "code"),
    [
        ("a" * 17, "SWDY", "invalid_market"),
        ("egx", "not_legal", "invalid_ticker"),
        ("nasdaq", "SWDY", "unsupported_market"),
    ],
)
def test_http_validation(market, ticker, code):
    forbidden = Mock(side_effect=AssertionError("unexpected I/O"))
    app = create_app(settings=APISettings(), service=DashboardService(POLICY, read_state=forbidden))
    with TestClient(app) as http:
        response = http.get(f"/api/v1/companies/{market}/{ticker}/dashboard")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    forbidden.assert_not_called()


def test_openapi_declares_routes_and_decimals(client):
    http, _, _ = client
    document = http.get("/openapi.json").json()
    assert document["info"] == {"title": "EGX Financial Intelligence API", "version": "1.0"}
    assert set(document["paths"]) == {
        "/health/live",
        "/health/ready",
        "/api/v1/companies/{market}/{ticker}/dashboard",
    }
    schema = document["components"]["schemas"]["PointResponse"]["properties"]["value"]
    assert {part["type"] for part in schema["anyOf"]} == {"string", "null"}
