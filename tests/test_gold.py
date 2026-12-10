from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from egx_financial_web.etl import to_gold, to_silver
from egx_financial_web.etl.account_mappings import CanonicalConcept
from egx_financial_web.etl.gold import (
    EvidenceConfidence,
    MappingConfidence,
    MappingIssueCode,
    PeriodBasis,
    UnitKind,
)
from egx_financial_web.etl.models import (
    AcquisitionError,
    AcquisitionResult,
    ErrorKind,
    FinancialRow,
    FinancialTable,
    FinancialValue,
    PageMetadata,
    StatementResult,
    StatementType,
    ValueKind,
    ValueStatus,
)

INCOME = StatementType.INCOME_STATEMENT
BALANCE = StatementType.BALANCE_SHEET
CASH_FLOW = StatementType.CASH_FLOW_STATEMENT
PERIOD = date(2025, 12, 31)
RETRIEVED_AT = datetime(2026, 12, 10, 13, 45, tzinfo=UTC)
METADATA = PageMetadata("EGP", "millions", "January - December")
PRECISE = Decimal("987654321.123456789123456789")


def _measurement(
    value=PRECISE, *, kind=ValueKind.NUMBER, status=ValueStatus.PARSED, period=PERIOD, raw=None
):
    raw_value = str(value) if raw is None and value is not None else raw
    return FinancialValue(period, raw_value, value, status, kind)


def _table(label, measurement, *, index=2, section="Reported section"):
    periods = (measurement.period_end,)
    return FinancialTable(index, section, periods, (FinancialRow(label, 7, (measurement,)),))


def _statement(kind, *tables, ticker="SWDY", query="?p=quarterly", error=None):
    path = kind.value.replace("_", "-")
    return StatementResult(
        kind,
        f"https://stockanalysis.com/quote/egx/{ticker}/financials/{path}/{query}",
        tables,
        METADATA,
        error=error,
    )


def _silver(*statements, ticker="SWDY", provider="StockAnalysis"):
    acquisition = AcquisitionResult("EGX", ticker, provider, RETRIEVED_AT, statements)
    return to_silver(acquisition)


@pytest.mark.parametrize(
    ("statement_type", "label", "concept"),
    [
        (INCOME, "  Revenue  ", CanonicalConcept.REVENUE),
        (INCOME, "Net Income", CanonicalConcept.NET_INCOME),
        (INCOME, "Operating Income", CanonicalConcept.OPERATING_INCOME),
        (BALANCE, "Total Assets", CanonicalConcept.TOTAL_ASSETS),
        (BALANCE, "Shareholders' Equity", CanonicalConcept.SHAREHOLDERS_EQUITY),
        (CASH_FLOW, "Operating Cash Flow", CanonicalConcept.OPERATING_CASH_FLOW),
        (CASH_FLOW, "Capital Expenditures", CanonicalConcept.CAPITAL_EXPENDITURES),
    ],
)
def test_maps_reviewed_exact_labels_with_full_provenance(statement_type, label, concept):
    measurement = (
        _measurement(Decimal(-5288))
        if concept is CanonicalConcept.CAPITAL_EXPENDITURES
        else _measurement()
    )
    source = _statement(statement_type, _table(label, measurement))
    silver = _silver(source)

    gold = to_gold(silver)

    (observation,) = gold.mapped
    assert gold.silver is silver
    assert observation is gold.observations[0]
    assert observation.source is silver.observations[0]
    assert observation.concept is concept
    assert observation.mapping_confidence is MappingConfidence.REVIEWED
    assert observation.source.source_label == label
    assert observation.source.normalized_label == label.strip().casefold()
    assert observation.source.measurement is measurement
    assert observation.source.measurement.value is measurement.value
    assert observation.source.statement.source_url == source.source_url
    assert observation.source.position.table_index == 2
    assert observation.source.position.section == "Reported section"
    assert observation.source.position.row_index == 7
    assert (gold.silver.market, gold.silver.ticker, gold.silver.provider) == (
        "EGX",
        "SWDY",
        "StockAnalysis",
    )
    assert gold.silver.retrieved_at is RETRIEVED_AT
    assert (observation.currency_evidence, observation.scale_evidence) == ("EGP", "millions")
    assert observation.unit_kind is UnitKind.MONETARY_TOTAL
    assert gold.unmapped == gold.issues == ()


@pytest.mark.parametrize(
    "measurement",
    [
        _measurement(Decimal(0), raw="0"),
        _measurement(None, kind=None, status=ValueStatus.MISSING, raw="—"),
        _measurement(None, kind=None, status=ValueStatus.UNPARSEABLE, raw="unparsed"),
    ],
)
def test_maps_reported_concept_without_changing_measurement_state(measurement):
    gold = to_gold(_silver(_statement(INCOME, _table("Revenue", measurement))))

    (observation,) = gold.mapped
    assert observation.concept is CanonicalConcept.REVENUE
    assert observation.source.measurement is measurement
    assert observation.source.measurement.status is measurement.status
    assert observation.source.measurement.value is measurement.value


def test_statement_scope_and_unmapped_observations_are_preserved():
    silver = _silver(
        _statement(INCOME, _table("Net Income", _measurement())),
        _statement(CASH_FLOW, _table("Net Income", _measurement())),
    )
    gold = to_gold(silver)

    assert [row.concept for row in gold.observations] == [CanonicalConcept.NET_INCOME, None]
    assert gold.unmapped_labels == ((CASH_FLOW, "Net Income"),)
    assert gold.unmapped[0].source is silver.observations[1]
    assert gold.issues[0].code is MappingIssueCode.UNMAPPED_ACCOUNT


def test_revenue_alias_alone_is_reported_as_ambiguous():
    gold = to_gold(_silver(_statement(INCOME, _table("Total Revenue", _measurement()))))

    assert gold.mapped == ()
    assert gold.ambiguous_labels == ((INCOME, "Total Revenue"),)
    (observation,) = gold.unmapped
    assert observation.candidate_concept is CanonicalConcept.REVENUE
    assert observation.mapping_confidence is MappingConfidence.AMBIGUOUS
    assert gold.issues[0].code is MappingIssueCode.AMBIGUOUS_MAPPING


@pytest.mark.parametrize("second_label", ["Total Revenue", "Revenue"])
def test_duplicate_canonical_candidates_are_preserved_without_a_winner(second_label):
    first = _table("Revenue", _measurement(Decimal(9)), index=1)
    second = _table(second_label, _measurement(Decimal(12)), index=2)
    silver = _silver(_statement(INCOME, first, second))
    gold = to_gold(silver)

    assert gold.mapped == ()
    assert [row.source for row in gold.unmapped] == list(silver.observations)
    assert all(row.candidate_concept is CanonicalConcept.REVENUE for row in gold.unmapped)
    assert all(row.mapping_confidence is MappingConfidence.AMBIGUOUS for row in gold.unmapped)
    duplicate = next(
        issue
        for issue in gold.issues
        if issue.code is MappingIssueCode.DUPLICATE_CANONICAL_CANDIDATE
    )
    assert duplicate.candidate_concept is CanonicalConcept.REVENUE
    assert [position.table_index for position in duplicate.positions] == [1, 2]


@pytest.mark.parametrize(
    ("statement_type", "label", "period", "ticker", "provider", "query", "basis", "confidence"),
    [
        (
            INCOME,
            "Revenue",
            PERIOD,
            "SWDY",
            "StockAnalysis",
            "?p=quarterly",
            PeriodBasis.STANDALONE_QUARTER,
            EvidenceConfidence.INFERRED,
        ),
        (
            CASH_FLOW,
            "Capital Expenditures",
            PERIOD,
            "SWDY",
            "StockAnalysis",
            "?p=quarterly",
            PeriodBasis.STANDALONE_QUARTER,
            EvidenceConfidence.INFERRED,
        ),
        (
            BALANCE,
            "Total Assets",
            PERIOD,
            "SWDY",
            "StockAnalysis",
            "?p=quarterly",
            PeriodBasis.POINT_IN_TIME,
            EvidenceConfidence.VERIFIED,
        ),
        (
            BALANCE,
            "Shareholders' Equity",
            PERIOD,
            "SWDY",
            "StockAnalysis",
            "?p=quarterly",
            PeriodBasis.UNKNOWN,
            EvidenceConfidence.UNKNOWN,
        ),
        (
            INCOME,
            "Revenue",
            date(2026, 9, 30),
            "SWDY",
            "StockAnalysis",
            "?p=quarterly",
            PeriodBasis.UNKNOWN,
            EvidenceConfidence.UNKNOWN,
        ),
        (
            INCOME,
            "Revenue",
            PERIOD,
            "ABUK",
            "StockAnalysis",
            "?p=quarterly",
            PeriodBasis.UNKNOWN,
            EvidenceConfidence.UNKNOWN,
        ),
        (
            INCOME,
            "Revenue",
            PERIOD,
            "SWDY",
            "Other",
            "?p=quarterly",
            PeriodBasis.UNKNOWN,
            EvidenceConfidence.UNKNOWN,
        ),
        (
            INCOME,
            "Revenue",
            PERIOD,
            "SWDY",
            "StockAnalysis",
            "",
            PeriodBasis.UNKNOWN,
            EvidenceConfidence.UNKNOWN,
        ),
    ],
)
def test_period_evidence_is_limited_to_audited_provider_ticker_dates_and_labels(
    statement_type, label, period, ticker, provider, query, basis, confidence
):
    statement = _statement(
        statement_type, _table(label, _measurement(period=period)), ticker=ticker, query=query
    )
    (observation,) = to_gold(_silver(statement, ticker=ticker, provider=provider)).observations

    assert observation.period.basis is basis
    assert observation.period.confidence is confidence
    assert bool(observation.period.evidence) == (confidence is not EvidenceConfidence.UNKNOWN)
    if provider != "StockAnalysis":
        assert observation.concept is None


@pytest.mark.parametrize(
    ("label", "kind", "unit"),
    [
        ("Gross Margin", ValueKind.PERCENTAGE, UnitKind.PERCENTAGE),
        ("EPS (Basic)", ValueKind.NUMBER, UnitKind.PER_SHARE),
        ("Free Cash Flow Per Share", ValueKind.NUMBER, UnitKind.PER_SHARE),
        ("Shares Outstanding (Basic)", ValueKind.NUMBER, UnitKind.SHARE_COUNT),
        ("Unreviewed amount", ValueKind.NUMBER, UnitKind.UNKNOWN),
    ],
)
def test_nonmonetary_and_unreviewed_units_keep_page_metadata_as_provenance(label, kind, unit):
    gold = to_gold(_silver(_statement(INCOME, _table(label, _measurement(kind=kind)))))

    (item,) = gold.unmapped
    assert item.unit_kind is unit
    assert item.currency_evidence is item.scale_evidence is None
    assert item.source.statement.metadata == METADATA
    assert item.source.measurement.value is PRECISE


def test_incompatible_percentage_on_reviewed_money_label_is_unmapped():
    gold = to_gold(
        _silver(_statement(INCOME, _table("Revenue", _measurement(kind=ValueKind.PERCENTAGE))))
    )

    assert gold.mapped == ()
    assert gold.issues[0].code is MappingIssueCode.INCOMPATIBLE_VALUE_TYPE
    assert gold.unmapped[0].unit_kind is UnitKind.PERCENTAGE


def test_preserves_partial_acquisition_and_does_not_mutate_silver():
    error = AcquisitionError(CASH_FLOW, ErrorKind.HTTP, "Unavailable", 503)
    income = _statement(INCOME, _table("Revenue", _measurement()))
    no_currency = replace(income, metadata=PageMetadata())
    silver = _silver(no_currency, _statement(CASH_FLOW, error=error))
    original = deepcopy(silver)

    gold = to_gold(silver)

    assert gold == to_gold(silver)
    assert silver == original
    (mapped,) = gold.mapped
    assert mapped.currency_evidence is mapped.scale_evidence is None
    assert gold.silver.source_errors == (error,)
    assert gold.issues == ()
