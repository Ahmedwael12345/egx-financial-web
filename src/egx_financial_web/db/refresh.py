"""Claim, acquire, validate, and publish a refresh."""

import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from time import monotonic

import psycopg

from ..etl.acquisition import acquire_financials
from ..etl.models import AcquisitionError, AcquisitionResult, ErrorKind, StatementType
from ..etl.silver import to_silver
from .repository import (
    Claim,
    LeaseLost,
    RefreshResult,
    StatementOutcome,
    StoredError,
    claim_refresh,
    publish_refresh,
)
from .snapshots import PROVIDER_NAME, snapshot

_PUBLICATION_SECONDS = 5


class PublicationFailed(RuntimeError):
    """Publication did not complete and its transaction was rolled back."""


@dataclass(frozen=True, slots=True)
class RefreshPolicy:
    ttl_seconds: int
    lease_seconds: int
    deadline_seconds: int | None = None
    cooldown_seconds: int = 0

    @classmethod
    def from_environment(cls) -> "RefreshPolicy":
        try:
            return cls(
                int(os.environ["CACHE_TTL_SECONDS"]), int(os.environ["REFRESH_LEASE_SECONDS"])
            )
        except (KeyError, ValueError):
            raise ValueError(
                "Set CACHE_TTL_SECONDS and REFRESH_LEASE_SECONDS to positive integers."
            ) from None

    def __post_init__(self) -> None:
        if self.ttl_seconds <= 0 or self.lease_seconds <= 0:
            raise ValueError("Cache TTL and refresh lease must be positive.")
        if self.cooldown_seconds < 0:
            raise ValueError("Refresh retry cooldown cannot be negative.")
        deadline = self.deadline_seconds
        if deadline is not None and not (
            _PUBLICATION_SECONDS < deadline < self.lease_seconds - _PUBLICATION_SECONDS
        ):
            raise ValueError(
                "Refresh deadline must allow publication time and fit within the lease."
            )


def sanitize_error(error: AcquisitionError) -> StoredError:
    if error.kind is ErrorKind.HTTP:
        status = error.http_status
        if not isinstance(status, int) or not 100 <= status <= 599:
            status = None
        return StoredError(
            "http",
            "Provider returned an unsuccessful HTTP response.",
            status in (429, 500, 502, 503, 504) if status is not None else None,
            status,
        )
    if error.kind is ErrorKind.TIMEOUT:
        return StoredError("timeout", "Provider acquisition timed out.", True)
    if error.kind is ErrorKind.TRANSPORT:
        return StoredError("transport", "Provider transport failed.")
    return StoredError("parse", "Provider statement could not be parsed.", False)


def prepare_outcomes(
    acquisition: AcquisitionResult,
) -> dict[StatementType, StatementOutcome]:
    silver = to_silver(acquisition)
    groups = {}
    for kind in StatementType:
        results = [
            statement for statement in acquisition.statements if statement.statement_type == kind
        ]
        if len(results) != 1:
            groups[kind] = StatementOutcome(
                "skipped",
                "skipped",
                None,
                0,
                {},
                StoredError("statement_count", "Expected one provider statement.", False),
            )
            continue
        statement = results[0]
        counts = Counter(issue.code for issue in silver.issues if issue.statement_type == kind)
        if statement.warnings:
            counts["provider_warning"] = len(statement.warnings)
        quality = dict(counts)
        count = sum(len(row.values) for table in statement.tables for row in table.rows)
        if statement.error is not None:
            groups[kind] = StatementOutcome(
                "failed", "skipped", None, count, quality, sanitize_error(statement.error)
            )
            continue
        try:
            if any(
                issue.severity == "error" and issue.statement_type == kind
                for issue in silver.issues
            ):
                raise ValueError("Invalid Silver structure.")
            content = snapshot(statement, acquisition.ticker)
        except ValueError:
            groups[kind] = StatementOutcome(
                "succeeded",
                "rejected",
                None,
                count,
                quality,
                StoredError("invalid_statement", "Statement failed publication validation.", False),
            )
        else:
            groups[kind] = StatementOutcome("succeeded", "accepted", content, count, quality)
    return groups


def _failed(claim: Claim, code: str, message: str) -> RefreshResult:
    outcomes = {kind: StatementOutcome("skipped", "skipped", None, 0, {}) for kind in StatementType}
    return publish_refresh(claim, None, outcomes, StoredError(code, message))


def refresh_company(
    market: str,
    ticker: str,
    *,
    policy: RefreshPolicy | None = None,
    acquire: Callable[[str, str], AcquisitionResult] | None = None,
    force: bool = False,
    trigger: str = "manual",
) -> RefreshResult:
    """Refresh the quarterly source if stale, with no connection held across acquisition."""
    if policy is None:
        policy = RefreshPolicy.from_environment()
    deadline = None if policy.deadline_seconds is None else monotonic() + policy.deadline_seconds
    claim = claim_refresh(
        market,
        ticker,
        ttl_seconds=policy.ttl_seconds,
        lease_seconds=policy.lease_seconds,
        cooldown_seconds=policy.cooldown_seconds,
        force=force,
        trigger=trigger,
    )
    if isinstance(claim, RefreshResult):
        return claim
    if deadline is not None and monotonic() >= deadline - _PUBLICATION_SECONDS:
        return _failed(claim, "timeout", "Refresh acquisition budget expired.")
    try:
        acquisition = (
            acquire_financials(
                claim.market,
                claim.ticker,
                deadline=None if deadline is None else deadline - _PUBLICATION_SECONDS,
            )
            if acquire is None
            else acquire(claim.market, claim.ticker)
        )
    except TimeoutError:
        return _failed(claim, "timeout", "Refresh acquisition timed out.")
    except (OSError, RuntimeError, ValueError):
        return _failed(
            claim, "acquisition_failed", "Acquisition failed before returning statements."
        )
    if (
        not isinstance(acquisition, AcquisitionResult)
        or (acquisition.market, acquisition.ticker, acquisition.provider)
        != (claim.market, claim.ticker, PROVIDER_NAME)
        or not isinstance(acquisition.retrieved_at, datetime)
        or acquisition.retrieved_at.utcoffset() is None
    ):
        return _failed(
            claim, "invalid_acquisition", "Acquisition identity or timestamp is invalid."
        )
    try:
        outcomes = prepare_outcomes(acquisition)
    except (TypeError, ValueError):
        return _failed(claim, "invalid_acquisition", "Acquisition statements were malformed.")
    try:
        if deadline is None:
            return publish_refresh(claim, acquisition.retrieved_at, outcomes)
        if monotonic() >= deadline:
            return _failed(claim, "timeout", "Refresh execution budget expired.")
        return publish_refresh(claim, acquisition.retrieved_at, outcomes, deadline=deadline)
    except TimeoutError:
        return _failed(claim, "timeout", "Refresh publication budget expired.")
    except psycopg.Error as error:
        try:
            _failed(claim, "publication_failed", "Publication rolled back.")
        except (psycopg.Error, LeaseLost):
            # The recorded lease allows recovery when the connection or claim is unavailable.
            pass
        if isinstance(error, (psycopg.OperationalError, psycopg.InterfaceError)):
            raise
        raise PublicationFailed(
            "Financial refresh publication failed and was rolled back."
        ) from None
