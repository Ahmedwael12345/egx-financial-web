"""Validate and normalize one acquisition while preserving provider observations."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from .models import (
    AcquisitionError,
    AcquisitionResult,
    FinancialTable,
    FinancialValue,
    PageMetadata,
    StatementType,
    ValueKind,
    ValueStatus,
)


@dataclass(frozen=True, slots=True)
class SilverStatement:
    index: int
    statement_type: StatementType
    source_url: str
    periods: tuple[date, ...]
    metadata: PageMetadata
    warnings: tuple[str, ...]
    error: AcquisitionError | None


@dataclass(frozen=True, slots=True)
class SourcePosition:
    statement_index: int
    table_index: int
    section: str | None
    row_index: int
    period_end: date | None


@dataclass(frozen=True, slots=True)
class SilverObservation:
    market: str
    ticker: str
    statement: SilverStatement
    position: SourcePosition
    source_label: str
    normalized_label: str
    measurement: FinancialValue


@dataclass(frozen=True, slots=True)
class QualityIssue:
    code: str
    severity: Literal["info", "warning", "error"]
    message: str
    statement_type: StatementType | None = None
    positions: tuple[SourcePosition, ...] = ()


@dataclass(frozen=True, slots=True)
class SilverFinancialDataset:
    market: str
    ticker: str
    provider: str
    retrieved_at: datetime
    statements: tuple[SilverStatement, ...]
    observations: tuple[SilverObservation, ...]
    issues: tuple[QualityIssue, ...]
    source_errors: tuple[AcquisitionError, ...]


def _validate_observation(
    observation: SilverObservation, periods: set[date], issues: list[QualityIssue]
) -> None:
    position = observation.position
    measurement = observation.measurement
    statement_type = observation.statement.statement_type
    context = (statement_type, (position,))

    if position.period_end is None:
        issues.append(
            QualityIssue("invalid_period", "error", "Expected a reporting date.", *context)
        )
    elif position.period_end not in periods:
        issues.append(
            QualityIssue(
                "unexpected_period",
                "error",
                "Date is absent from the source table periods.",
                *context,
            )
        )
    if not observation.normalized_label:
        issues.append(
            QualityIssue("empty_label", "warning", "The source account label is blank.", *context)
        )

    if measurement.status is ValueStatus.MISSING:
        issues.append(
            QualityIssue("missing_value", "info", "The source did not report a value.", *context)
        )
    elif measurement.status is ValueStatus.UNPARSEABLE:
        issues.append(
            QualityIssue(
                "unparseable_value", "warning", "The source value could not be parsed.", *context
            )
        )

    if measurement.status is ValueStatus.PARSED:
        valid = (
            isinstance(measurement.value, Decimal)
            and measurement.value.is_finite()
            and isinstance(measurement.kind, ValueKind)
        )
    else:
        valid = (
            measurement.status in (ValueStatus.MISSING, ValueStatus.UNPARSEABLE)
            and measurement.value is None
            and measurement.kind is None
        )
    if not valid:
        issues.append(
            QualityIssue(
                "inconsistent_value",
                "error",
                "The value or kind contradicts its parsing status.",
                *context,
            )
        )


def _observe_table(
    acquisition: AcquisitionResult,
    statement: SilverStatement,
    table: FinancialTable,
    issues: list[QualityIssue],
) -> list[SilverObservation]:
    periods = {period for period in table.periods if type(period) is date}
    if not periods or len(periods) != len(table.periods):
        issues.append(
            QualityIssue(
                "invalid_table_periods",
                "error",
                f"Table {table.table_index} has absent, invalid, or duplicate reporting dates.",
                statement.statement_type,
            )
        )
    observations = []
    for row in table.rows:
        normalized_label = " ".join(row.source_label.split()).casefold()
        for measurement in row.values:
            period = measurement.period_end
            position = SourcePosition(
                statement.index,
                table.table_index,
                table.heading,
                row.row_index,
                period if type(period) is date else None,
            )
            observation = SilverObservation(
                acquisition.market,
                acquisition.ticker,
                statement,
                position,
                row.source_label,
                normalized_label,
                measurement,
            )
            observations.append(observation)
            _validate_observation(observation, periods, issues)
    return observations


def _report_duplicates(observations: list[SilverObservation], issues: list[QualityIssue]) -> None:
    candidates: dict[tuple[StatementType, str, date], list[SourcePosition]] = defaultdict(list)
    for observation in observations:
        period = observation.position.period_end
        if period is not None and observation.normalized_label:
            key = (observation.statement.statement_type, observation.normalized_label, period)
            candidates[key].append(observation.position)

    for (statement_type, label, period), positions in candidates.items():
        if len(positions) > 1:
            issues.append(
                QualityIssue(
                    "duplicate_candidate",
                    "warning",
                    f"{len(positions)} occurrences of {label!r} for {period.isoformat()} were preserved.",
                    statement_type,
                    tuple(positions),
                )
            )


def _report_metadata_conflicts(
    statements: list[SilverStatement], issues: list[QualityIssue]
) -> None:
    for field in ("currency", "scale", "fiscal_year"):
        evidence = [
            (statement.statement_type, value)
            for statement in statements
            if statement.error is None and (value := getattr(statement.metadata, field))
        ]
        if len({value.casefold() for _, value in evidence}) > 1:
            detail = ", ".join(f"{statement}: {value}" for statement, value in evidence)
            issues.append(
                QualityIssue(
                    "metadata_conflict", "warning", f"Reported {field} differs ({detail})."
                )
            )


def to_silver(acquisition: AcquisitionResult) -> SilverFinancialDataset:
    """Return normalized observations and quality issues for the supplied acquisition."""
    issues: list[QualityIssue] = []
    statements: list[SilverStatement] = []
    observations: list[SilverObservation] = []
    if not acquisition.market.strip() or not acquisition.ticker.strip():
        issues.append(QualityIssue("missing_identity", "error", "Market and ticker are required."))

    counts = Counter(result.statement_type for result in acquisition.statements)
    for statement_type in StatementType:
        if statement_type not in counts:
            issues.append(
                QualityIssue(
                    "statement_missing",
                    "warning",
                    "The acquisition omitted this statement.",
                    statement_type,
                )
            )

    for index, result in enumerate(acquisition.statements):
        statement_type = result.statement_type
        periods = tuple(
            sorted(
                {
                    period
                    for table in result.tables
                    for period in table.periods
                    if type(period) is date
                }
            )
        )
        statement = SilverStatement(
            index,
            statement_type,
            result.source_url,
            periods,
            result.metadata,
            result.warnings,
            result.error,
        )
        statements.append(statement)
        if not isinstance(statement_type, StatementType):
            issues.append(
                QualityIssue(
                    "unknown_statement",
                    "error",
                    f"Unknown statement type {statement_type!r}.",
                    statement_type,
                )
            )
        if counts[statement_type] > 1:
            issues.append(
                QualityIssue(
                    "duplicate_statement",
                    "warning",
                    f"Repeated statement at index {index}.",
                    statement_type,
                )
            )

        if result.error is not None:
            issues.append(
                QualityIssue("statement_failed", "error", result.error.message, statement_type)
            )
            if result.tables or result.error.statement_type != statement_type:
                issues.append(
                    QualityIssue(
                        "inconsistent_statement",
                        "error",
                        "The failed statement contains tables or an error for another statement.",
                        statement_type,
                    )
                )

        before = len(observations)
        for table in result.tables:
            observations.extend(_observe_table(acquisition, statement, table, issues))
        if result.success and len(observations) == before:
            issues.append(
                QualityIssue(
                    "statement_empty",
                    "warning",
                    "The successful statement has no observations.",
                    statement_type,
                )
            )

    _report_duplicates(observations, issues)
    _report_metadata_conflicts(statements, issues)
    return SilverFinancialDataset(
        acquisition.market,
        acquisition.ticker,
        acquisition.provider,
        acquisition.retrieved_at,
        tuple(statements),
        tuple(observations),
        tuple(issues),
        acquisition.errors,
    )
