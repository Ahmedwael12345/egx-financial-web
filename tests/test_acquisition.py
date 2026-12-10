from unittest.mock import Mock

import pytest

from egx_financial_web.etl import acquire_financials, acquisition


@pytest.mark.parametrize(("market", "ticker"), [("EGX", "SWDY"), (" egx ", " swdy ")])
def test_normalizes_supported_market_and_ticker(monkeypatch, market, ticker):
    provider = Mock()
    monkeypatch.setattr(acquisition.stockanalysis, "acquire", provider)

    assert acquire_financials(market, ticker) is provider.return_value
    provider.assert_called_once_with("EGX", "egx", "SWDY")


@pytest.mark.parametrize("market", ["US", ""])
def test_rejects_unsupported_market_without_network(monkeypatch, market):
    provider = Mock()
    monkeypatch.setattr(acquisition.stockanalysis, "acquire", provider)

    with pytest.raises(ValueError, match="Supported market: EGX"):
        acquire_financials(market, "SWDY")

    provider.assert_not_called()


@pytest.mark.parametrize("ticker", ["", "  ", "../SWDY", "SW/DY", "SW?DY", "SW%44Y", "ＳＷＤＹ"])
def test_rejects_unsafe_ticker_without_network(monkeypatch, ticker):
    provider = Mock()
    monkeypatch.setattr(acquisition.stockanalysis, "acquire", provider)

    with pytest.raises(ValueError, match="Ticker must contain"):
        acquire_financials("EGX", ticker)

    provider.assert_not_called()


@pytest.mark.parametrize(("market", "ticker"), [(None, "SWDY"), ("EGX", None)])
def test_rejects_non_text_inputs(market, ticker):
    with pytest.raises(TypeError, match="must be text"):
        acquire_financials(market, ticker)
