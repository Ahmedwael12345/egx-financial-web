"""Public market and ticker entry point."""

import re

from . import stockanalysis
from .models import AcquisitionResult

_MARKET_PATHS = {"EGX": "egx"}
_TICKER = re.compile(r"[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*")


class CompanyInputError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def normalize_company(market: str, ticker: str) -> tuple[str, str]:
    """Validate the company identifier shared by acquisition and persistence."""
    if not isinstance(market, str):
        raise TypeError("Market must be text. Supported market: EGX.")
    market = market.strip().upper()
    if market not in _MARKET_PATHS:
        raise CompanyInputError("unsupported_market", "Supported market: EGX.")

    if not isinstance(ticker, str):
        raise TypeError("Ticker must be text.")
    ticker = ticker.strip()
    if not _TICKER.fullmatch(ticker):
        raise CompanyInputError(
            "invalid_ticker",
            "Ticker must contain ASCII letters or digits, with optional dots or hyphens.",
        )

    return market, ticker.upper()


def acquire_financials(
    market: str, ticker: str, *, deadline: float | None = None
) -> AcquisitionResult:
    """Return the quarterly StockAnalysis statements for an EGX ticker."""
    market, ticker = normalize_company(market, ticker)
    if deadline is None:
        return stockanalysis.acquire(market, _MARKET_PATHS[market], ticker)
    return stockanalysis.acquire(market, _MARKET_PATHS[market], ticker, deadline=deadline)
