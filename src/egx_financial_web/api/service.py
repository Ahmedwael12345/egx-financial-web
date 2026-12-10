"""Orchestrate the persisted company dashboard independently of HTTP."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from ..analytics import analyze_financials
from ..analytics.models import CompanyAnalysis
from ..db import repository
from ..db.connection import TargetTimeouts, bounded_target
from ..db.refresh import RefreshPolicy, refresh_company
from ..etl import to_gold, to_silver
from ..etl.acquisition import CompanyInputError, normalize_company
from ..etl.models import StatementType

CacheOutcome = Literal["hit", "refreshed", "fallback"]


class DashboardFailure(Exception):
    def __init__(self, code: str, *, field: str | None = None, retry_after: int | None = None):
        super().__init__(code)
        self.code = code
        self.field = field
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Dashboard:
    market: str
    ticker: str
    state: repository.ServingState
    captures: dict[UUID, CompanyAnalysis]
    cache_outcome: CacheOutcome
    refresh_outcome: str | None
    ttl_seconds: int

    @property
    def analysis(self) -> CompanyAnalysis:
        return self.captures[self.state.accepted_run_id]


def _normalize(market: str, ticker: str) -> tuple[str, str]:
    if len(market) > 16 or not market.strip().isascii() or not market.strip().isalnum():
        raise DashboardFailure("invalid_market", field="market")
    if not ticker.strip() or len(ticker) > 32:
        raise DashboardFailure("invalid_ticker", field="ticker")
    try:
        return normalize_company(market, ticker)
    except CompanyInputError as error:
        field = "market" if error.code == "unsupported_market" else "ticker"
        raise DashboardFailure(error.code, field=field) from None


def _fully_fresh(state: repository.ServingState, ttl: int) -> bool:
    return len(state.current) == len(StatementType) and all(
        pointer.is_fresh(state.now, ttl) for pointer in state.current
    )


def _unusable(
    state: repository.ServingState, outcome: str | None, cooldown: int
) -> DashboardFailure:
    if state.refresh_in_progress:
        return DashboardFailure("refresh_in_progress", retry_after=2)
    if outcome == "cooldown":
        return DashboardFailure("refresh_deferred", retry_after=max(1, cooldown))
    failures = state.last_attempt.failures if state.last_attempt else ()
    codes = {code for code, _ in failures}
    if outcome == "lease_lost" or "timeout" in codes:
        return DashboardFailure("provider_timeout")
    if codes & {"acquisition_failed", "transport"} or any(
        code == "http" and (status == 429 or (status is not None and status >= 500))
        for code, status in failures
    ):
        return DashboardFailure("provider_unavailable")
    if codes & {"parse", "invalid_acquisition", "invalid_statement"}:
        return DashboardFailure("invalid_provider_response")
    return DashboardFailure("no_usable_financial_data")


@dataclass(frozen=True, slots=True)
class DashboardService:
    policy: RefreshPolicy
    timeouts: TargetTimeouts = field(default_factory=TargetTimeouts)
    read_state: Callable[[str, str], repository.ServingState] = repository.read_serving_state
    hydrate: Callable[[UUID], repository.HydratedRun | None] = repository.hydrate_run
    refresh: Callable[..., repository.RefreshResult] = refresh_company

    def get_company_dashboard(self, market: str, ticker: str) -> Dashboard:
        market, ticker = _normalize(market, ticker)
        with bounded_target(self.timeouts):
            return self._dashboard(market, ticker)

    def _dashboard(self, market: str, ticker: str) -> Dashboard:
        state = self.read_state(market, ticker)
        outcome = None
        cache: CacheOutcome = "hit"
        if not _fully_fresh(state, self.policy.ttl_seconds):
            if not state.refresh_in_progress:
                try:
                    result = self.refresh(market, ticker, policy=self.policy, trigger="request")
                    outcome = result.status
                except repository.LeaseLost:
                    outcome = "lease_lost"
                state = self.read_state(market, ticker)
            else:
                outcome = "in_progress"

            if outcome in {"success", "partial_success"}:
                cache = "refreshed"
            elif not _fully_fresh(state, self.policy.ttl_seconds):
                cache = "fallback"

        if not state.current:
            raise _unusable(state, outcome, self.policy.cooldown_seconds)
        if state.accepted_run_id is None:
            raise RuntimeError("Current statements require an accepted acquisition run.")

        run_ids = dict.fromkeys((state.accepted_run_id, *(item.run_id for item in state.current)))
        captures = {}
        for run_id in run_ids:
            hydrated = self.hydrate(run_id)
            if hydrated is None:
                raise RuntimeError("An accepted acquisition run could not be loaded.")
            captures[run_id] = analyze_financials(to_gold(to_silver(hydrated.acquisition)))

        return Dashboard(market, ticker, state, captures, cache, outcome, self.policy.ttl_seconds)
