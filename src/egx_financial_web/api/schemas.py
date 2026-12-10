"""Public dashboard models and conversion from financial domain data."""

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

from ..analytics.models import FinancialResult, Period, Reason, Unit
from ..etl.gold import EvidenceConfidence
from ..etl.models import StatementType, ValueStatus
from .service import CacheOutcome, Dashboard


class CompanyResponse(BaseModel):
    market: str
    ticker: str
    display_name: str | None


class AttemptResponse(BaseModel):
    started_at: datetime
    status: str


class DataStatusResponse(BaseModel):
    coverage: Literal["complete", "partial"]
    freshness: Literal["fresh", "stale"]
    cache_outcome: CacheOutcome
    refresh_in_progress: bool
    last_attempt: AttemptResponse | None
    last_accepted_at: datetime


class SourceResponse(BaseModel):
    provider: str
    url: str
    retrieved_at: datetime


class PeriodResponse(BaseModel):
    start: date | None
    end: date
    basis: Literal["standalone_quarter", "point_in_time", "ttm", "unknown"]


class UnitResponse(BaseModel):
    kind: str
    currency: str | None
    scale: str | None


class PointResponse(BaseModel):
    period: PeriodResponse
    unit: UnitResponse
    value: str | None
    status: Literal["available", "unavailable"]
    reason: str | None
    confidence: EvidenceConfidence
    warnings: list[str]


class ReportedSeries(BaseModel):
    concept: str
    source_labels: list[str]
    points: list[PointResponse]


class OtherReportedSeries(BaseModel):
    source_label: str
    section: str | None
    table_index: int
    row_index: int
    points: list[PointResponse]


class StatementResponse(BaseModel):
    state: Literal["fresh", "stale", "missing"]
    retained: bool = False
    source: SourceResponse | None = None
    series: list[ReportedSeries] = []
    other_reported_lines: list[OtherReportedSeries] = []


class MetricSeries(BaseModel):
    metric: str
    definition_version: str
    points: list[PointResponse]


class AnalysisResponse(BaseModel):
    retrieved_at: datetime
    included_statements: list[StatementType]
    metrics: list[MetricSeries]


class WarningResponse(BaseModel):
    code: str
    count: int
    statement: StatementType | None = None


class DashboardResponse(BaseModel):
    company: CompanyResponse
    data_status: DataStatusResponse
    statements: dict[StatementType, StatementResponse]
    analysis: AnalysisResponse
    warnings: list[WarningResponse]


class HealthResponse(BaseModel):
    status: Literal["ok", "ready"]


class ErrorDetail(BaseModel):
    code: str
    message: str
    retryable: bool
    request_id: str
    field: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


def _point(
    period: Period,
    unit: Unit,
    value: Decimal | None,
    reason: str | None,
    confidence: EvidenceConfidence,
    warnings: tuple[str, ...] = (),
) -> PointResponse:
    return PointResponse(
        period=PeriodResponse(start=period.start, end=period.end, basis=period.basis),
        unit=UnitResponse(kind=unit.kind, currency=unit.currency, scale=unit.scale),
        value=format(value, "f") if value is not None else None,
        status="available" if value is not None else "unavailable",
        reason=reason,
        confidence=confidence,
        warnings=list(warnings),
    )


def _financial_point(result: FinancialResult) -> PointResponse:
    return _point(
        result.period, result.unit, result.value, result.reason, result.confidence, result.warnings
    )


def _statement(dashboard: Dashboard, pointer) -> StatementResponse:
    capture = dashboard.captures[pointer.run_id]
    kind = pointer.statement_type
    statement = next(item for item in capture.gold.silver.statements if item.statement_type == kind)
    observations = {
        item.source.position: item
        for item in capture.gold.observations
        if item.source.statement.statement_type == kind
    }
    canonical = defaultdict(list)
    labels = defaultdict(dict)
    for result in capture.reported:
        source_labels = [
            observations[item.position].source.source_label
            for item in result.inputs
            if item.position in observations
        ]
        if source_labels:
            canonical[result.concept].append(_financial_point(result))
            labels[result.concept].update(dict.fromkeys(source_labels))

    other = defaultdict(list)
    for item in observations.values():
        if item.concept is not None:
            continue
        source = item.source
        position = source.position
        measurement = source.measurement
        reason = {
            ValueStatus.MISSING: Reason.MISSING_INPUT,
            ValueStatus.UNPARSEABLE: Reason.INVALID_INPUT,
        }.get(measurement.status)
        other[
            (position.table_index, position.row_index, position.section, source.source_label)
        ].append(
            _point(
                Period(measurement.period_end, item.period.basis),
                Unit(item.unit_kind, item.currency_evidence, item.scale_evidence),
                measurement.value,
                reason,
                item.period.confidence,
            )
        )
    return StatementResponse(
        state="fresh" if pointer.is_fresh(dashboard.state.now, dashboard.ttl_seconds) else "stale",
        retained=pointer.run_id != dashboard.state.accepted_run_id,
        source=SourceResponse(
            provider=capture.gold.silver.provider,
            url=statement.source_url,
            retrieved_at=pointer.retrieved_at,
        ),
        series=[
            ReportedSeries(
                concept=key,
                source_labels=list(labels[key]),
                points=sorted(points, key=lambda point: point.period.end),
            )
            for key, points in sorted(canonical.items())
        ],
        other_reported_lines=[
            OtherReportedSeries(
                table_index=table,
                row_index=row,
                section=section,
                source_label=label,
                points=sorted(points, key=lambda point: point.period.end),
            )
            for (table, row, section, label), points in other.items()
        ],
    )


def dashboard_response(dashboard: Dashboard) -> DashboardResponse:
    state = dashboard.state
    capture = dashboard.analysis
    captured = capture.gold.silver
    statements = {kind: StatementResponse(state="missing") for kind in StatementType}
    warnings = Counter()
    for pointer in state.current:
        kind = pointer.statement_type
        response = _statement(dashboard, pointer)
        statements[kind] = response
        if response.retained:
            warnings[("retained_statement", kind)] += 1
        for issue in dashboard.captures[pointer.run_id].gold.issues:
            if issue.statement_type == kind and issue.code in {
                "ambiguous_mapping",
                "duplicate_canonical_candidate",
            }:
                warnings[(issue.code, kind)] += 1

    included = [item.statement_type for item in captured.statements if item.error is None]
    if len(included) < len(StatementType) or len(state.current) < len(StatementType):
        warnings[("partial_coverage", None)] += 1
    if dashboard.cache_outcome == "fallback":
        warnings[("stale_fallback", None)] += 1
    if state.last_attempt:
        for code, _ in state.last_attempt.failures:
            if code == "coverage_regression":
                warnings[("coverage_rejection", None)] += 1

    metrics = defaultdict(list)
    for metric in capture.metrics:
        metrics[(metric.metric, metric.definition_version)].append(_financial_point(metric))
        if "known_annual_reconciliation_difference" in metric.warnings:
            warnings[("known_annual_reconciliation_difference", None)] += 1

    return DashboardResponse(
        company=CompanyResponse(
            market=dashboard.market, ticker=dashboard.ticker, display_name=state.display_name
        ),
        data_status=DataStatusResponse(
            coverage="complete" if len(state.current) == len(StatementType) else "partial",
            freshness="fresh"
            if all(item.state == "fresh" for item in statements.values())
            else "stale",
            cache_outcome=dashboard.cache_outcome,
            refresh_in_progress=state.refresh_in_progress,
            last_attempt=AttemptResponse(
                started_at=state.last_attempt.started_at, status=state.last_attempt.status
            )
            if state.last_attempt
            else None,
            last_accepted_at=captured.retrieved_at,
        ),
        statements=statements,
        analysis=AnalysisResponse(
            retrieved_at=captured.retrieved_at,
            included_statements=included,
            metrics=[
                MetricSeries(
                    metric=metric,
                    definition_version=version,
                    points=sorted(points, key=lambda point: point.period.end),
                )
                for (metric, version), points in sorted(metrics.items())
            ],
        ),
        warnings=[
            WarningResponse(code=code, statement=kind, count=count)
            for (code, kind), count in sorted(
                warnings.items(), key=lambda item: (item[0][0], item[0][1] or "")
            )
        ],
    )
