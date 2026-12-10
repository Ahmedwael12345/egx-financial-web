from datetime import UTC, date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
from curl_cffi import CurlECode, requests

from egx_financial_web.etl import acquire_financials, stockanalysis
from egx_financial_web.etl.models import (
    ErrorKind,
    PageMetadata,
    StatementType,
    ValueKind,
    ValueStatus,
)

BASE = "https://stockanalysis.com/quote/egx/SWDY/financials"
NAMES = ("Income Statement", "Balance Sheet", "Cash Flow Statement")
PATHS = ("income-statement", "balance-sheet", "cash-flow-statement")
PERIOD = date(2026, 6, 30)


def _page(name, tables, description=""):
    return f"<html><body><main><h1>EGX:SWDY {name}</h1><p>{description}</p>{tables}</main></body></html>"


def _response(status=200, name=NAMES[0], *, body=None, headers=None):
    table = """
    <table>
      <thead>
        <tr><th>Fiscal Quarter</th><th>Q2 2026</th></tr>
        <tr><th>Period Ending</th><th><div>Jun '26</div><div>Jun 30, 2026</div></th></tr>
      </thead>
      <tbody><tr><td>Revenue</td><td>0</td></tr></tbody>
    </table>
    """
    return SimpleNamespace(
        status_code=status, text=_page(name, table) if body is None else body, headers=headers or {}
    )


@pytest.fixture
def transport(monkeypatch):
    session_class = MagicMock()
    session = session_class.return_value.__enter__.return_value
    monkeypatch.setattr(stockanalysis.requests, "Session", session_class)
    sleeper = MagicMock()
    monkeypatch.setattr(stockanalysis, "sleep", sleeper)
    return session_class, session, sleeper


def test_reuses_session_and_requests_verified_quarterly_urls(transport):
    session_class, session, sleeper = transport
    session.get.side_effect = [_response(name=name) for name in NAMES]

    result = acquire_financials("EGX", "SWDY")

    assert (result.market, result.ticker, result.provider) == ("EGX", "SWDY", "StockAnalysis")
    assert result.retrieved_at.tzinfo is UTC
    assert result.errors == ()
    assert tuple(statement.statement_type for statement in result.statements) == tuple(
        StatementType
    )
    assert all(
        statement.success and statement.periods == (PERIOD,) for statement in result.statements
    )
    urls = [f"{BASE}/{path}/?p=quarterly" for path in PATHS]
    assert [statement.source_url for statement in result.statements] == urls
    assert session.get.call_args_list == [
        call(url, timeout=15, allow_redirects=False) for url in urls
    ]
    session_class.assert_called_once_with(impersonate="chrome120")
    session.headers.update.assert_called_once_with(stockanalysis._HEADERS)
    session_class.return_value.__exit__.assert_called_once()
    sleeper.assert_not_called()


def test_parses_multiple_tables_without_merging_duplicate_accounts():
    body = _page(
        "Balance Sheet",
        """
        <table><tr><th>News</th><th>Jun 30, 2026</th></tr><tr><td>Headline</td><td>1</td></tr></table>
        <h2>Current assets</h2>
        <table>
          <thead><tr>
            <th>Period Ending</th><th><span>Jun '26</span><span>Jun 30, 2026</span></th>
            <th>Comparison Dec 31, 2025</th><th>Mar 31, 2026</th><th>Jun 31, 2026</th>
          </tr></thead>
          <tbody>
            <tr><td> Cash &amp; Equivalents </td><td>1,432.123456789012345678</td><td>9</td><td>0</td></tr>
            <tr><td> Cash &amp; Equivalents </td><td>(1,000.2500)</td><td>9</td><td>12,34</td></tr>
            <tr><td>Another item</td><td>—</td></tr>
          </tbody>
        </table>
        <table>
          <caption>Other assets</caption>
          <tr><th>Period Ending</th><th>Dec 31, 2025</th></tr>
          <tr><td>Cash &amp; Equivalents</td><td>−4.25</td></tr>
          <tr><td>Growth</td><td> (8.5%) </td></tr>
        </table>
        """,
        "Financials in millions EGP. Fiscal year is January - December.",
    )
    statement = stockanalysis._parse_statement(
        body, StatementType.BALANCE_SHEET, "https://example.invalid", "EGX", "SWDY"
    )

    assert statement.success
    assert statement.metadata == PageMetadata("EGP", "millions", "January - December")
    assert statement.periods == (date(2025, 12, 31), date(2026, 3, 31), PERIOD)
    first, second = statement.tables
    assert (first.table_index, first.heading, second.table_index, second.heading) == (
        2,
        "Current assets",
        3,
        "Other assets",
    )
    assert first.rows[0].source_label == " Cash & Equivalents "
    assert first.rows[0].row_index != first.rows[1].row_index
    assert first.rows[0].values[0].value == Decimal("1432.123456789012345678")
    assert first.rows[0].values[1].value == Decimal(0)
    assert first.rows[0].values[1].status is ValueStatus.PARSED
    assert first.rows[1].values[0].value == Decimal("-1000.2500")
    assert first.rows[1].values[1].status is ValueStatus.UNPARSEABLE
    assert first.rows[1].values[1].raw == "12,34"
    assert first.rows[1].values[1].value is None
    assert first.rows[2].values[0].raw == "—"
    assert first.rows[2].values[1].raw is None
    assert all(value.status is ValueStatus.MISSING for value in first.rows[2].values)
    assert second.rows[0].values[0].value == Decimal("-4.25")
    percent = second.rows[1].values[0]
    assert (percent.raw, percent.kind, percent.value) == (
        " (8.5%) ",
        ValueKind.PERCENTAGE,
        Decimal("-8.5"),
    )
    assert any("3 occurrences preserved" in warning for warning in statement.warnings)
    assert any("dated columns without" in warning for warning in statement.warnings)


def test_metadata_does_not_use_quoted_price_currency_or_conflicting_units():
    description = "Price in USD. Financials in millions EGP. Financials in thousands EUR."
    statement = stockanalysis._parse_statement(
        _response().text.replace("<p></p>", f"<p>{description}</p>"),
        StatementType.INCOME_STATEMENT,
        "https://example.invalid",
        "EGX",
        "SWDY",
    )
    assert statement.success
    assert statement.metadata == PageMetadata()


@pytest.mark.parametrize("body", ["", "<h1>Wrong page</h1>", _page(NAMES[0], "<table></table>")])
def test_reports_missing_statement_or_invalid_html_and_preserves_other_results(transport, body):
    _, session, sleeper = transport
    session.get.side_effect = [
        _response(body=body),
        _response(name=NAMES[1]),
        _response(name=NAMES[2]),
    ]

    result = acquire_financials("EGX", "SWDY")

    assert [statement.success for statement in result.statements] == [False, True, True]
    assert result.errors[0].kind is ErrorKind.PARSE
    assert result.statements[1].metadata == PageMetadata()
    assert session.get.call_count == 3
    sleeper.assert_not_called()


def test_retries_transient_status_and_honors_retry_after(transport):
    _, session, sleeper = transport
    session.get.side_effect = [
        _response(429, headers={"Retry-After": "2"}),
        _response(),
        _response(name=NAMES[1]),
        _response(name=NAMES[2]),
    ]

    assert not acquire_financials("EGX", "SWDY").errors
    assert session.get.call_count == 4
    assert session.get.call_args_list[0] == session.get.call_args_list[1]
    sleeper.assert_called_once_with(2)


def test_bounds_timeout_retry_and_preserves_other_statements(transport):
    _, session, sleeper = transport
    session.get.side_effect = [
        _response(),
        _response(name=NAMES[1]),
        requests.exceptions.Timeout("Timed out"),
        requests.exceptions.Timeout("Timed out again"),
    ]

    result = acquire_financials("EGX", "SWDY")

    assert [statement.success for statement in result.statements] == [True, True, False]
    assert result.errors[0].kind is ErrorKind.TRANSPORT
    assert result.errors[0].statement_type is StatementType.CASH_FLOW_STATEMENT
    assert session.get.call_count == 4
    sleeper.assert_called_once_with(0.25)


@pytest.mark.parametrize(
    "first",
    [
        _response(404),
        _response(503, headers={"Retry-After": "600"}),
        requests.exceptions.SSLError("TLS failed", CurlECode.SSL_CONNECT_ERROR),
    ],
)
def test_does_not_retry_permanent_errors_or_retry_after_beyond_budget(transport, first):
    _, session, sleeper = transport
    session.get.side_effect = [first, _response(name=NAMES[1]), _response(name=NAMES[2])]

    result = acquire_financials("EGX", "SWDY")

    expected_status = getattr(first, "status_code", None)
    assert result.errors[0].http_status == expected_status
    assert result.errors[0].kind is (ErrorKind.HTTP if expected_status else ErrorKind.TRANSPORT)
    assert session.get.call_count == 3
    sleeper.assert_not_called()
