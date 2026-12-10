"""Derive the MVP metrics from one Gold dataset without external I/O."""

from calendar import monthrange
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from decimal import ROUND_HALF_EVEN, Context, Decimal, DecimalException, localcontext
from types import MappingProxyType
from typing import Literal

from ..etl.account_mappings import REVIEWED_ACCOUNTS
from ..etl.account_mappings import CanonicalConcept as Concept
from ..etl.gold import (
    EvidenceConfidence,
    GoldFinancialDataset,
    GoldObservation,
    MappingConfidence,
    UnitKind,
)
from ..etl.gold import PeriodBasis as GoldBasis
from ..etl.models import ValueKind, ValueStatus
from .models import (
    CompanyAnalysis,
    FinancialResult,
    InputReference,
    Metric,
    MetricResult,
    Period,
    PeriodBasis,
    Reason,
    ReportedResult,
    Unit,
    WarningCode,
)

_EXPECTED_STATEMENTS = MappingProxyType(
    {concept: statement for (statement, _), concept in REVIEWED_ACCOUNTS.items()}
)
_GROWTH = (
    (Concept.REVENUE, Metric.REVENUE_YOY, Metric.REVENUE_QOQ),
    (Concept.OPERATING_INCOME, Metric.OPERATING_INCOME_YOY, Metric.OPERATING_INCOME_QOQ),
    (Concept.NET_INCOME, Metric.NET_INCOME_YOY, Metric.NET_INCOME_QOQ),
)
_TTM = (
    (Concept.REVENUE, Metric.TTM_REVENUE),
    (Concept.OPERATING_INCOME, Metric.TTM_OPERATING_INCOME),
    (Concept.NET_INCOME, Metric.TTM_NET_INCOME),
    (Concept.OPERATING_CASH_FLOW, Metric.TTM_OPERATING_CASH_FLOW),
)
_SCALES = frozenset({"units", "thousands", "millions", "billions", "trillions"})
_MONETARY = Unit(UnitKind.MONETARY_TOTAL)
_RATIO = Unit("ratio")


def _quarter_start(end: date) -> date | None:
    if end.month % 3 == 0 and end.day == monthrange(end.year, end.month)[1]:
        return end.replace(month=end.month - 2, day=1)
    return None


def _shift_quarter(end: date, offset: int) -> date:
    year, quarter = divmod(end.year * 4 + end.month // 3 - 1 + offset, 4)
    month = (quarter + 1) * 3
    return date(year, month, monthrange(year, month)[1])


def _audited_calendar(gold: GoldFinancialDataset) -> bool:
    source = gold.silver
    return (source.market, source.ticker, source.provider) == ("EGX", "SWDY", "StockAnalysis")


def _reported_index(
    gold: GoldFinancialDataset, audited_calendar: bool
) -> dict[tuple[Concept, date], ReportedResult]:
    groups: dict[tuple[Concept, date], list[GoldObservation]] = defaultdict(list)
    for item in gold.observations:
        if item.candidate_concept is not None and item.source.position.period_end is not None:
            groups[item.candidate_concept, item.source.position.period_end].append(item)

    source_errors = [issue for issue in gold.silver.issues if issue.severity == "error"]
    blocked_positions = {position for issue in source_errors for position in issue.positions}
    blocked_statements = {issue.statement_type for issue in source_errors if not issue.positions}
    reported = {}
    for (concept, end), candidates in sorted(
        groups.items(), key=lambda group: (group[0][1], group[0][0])
    ):
        inputs = tuple(InputReference(concept, item.source.position) for item in candidates)
        base = ReportedResult(
            concept=concept, period=Period(end, PeriodBasis.UNKNOWN), unit=_MONETARY, inputs=inputs
        )
        if len(candidates) > 1:
            reported[concept, end] = replace(base, reason=Reason.DUPLICATE_CANDIDATE)
            continue

        item = candidates[0]
        source = item.source
        measurement = source.measurement
        unit = Unit(item.unit_kind, item.currency_evidence, item.scale_evidence)
        start = None
        if (
            item.period.basis is GoldBasis.STANDALONE_QUARTER
            and audited_calendar
            and source.statement.metadata.fiscal_year == "January - December"
        ):
            start = _quarter_start(end)
        base = replace(
            base,
            unit=unit,
            period=Period(end, PeriodBasis(item.period.basis.value), start),
            confidence=item.period.confidence,
        )
        if item.mapping_confidence is MappingConfidence.AMBIGUOUS:
            reason = Reason.AMBIGUOUS_INPUT
        elif (
            unit.kind is not UnitKind.MONETARY_TOTAL
            or measurement.kind is ValueKind.PERCENTAGE
            or not unit.currency
            or unit.scale not in _SCALES
        ):
            reason = Reason.INCOMPATIBLE_UNIT
        elif (
            item.concept is not concept
            or source.statement.error is not None
            or source.position in blocked_positions
            or source.statement.statement_type in blocked_statements
            or None in blocked_statements
            or (source.market, source.ticker) != (gold.silver.market, gold.silver.ticker)
            or source.statement.statement_type != _EXPECTED_STATEMENTS.get(concept)
            or measurement.period_end != end
        ):
            reason = Reason.INVALID_INPUT
        elif measurement.status is ValueStatus.MISSING:
            reason = Reason.MISSING_INPUT
        elif (
            measurement.status is not ValueStatus.PARSED
            or measurement.kind is not ValueKind.NUMBER
            or not isinstance(measurement.value, Decimal)
            or not measurement.value.is_finite()
        ):
            reason = Reason.INVALID_INPUT
        else:
            reason = None
        reported[concept, end] = replace(
            base, value=measurement.value if reason is None else None, reason=reason
        )
    return reported


def _require(
    reported: Mapping[tuple[Concept, date], ReportedResult],
    concept: Concept,
    period: Period,
    missing: Reason = Reason.MISSING_INPUT,
) -> FinancialResult:
    item = reported.get((concept, period.end))
    if item is None:
        return FinancialResult(period=period, unit=_MONETARY, reason=missing)
    if item.reason is not None:
        return item
    if item.period.basis is PeriodBasis.UNKNOWN or item.confidence is EvidenceConfidence.UNKNOWN:
        return replace(item, value=None, reason=Reason.UNKNOWN_PERIOD_BASIS)
    if item.period != period or (
        period.basis is PeriodBasis.STANDALONE_QUARTER and period.start is None
    ):
        return replace(item, value=None, reason=Reason.INCOMPATIBLE_PERIOD)
    return item


def _calculate(
    metric: Metric,
    period: Period,
    operands: tuple[FinancialResult, ...],
    operation: Literal["ratio", "growth", "signed_capex", "sum"],
) -> MetricResult:
    inputs = tuple(reference for operand in operands for reference in operand.inputs)
    unit = _RATIO if operation in ("ratio", "growth") else operands[0].unit
    result = MetricResult(metric=metric, period=period, unit=unit, inputs=inputs)
    for operand in operands:
        if operand.reason is not None:
            return replace(result, reason=operand.reason)
        if operand.value is None:
            return replace(result, reason=Reason.INVALID_INPUT)
    if any(operand.unit != operands[0].unit for operand in operands[1:]):
        return replace(result, reason=Reason.INCOMPATIBLE_UNIT)

    values = tuple(operand.value for operand in operands if operand.value is not None)
    warnings = ()
    try:
        if operation in ("ratio", "growth"):
            numerator, denominator = values
            if denominator.is_zero():
                return replace(result, reason=Reason.ZERO_DENOMINATOR)
            if denominator < 0:
                reason = (
                    Reason.NONPOSITIVE_GROWTH_BASE
                    if operation == "growth"
                    else Reason.NONPOSITIVE_DENOMINATOR
                )
                return replace(result, reason=reason)
            if operation == "growth":
                value = (numerator - denominator) / denominator
                if numerator < 0:
                    warnings = (WarningCode.GROWTH_SIGN_CHANGE,)
            else:
                value = numerator / denominator
        else:
            if operation == "signed_capex" and (
                period.end.year not in (2024, 2025) or values[1] > 0
            ):
                return replace(result, reason=Reason.CAPEX_SIGN_UNVERIFIED)
            value = sum(values, Decimal(0))
    except DecimalException:
        return replace(result, reason=Reason.INVALID_INPUT)

    confidence = (
        EvidenceConfidence.VERIFIED
        if all(operand.confidence is EvidenceConfidence.VERIFIED for operand in operands)
        else EvidenceConfidence.INFERRED
    )
    return replace(result, value=value, confidence=confidence, warnings=warnings)


def _quarter_metrics(
    reported: Mapping[tuple[Concept, date], ReportedResult], quarter: Period
) -> tuple[MetricResult, ...]:
    revenue = _require(reported, Concept.REVENUE, quarter)
    operating_income = _require(reported, Concept.OPERATING_INCOME, quarter)
    net_income = _require(reported, Concept.NET_INCOME, quarter)
    ocf = _require(reported, Concept.OPERATING_CASH_FLOW, quarter)
    capex = _require(reported, Concept.CAPITAL_EXPENDITURES, quarter)
    fcf = _calculate(Metric.FREE_CASH_FLOW, quarter, (ocf, capex), "signed_capex")
    results = [
        _calculate(Metric.OPERATING_MARGIN, quarter, (operating_income, revenue), "ratio"),
        _calculate(Metric.NET_MARGIN, quarter, (net_income, revenue), "ratio"),
        fcf,
        _calculate(Metric.FCF_MARGIN, quarter, (fcf, revenue), "ratio"),
        _calculate(Metric.OPERATING_CASH_FLOW_MARGIN, quarter, (ocf, revenue), "ratio"),
    ]
    for (concept, yoy, qoq), current in zip(
        _GROWTH, (revenue, operating_income, net_income), strict=True
    ):
        for metric, offset in ((yoy, -4), (qoq, -1)):
            if quarter.start is None or quarter.end.year <= 1:
                comparator = FinancialResult(
                    period=quarter, unit=_MONETARY, reason=Reason.INCOMPATIBLE_PERIOD
                )
            else:
                end = _shift_quarter(quarter.end, offset)
                previous = Period(end, PeriodBasis.STANDALONE_QUARTER, _quarter_start(end))
                comparator = _require(reported, concept, previous, Reason.MISSING_COMPARATOR)
            results.append(_calculate(metric, quarter, (current, comparator), "growth"))
    return tuple(results)


def _trailing_metrics(
    reported: Mapping[tuple[Concept, date], ReportedResult],
    quarterly_fcf: Mapping[date, MetricResult],
    quarter: Period,
) -> tuple[MetricResult, ...]:
    if quarter.start is None or quarter.end.year <= 1:
        period = Period(quarter.end, PeriodBasis.TTM)
        return tuple(
            MetricResult(
                metric=metric, period=period, unit=_MONETARY, reason=Reason.INCOMPATIBLE_PERIOD
            )
            for metric in (*[metric for _, metric in _TTM], Metric.TTM_FREE_CASH_FLOW)
        )

    ends = tuple(_shift_quarter(quarter.end, offset) for offset in range(-3, 1))
    quarters = tuple(
        Period(end, PeriodBasis.STANDALONE_QUARTER, _quarter_start(end)) for end in ends
    )
    trailing = Period(quarter.end, PeriodBasis.TTM, quarters[0].start)
    results = []
    for concept, metric in _TTM:
        inputs = tuple(
            _require(reported, concept, item, Reason.NONCONSECUTIVE_PERIOD) for item in quarters
        )
        result = _calculate(metric, trailing, inputs, "sum")
        if (
            metric is Metric.TTM_OPERATING_INCOME
            and trailing.end == date(2025, 12, 31)
            and result.value is not None
        ):
            result = replace(result, warnings=(WarningCode.KNOWN_ANNUAL_RECONCILIATION_DIFFERENCE,))
        results.append(result)

    fcf_inputs: list[FinancialResult] = []
    for item in quarters:
        fcf = quarterly_fcf.get(item.end)
        if fcf is None:
            fcf_inputs.append(
                FinancialResult(period=item, unit=_MONETARY, reason=Reason.NONCONSECUTIVE_PERIOD)
            )
        elif fcf.reason is Reason.MISSING_INPUT:
            fcf_inputs.append(replace(fcf, reason=Reason.NONCONSECUTIVE_PERIOD))
        else:
            fcf_inputs.append(fcf)
    results.append(_calculate(Metric.TTM_FREE_CASH_FLOW, trailing, tuple(fcf_inputs), "sum"))
    return tuple(results)


def analyze_financials(gold: GoldFinancialDataset) -> CompanyAnalysis:
    """Return reported observations and derived metrics for the supplied company."""
    audited_calendar = _audited_calendar(gold)
    reported = _reported_index(gold, audited_calendar)
    dates = tuple(
        sorted(
            {end for _, end in reported}
            | {end for statement in gold.silver.statements for end in statement.periods}
        )
    )
    quarters = tuple(
        Period(
            end, PeriodBasis.STANDALONE_QUARTER, _quarter_start(end) if audited_calendar else None
        )
        for end in dates
    )
    metrics = []
    quarterly_fcf = {}
    with localcontext(Context(prec=50, rounding=ROUND_HALF_EVEN)):
        for quarter in quarters:
            snapshot = Period(quarter.end, PeriodBasis.POINT_IN_TIME)
            inputs = (
                _require(reported, Concept.TOTAL_DEBT, snapshot),
                _require(reported, Concept.TOTAL_ASSETS, snapshot),
            )
            metrics.append(_calculate(Metric.DEBT_TO_ASSETS, snapshot, inputs, "ratio"))
            results = _quarter_metrics(reported, quarter)
            metrics.extend(results)
            quarterly_fcf[quarter.end] = next(
                result for result in results if result.metric is Metric.FREE_CASH_FLOW
            )
        for quarter in quarters:
            metrics.extend(_trailing_metrics(reported, quarterly_fcf, quarter))

    return CompanyAnalysis(gold, dates, tuple(reported.values()), tuple(metrics))
