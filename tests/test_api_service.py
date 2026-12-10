from dataclasses import replace
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from egx_financial_web.api.schemas import dashboard_response
from egx_financial_web.api.service import DashboardFailure, DashboardService
from egx_financial_web.db import refresh
from egx_financial_web.db.refresh import RefreshPolicy
from egx_financial_web.db.repository import (
    Claim,
    CurrentStatement,
    HydratedRun,
    RefreshAttempt,
    RefreshResult,
    ServingState,
)
from egx_financial_web.etl import stockanalysis
from egx_financial_web.etl.models import ErrorKind, StatementType

from .test_persistence import CASH, EXACT, NOW, Q4, _fixture

POLICY = RefreshPolicy(60, 180, 30, 60)


def make_capture(*, age=0, failures=()):
    timestamp = NOW - timedelta(seconds=age)
    capture = _fixture(failures=failures, observed=timestamp)
    run = uuid4()
    pointers = tuple(
        CurrentStatement(item.statement_type, index, run, timestamp, frozenset({Q4}))
        for index, item in enumerate(capture.statements)
        if item.success
    )
    return ServingState(NOW, current=pointers, accepted_run_id=run), HydratedRun(capture, {})


def metric(response, key):
    return next(series for series in response.analysis.metrics if series.metric == key).points[0]


def test_fresh_normalizes_and_preserves_values_and_units():
    state, hydrated = make_capture()
    read_state = Mock(return_value=state)
    refresh_call = Mock(side_effect=AssertionError("fresh data must skip refresh"))
    service = DashboardService(
        POLICY, read_state=read_state, hydrate=lambda _: hydrated, refresh=refresh_call
    )
    result = dashboard_response(service.get_company_dashboard(" egx ", " swdy "))
    read_state.assert_called_once_with("EGX", "SWDY")
    refresh_call.assert_not_called()
    assert result.data_status.cache_outcome == "hit"
    assert result.data_status.freshness == "fresh"
    assert metric(result, "free_cash_flow").value == "1124"
    margin = metric(result, "operating_margin")
    assert margin.value.startswith("0.075")
    assert margin.unit.kind == "ratio"
    income = result.statements[StatementType.INCOME_STATEMENT]
    sources = {line.source_label: line.points[0] for line in income.other_reported_lines}
    assert sources["Exact fixture amount"].value == str(EXACT)
    assert sources["Zero fixture amount"].value == "0"
    assert sources["Missing fixture amount"].value is None
    assert sources["Missing fixture amount"].reason == "missing_input"


@pytest.mark.parametrize(
    ("market", "ticker", "code"),
    [
        (" " * 17, "SWDY", "invalid_market"),
        ("NASDAQ", "SWDY", "unsupported_market"),
        ("EGX", "X?Y", "invalid_ticker"),
        ("EGX", "a" * 33, "invalid_ticker"),
    ],
)
def test_invalid_input_never_reads_or_refreshes(market, ticker, code):
    calls = Mock()
    service = DashboardService(POLICY, read_state=calls, refresh=calls)
    with pytest.raises(DashboardFailure) as error:
        service.get_company_dashboard(market, ticker)
    assert error.value.code == code
    calls.assert_not_called()


@pytest.mark.parametrize("cold", [False, True])
def test_refresh_success_rereads_and_hydrates_published_run(cold):
    state, hydrated = make_capture()
    stale, _ = make_capture(age=60)
    read_state = Mock(side_effect=[ServingState(NOW) if cold else stale, state])
    refresh_call = Mock(return_value=RefreshResult("success", state.accepted_run_id))
    hydrate = Mock(return_value=hydrated)
    service = DashboardService(POLICY, read_state=read_state, refresh=refresh_call, hydrate=hydrate)
    result = service.get_company_dashboard("EGX", "SWDY")
    assert result.cache_outcome == "refreshed"
    refresh_call.assert_called_once_with("EGX", "SWDY", policy=POLICY, trigger="request")
    hydrate.assert_called_once_with(state.accepted_run_id)


@pytest.mark.parametrize("status", ["failed", "cooldown", "in_progress"])
def test_stale_fallback(status):
    state, hydrated = make_capture(age=60)
    state = replace(state, refresh_in_progress=status == "in_progress")
    refresh_call = Mock(return_value=RefreshResult(status))
    service = DashboardService(
        POLICY, read_state=lambda *_: state, hydrate=lambda _: hydrated, refresh=refresh_call
    )
    result = dashboard_response(service.get_company_dashboard("EGX", "SWDY"))
    assert result.data_status.cache_outcome == "fallback"
    assert result.data_status.freshness == "stale"
    assert result.data_status.refresh_in_progress is (status == "in_progress")
    assert refresh_call.call_count == (0 if status == "in_progress" else 1)


@pytest.mark.parametrize(
    ("status", "failure", "code"),
    [
        ("failed", ("http", 503), "provider_unavailable"),
        ("failed", ("timeout", None), "provider_timeout"),
        ("failed", ("parse", None), "invalid_provider_response"),
        ("failed", ("http", 404), "no_usable_financial_data"),
        ("cooldown", ("transport", None), "refresh_deferred"),
        ("in_progress", ("transport", None), "refresh_in_progress"),
    ],
)
def test_cold_errors(status, failure, code):
    state = ServingState(
        NOW,
        last_attempt=RefreshAttempt(NOW, status, (failure,)),
        refresh_in_progress=status == "in_progress",
    )
    refresh_call = Mock(return_value=RefreshResult(status))
    service = DashboardService(POLICY, read_state=lambda *_: state, refresh=refresh_call)
    with pytest.raises(DashboardFailure) as error:
        service.get_company_dashboard("EGX", "SWDY")
    assert error.value.code == code


def test_partial_retains_old_statement_without_using_it_for_metrics():
    old, old_capture = make_capture(age=180)
    new, new_capture = make_capture(failures=(CASH,))
    cash = next(item for item in old.current if item.statement_type == CASH)
    state = replace(new, current=(*new.current, cash))
    reads = Mock(side_effect=(old, state))
    captures = {old.accepted_run_id: old_capture, new.accepted_run_id: new_capture}
    service = DashboardService(
        POLICY,
        read_state=reads,
        hydrate=captures.get,
        refresh=lambda *_, **__: RefreshResult("partial_success", new.accepted_run_id),
    )
    result = dashboard_response(service.get_company_dashboard("EGX", "SWDY"))
    assert result.statements[CASH].retained
    assert result.statements[CASH].source.retrieved_at == cash.retrieved_at
    assert result.statements[CASH].series
    assert CASH not in result.analysis.included_statements
    assert metric(result, "free_cash_flow").value is None
    assert metric(result, "free_cash_flow").reason == "missing_input"


def test_adapter_covers_only_attempts_that_fit_deadline(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(stockanalysis, "monotonic", lambda: clock[0])
    session = Mock()
    fake_session = Mock()
    fake_session.return_value.__enter__ = Mock(return_value=session)
    fake_session.return_value.__exit__ = Mock()
    monkeypatch.setattr(stockanalysis.requests, "Session", fake_session)

    def get(*_, timeout, **__):
        clock[0] += 1 if session.get.call_count == 1 else timeout
        return Mock(status_code=200, text="")

    session.get.side_effect = get
    income = _fixture().statements[0]
    monkeypatch.setattr(stockanalysis, "_parse_statement", lambda *_: income)
    result = stockanalysis.acquire("EGX", "egx", "SWDY", deadline=104)
    assert [statement.success for statement in result.statements] == [True, False, False]
    assert [failure.kind for failure in result.errors] == [ErrorKind.TIMEOUT] * 2
    assert [call.kwargs["timeout"] for call in session.get.call_args_list] == [4, 3]


def test_refresh_reserves_publication_budget_and_skips_expired_acquisition(monkeypatch):
    claim = Claim(uuid4(), 1, "EGX", "SWDY")
    times = iter((100.0, 126.0))
    monkeypatch.setattr(refresh, "monotonic", lambda: next(times))
    monkeypatch.setattr(refresh, "claim_refresh", lambda *_, **__: claim)
    failure = Mock(return_value=RefreshResult("failed"))
    monkeypatch.setattr(refresh, "_failed", failure)
    acquire = Mock()
    assert refresh.refresh_company("EGX", "SWDY", policy=POLICY, acquire=acquire).status == "failed"
    acquire.assert_not_called()
    assert failure.call_args.args[:2] == (claim, "timeout")


@pytest.mark.parametrize("lease,deadline", [(33, 30), (180, 5)])
def test_invalid_lease_deadline(lease, deadline):
    with pytest.raises(ValueError, match="publication time"):
        RefreshPolicy(60, lease, deadline)


def test_refresh_propagates_budget_and_publishes_partial_timeout(monkeypatch):
    claim = Claim(uuid4(), 1, "EGX", "SWDY")
    monkeypatch.setattr(refresh, "monotonic", lambda: 100.0)
    monkeypatch.setattr(refresh, "claim_refresh", lambda *_, **__: claim)
    acquired = _fixture(failures=(CASH,))
    cash = next(item for item in acquired.statements if item.statement_type == CASH)
    timed_out = replace(cash, error=replace(cash.error, kind=ErrorKind.TIMEOUT))
    acquire = Mock(
        return_value=replace(
            acquired,
            statements=tuple(
                timed_out if item.statement_type == CASH else item for item in acquired.statements
            ),
        )
    )
    publish = Mock(return_value=RefreshResult("partial_success", claim.run_id))
    monkeypatch.setattr(refresh, "acquire_financials", acquire)
    monkeypatch.setattr(refresh, "publish_refresh", publish)

    result = refresh.refresh_company("EGX", "SWDY", policy=POLICY)

    assert result.status == "partial_success"
    acquire.assert_called_once_with("EGX", "SWDY", deadline=125)
    assert publish.call_args.kwargs["deadline"] == 130
    outcomes = publish.call_args.args[2]
    assert outcomes[StatementType.INCOME_STATEMENT].publication == "accepted"
    assert outcomes[CASH].publication == "skipped"
    assert outcomes[CASH].error.code == "timeout"
