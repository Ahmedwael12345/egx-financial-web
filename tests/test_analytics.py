from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import ROUND_DOWN, Context, Decimal, localcontext

import pytest

from egx_financial_web.analytics import analyze_financials
from egx_financial_web.analytics.models import Metric, PeriodBasis, Reason, Status, WarningCode
from egx_financial_web.etl import to_gold, to_silver
from egx_financial_web.etl.account_mappings import CanonicalConcept as Concept
from egx_financial_web.etl.gold import EvidenceConfidence
from egx_financial_web.etl.gold import PeriodBasis as GoldBasis
from egx_financial_web.etl.models import (
    AcquisitionResult,
    FinancialRow,
    FinancialTable,
    FinancialValue,
    PageMetadata,
    StatementResult,
    StatementType,
    ValueKind,
    ValueStatus,
)
from egx_financial_web.etl.silver import QualityIssue

Q1, Q2, Q3, Q4 = (date(2025, month, day) for month, day in ((3, 31), (6, 30), (9, 30), (12, 31)))
PRIOR_Q4 = date(2024, 12, 31)
INCOME = StatementType.INCOME_STATEMENT
BALANCE = StatementType.BALANCE_SHEET
CASH_FLOW = StatementType.CASH_FLOW_STATEMENT
LABELS = {
    Concept.REVENUE: (INCOME, "Revenue"),
    Concept.OPERATING_INCOME: (INCOME, "Operating Income"),
    Concept.NET_INCOME: (INCOME, "Net Income"),
    Concept.OPERATING_CASH_FLOW: (CASH_FLOW, "Operating Cash Flow"),
    Concept.CAPITAL_EXPENDITURES: (CASH_FLOW, "Capital Expenditures"),
    Concept.TOTAL_ASSETS: (BALANCE, "Total Assets"),
    Concept.TOTAL_DEBT: (BALANCE, "Total Debt"),
}


def _row(concept, value, end=Q4, *, label=None):
    statement, exact_label = LABELS[concept]
    cell = (
        FinancialValue(end, "—", None, ValueStatus.MISSING)
        if value is None
        else FinancialValue(end, str(value), Decimal(value), ValueStatus.PARSED, ValueKind.NUMBER)
    )
    return statement, FinancialRow(label or exact_label, 1, (cell,))


def _gold(*rows):
    tables = defaultdict(list)
    for statement, row in rows:
        end = row.values[0].period_end
        tables[statement].append(FinancialTable(len(tables[statement]), None, (end,), (row,)))
    statements = tuple(
        StatementResult(
            statement,
            f"https://stockanalysis.com/quote/egx/SWDY/financials/{statement.value.replace('_', '-')}/?p=quarterly",
            tuple(group),
            PageMetadata("EGP", "millions", "January - December"),
        )
        for statement, group in tables.items()
    )
    acquisition = AcquisitionResult(
        "EGX", "SWDY", "StockAnalysis", datetime(2026, 12, 10, tzinfo=UTC), statements
    )
    return to_gold(to_silver(acquisition))


def _metric(analysis, metric, end=Q4):
    return next(
        item for item in analysis.metrics if item.metric is metric and item.period.end == end
    )


def _reported(analysis, concept, end=Q4):
    return next(
        item for item in analysis.reported if item.concept is concept and item.period.end == end
    )


def _alter(gold, concept, transform, end=Q4):
    return replace(
        gold,
        observations=tuple(
            transform(item)
            if item.candidate_concept is concept and item.source.position.period_end == end
            else item
            for item in gold.observations
        ),
    )


def _unit(item, **changes):
    statement = item.source.statement
    return replace(
        item,
        source=replace(
            item.source,
            statement=replace(statement, metadata=replace(statement.metadata, **changes)),
        ),
    )


@pytest.mark.parametrize("amount", ["876543210.123456789123456789", "0.0000", None])
def test_reported_preserves_decimal_zero_or_missing_with_provenance(amount):
    gold = _gold(_row(Concept.REVENUE, amount))
    analysis = analyze_financials(gold)
    item = _reported(analysis, Concept.REVENUE)
    assert analysis.gold is gold
    assert analysis.market == "EGX" and analysis.ticker == "SWDY"
    assert analysis.reporting_dates == (Q4,)
    assert item.period.start == date(2025, 10, 1)
    assert item.period.basis is PeriodBasis.STANDALONE_QUARTER
    assert item.inputs[0].position == gold.observations[0].source.position
    assert item.confidence is EvidenceConfidence.INFERRED
    if amount is None:
        assert item.value is None and item.reason is Reason.MISSING_INPUT
        assert item.status is Status.UNAVAILABLE
    else:
        assert item.value is gold.observations[0].source.measurement.value
        assert item.value.as_tuple() == Decimal(amount).as_tuple()
        assert item.status is Status.AVAILABLE


def test_ambiguous_candidate_is_not_selected():
    analysis = analyze_financials(_gold(_row(Concept.REVENUE, 10, label="Total Revenue")))
    assert _reported(analysis, Concept.REVENUE).reason is Reason.AMBIGUOUS_INPUT
    assert _metric(analysis, Metric.REVENUE_QOQ).value is None
    assert analysis.quality_issues == (*analysis.gold.silver.issues, *analysis.gold.issues)


def test_silver_error_blocks_only_the_affected_observation():
    gold = _gold(_row(Concept.REVENUE, 100), _row(Concept.NET_INCOME, 20))
    revenue_position = gold.observations[0].source.position
    issue = QualityIssue(
        "unexpected_period", "error", "Wrong source table date.", INCOME, (revenue_position,)
    )
    gold = replace(gold, silver=replace(gold.silver, issues=(*gold.silver.issues, issue)))
    analysis = analyze_financials(gold)

    assert _reported(analysis, Concept.REVENUE).reason is Reason.INVALID_INPUT
    assert _reported(analysis, Concept.NET_INCOME).value == Decimal(20)
    assert _metric(analysis, Metric.NET_MARGIN).reason is Reason.INVALID_INPUT


@pytest.mark.parametrize(
    ("assets", "end", "currency", "expected", "reason"),
    [
        (100, Q4, "EGP", Decimal("0.25"), None),
        (0, Q4, "EGP", None, Reason.ZERO_DENOMINATOR),
        (-100, Q4, "EGP", None, Reason.NONPOSITIVE_DENOMINATOR),
        (100, Q3, "EGP", None, Reason.MISSING_INPUT),
        (100, Q4, "USD", None, Reason.INCOMPATIBLE_UNIT),
    ],
)
def test_debt_to_assets_requires_same_date_compatible_snapshots(
    assets, end, currency, expected, reason
):
    gold = _gold(_row(Concept.TOTAL_DEBT, 25), _row(Concept.TOTAL_ASSETS, assets, end))
    gold = _alter(gold, Concept.TOTAL_ASSETS, lambda item: _unit(item, currency=currency), end)
    result = _metric(analyze_financials(gold), Metric.DEBT_TO_ASSETS)
    assert (result.value, result.reason) == (expected, reason)
    assert result.unit.kind == "ratio"
    assert result.period.basis is PeriodBasis.POINT_IN_TIME
    if reason is None:
        assert result.confidence is EvidenceConfidence.VERIFIED


@pytest.mark.parametrize(
    ("concept", "yoy", "qoq"),
    [
        (Concept.REVENUE, Metric.REVENUE_YOY, Metric.REVENUE_QOQ),
        (Concept.NET_INCOME, Metric.NET_INCOME_YOY, Metric.NET_INCOME_QOQ),
        (Concept.OPERATING_INCOME, Metric.OPERATING_INCOME_YOY, Metric.OPERATING_INCOME_QOQ),
    ],
)
def test_growth_uses_exact_audited_quarter_comparators(concept, yoy, qoq):
    analysis = analyze_financials(
        _gold(_row(concept, 120), _row(concept, 100, Q3), _row(concept, 80, PRIOR_Q4))
    )
    for metric, value, prior in ((yoy, "0.5", PRIOR_Q4), (qoq, "0.2", Q3)):
        result = _metric(analysis, metric)
        assert result.value == Decimal(value)
        assert [reference.position.period_end for reference in result.inputs] == [Q4, prior]
        assert result.confidence is EvidenceConfidence.INFERRED


@pytest.mark.parametrize(
    ("current", "prior", "prior_date", "reason", "value"),
    [
        (10, 0, Q3, Reason.ZERO_DENOMINATOR, None),
        (10, -2, Q3, Reason.NONPOSITIVE_GROWTH_BASE, None),
        (-5, 10, Q3, None, Decimal("-1.5")),
        (10, 2, Q2, Reason.MISSING_COMPARATOR, None),
        (10, None, Q3, Reason.MISSING_INPUT, None),
    ],
)
def test_growth_signs_and_missing_qoq_quarter(current, prior, prior_date, reason, value):
    result = _metric(
        analyze_financials(
            _gold(_row(Concept.REVENUE, current), _row(Concept.REVENUE, prior, prior_date))
        ),
        Metric.REVENUE_QOQ,
    )
    assert (result.reason, result.value) == (reason, value)
    if value is not None and value < -1:
        assert result.warnings == (WarningCode.GROWTH_SIGN_CHANGE,)


def test_missing_yoy_endpoint_and_qoq_across_year_boundary():
    analysis = analyze_financials(
        _gold(_row(Concept.REVENUE, 15, Q1), _row(Concept.REVENUE, 10, PRIOR_Q4))
    )
    assert _metric(analysis, Metric.REVENUE_YOY, Q1).reason is Reason.MISSING_COMPARATOR
    assert _metric(analysis, Metric.REVENUE_QOQ, Q1).value == Decimal("0.5")


def test_growth_rejects_different_period_basis():
    gold = _gold(_row(Concept.REVENUE, 10), _row(Concept.REVENUE, 5, Q3))
    gold = _alter(
        gold,
        Concept.REVENUE,
        lambda item: replace(item, period=replace(item.period, basis=GoldBasis.POINT_IN_TIME)),
        Q3,
    )
    assert (
        _metric(analyze_financials(gold), Metric.REVENUE_QOQ).reason is Reason.INCOMPATIBLE_PERIOD
    )


@pytest.mark.parametrize(
    ("revenue", "scale", "operating", "net", "reason"),
    [
        (100, "millions", Decimal("0.2"), Decimal("-0.05"), None),
        (0, "millions", None, None, Reason.ZERO_DENOMINATOR),
        (-10, "millions", None, None, Reason.NONPOSITIVE_DENOMINATOR),
        (100, "thousands", None, None, Reason.INCOMPATIBLE_UNIT),
    ],
)
def test_quarterly_operating_and_net_margins(revenue, scale, operating, net, reason):
    gold = _gold(
        _row(Concept.REVENUE, revenue),
        _row(Concept.OPERATING_INCOME, 20),
        _row(Concept.NET_INCOME, -5),
    )
    gold = _alter(gold, Concept.REVENUE, lambda item: _unit(item, scale=scale))
    analysis = analyze_financials(gold)
    for metric, value in ((Metric.OPERATING_MARGIN, operating), (Metric.NET_MARGIN, net)):
        result = _metric(analysis, metric)
        assert (result.value, result.reason) == (value, reason)
        assert result.unit.kind == "ratio"
        assert result.definition_version == "1"


@pytest.mark.parametrize(
    ("ocf", "capex", "value", "reason"),
    [
        (6412, -5288, Decimal(1124), None),
        (8, 0, Decimal(8), None),
        (8, 2, None, Reason.CAPEX_SIGN_UNVERIFIED),
        (None, -2, None, Reason.MISSING_INPUT),
        (8, None, None, Reason.MISSING_INPUT),
    ],
)
def test_fcf_signed_capex_and_input_availability(ocf, capex, value, reason):
    analysis = analyze_financials(
        _gold(_row(Concept.OPERATING_CASH_FLOW, ocf), _row(Concept.CAPITAL_EXPENDITURES, capex))
    )
    result = _metric(analysis, Metric.FREE_CASH_FLOW)
    assert (result.value, result.reason) == (value, reason)
    assert result.unit.currency == "EGP"
    assert [reference.concept for reference in result.inputs] == [
        Concept.OPERATING_CASH_FLOW,
        Concept.CAPITAL_EXPENDITURES,
    ]


def test_fcf_and_operating_cash_flow_margins_use_same_quarter_revenue():
    analysis = analyze_financials(
        _gold(
            _row(Concept.OPERATING_CASH_FLOW, 60),
            _row(Concept.CAPITAL_EXPENDITURES, -20),
            _row(Concept.REVENUE, 200),
        )
    )
    fcf_margin = _metric(analysis, Metric.FCF_MARGIN)
    assert fcf_margin.value == Decimal("0.20")
    assert [reference.concept for reference in fcf_margin.inputs] == [
        Concept.OPERATING_CASH_FLOW,
        Concept.CAPITAL_EXPENDITURES,
        Concept.REVENUE,
    ]
    assert _metric(analysis, Metric.OPERATING_CASH_FLOW_MARGIN).value == Decimal("0.30")


@pytest.mark.parametrize("present", [Concept.OPERATING_CASH_FLOW, Concept.CAPITAL_EXPENDITURES])
def test_absent_fcf_operand_is_unavailable(present):
    analysis = analyze_financials(_gold(_row(present, 0)))
    assert _metric(analysis, Metric.FREE_CASH_FLOW).reason is Reason.MISSING_INPUT
    assert _metric(analysis, Metric.FCF_MARGIN).reason is Reason.MISSING_INPUT


def _four_quarters(concept, values=(1, 2, 3, 4)):
    return [_row(concept, value, end) for end, value in zip((Q1, Q2, Q3, Q4), values, strict=True)]


@pytest.mark.parametrize(
    ("concept", "metric"),
    [
        (Concept.REVENUE, Metric.TTM_REVENUE),
        (Concept.OPERATING_INCOME, Metric.TTM_OPERATING_INCOME),
        (Concept.NET_INCOME, Metric.TTM_NET_INCOME),
        (Concept.OPERATING_CASH_FLOW, Metric.TTM_OPERATING_CASH_FLOW),
    ],
)
def test_ttm_uses_four_ordered_consecutive_quarters(concept, metric):
    rows = _four_quarters(concept)
    gold = _gold(rows[2], rows[0], rows[3], rows[1], _row(concept, 999, PRIOR_Q4))
    gold = _alter(
        gold,
        concept,
        lambda item: replace(
            item, period=replace(item.period, confidence=EvidenceConfidence.VERIFIED)
        ),
    )
    result = _metric(analyze_financials(gold), metric)
    assert result.value == Decimal(10)
    assert result.period.basis is PeriodBasis.TTM and result.period.start == date(2025, 1, 1)
    assert result.confidence is EvidenceConfidence.INFERRED
    assert [reference.position.period_end for reference in result.inputs] == [Q1, Q2, Q3, Q4]


def test_ttm_fcf_uses_four_eligible_quarterly_fcf_results():
    rows = _four_quarters(Concept.OPERATING_CASH_FLOW, (20, 30, 40, 50))
    capex = _four_quarters(Concept.CAPITAL_EXPENDITURES, (-1, -2, -3, -4))
    result = _metric(analyze_financials(_gold(*rows, *capex)), Metric.TTM_FREE_CASH_FLOW)
    assert result.value == Decimal(130)
    assert result.confidence is EvidenceConfidence.INFERRED
    assert len(result.inputs) == 8
    capex[1] = _row(Concept.CAPITAL_EXPENDITURES, 2, Q2)
    unavailable = _metric(analyze_financials(_gold(*rows, *capex)), Metric.TTM_FREE_CASH_FLOW)
    assert unavailable.value is None and unavailable.reason is Reason.CAPEX_SIGN_UNVERIFIED
    absent_quarter = _metric(
        analyze_financials(_gold(*rows, capex[0], capex[2], capex[3])), Metric.TTM_FREE_CASH_FLOW
    )
    assert absent_quarter.reason is Reason.NONCONSECUTIVE_PERIOD


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("gap", Reason.NONCONSECUTIVE_PERIOD),
        ("duplicate", Reason.DUPLICATE_CANDIDATE),
        ("unknown", Reason.UNKNOWN_PERIOD_BASIS),
        ("currency", Reason.INCOMPATIBLE_UNIT),
        ("scale", Reason.INCOMPATIBLE_UNIT),
        ("fiscal_year", Reason.INCOMPATIBLE_PERIOD),
    ],
)
def test_ttm_rejects_ineligible_windows(case, reason):
    rows = _four_quarters(Concept.REVENUE)
    if case == "gap":
        rows.pop(1)
        rows.append(_row(Concept.REVENUE, 999, PRIOR_Q4))
    elif case == "duplicate":
        rows.append(_row(Concept.REVENUE, 99, Q2))
    gold = _gold(*rows)
    if case == "unknown":
        gold = _alter(
            gold,
            Concept.REVENUE,
            lambda item: replace(item, period=replace(item.period, basis=GoldBasis.UNKNOWN)),
            Q2,
        )
    elif case in {"currency", "scale", "fiscal_year"}:
        other = {"currency": "USD", "scale": "thousands", "fiscal_year": "July - June"}
        gold = _alter(gold, Concept.REVENUE, lambda item: _unit(item, **{case: other[case]}), Q2)
    result = _metric(analyze_financials(gold), Metric.TTM_REVENUE)
    assert result.value is None and result.reason is reason


def test_decimal_context_provenance_and_input_immutability():
    gold = _gold(_row(Concept.REVENUE, 3), _row(Concept.NET_INCOME, 1))
    original = deepcopy(gold)
    with localcontext(Context(prec=6, rounding=ROUND_DOWN)) as caller:
        analysis = analyze_financials(gold)
        assert caller.prec == 6 and caller.rounding == ROUND_DOWN
    margin = _metric(analysis, Metric.NET_MARGIN)
    assert margin.value == Decimal("0." + "3" * 50)
    assert [reference.concept for reference in margin.inputs] == [
        Concept.NET_INCOME,
        Concept.REVENUE,
    ]
    for reference in margin.inputs:
        source = next(
            item.source for item in gold.observations if item.source.position == reference.position
        )
        assert source.statement.source_url.endswith("?p=quarterly")
        assert source.measurement.raw is not None
    assert gold == original
    assert analysis == analyze_financials(gold)


def test_operating_income_ttm_preserves_quarter_sum_and_reconciliation_warning():
    gold = _gold(*_four_quarters(Concept.OPERATING_INCOME, (6498, 6061, 6520, 6108)))
    result = _metric(analyze_financials(gold), Metric.TTM_OPERATING_INCOME)
    assert result.value == Decimal(25187)
    assert result.warnings == (WarningCode.KNOWN_ANNUAL_RECONCILIATION_DIFFERENCE,)
