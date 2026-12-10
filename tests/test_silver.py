from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from egx_financial_web.etl import to_silver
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

PERIOD = date(2026, 9, 30)
RETRIEVED_AT = datetime(2026, 12, 10, 13, 45, tzinfo=UTC)
FINE_AMOUNT = Decimal("12345678901234567890.1234567890123456789")
BALANCE_METADATA = PageMetadata("EGP", "millions", "January - December")
BASE = "https://stockanalysis.com/quote/egx/SWDY/financials/"


def _value(
    raw="12345678901234567890.1234567890123456789",
    value=FINE_AMOUNT,
    status=ValueStatus.PARSED,
    kind=ValueKind.NUMBER,
):
    return FinancialValue(PERIOD, raw, value, status, kind)


def _statement(kind, label, value, *, metadata=None):
    return StatementResult(
        kind,
        f"{BASE}{kind.replace('_', '-')}/?p=quarterly",
        (FinancialTable(2, "Reported figures", (PERIOD,), (FinancialRow(label, 7, (value,)),)),),
        metadata if metadata is not None else PageMetadata(),
    )


@pytest.fixture
def acquisition():
    return AcquisitionResult(
        "EGX",
        "SWDY",
        "StockAnalysis",
        RETRIEVED_AT,
        (
            _statement(StatementType.INCOME_STATEMENT, "Revenue", _value()),
            _statement(
                StatementType.BALANCE_SHEET,
                "  Total \t Assets  ",
                _value(),
                metadata=BALANCE_METADATA,
            ),
            _statement(StatementType.CASH_FLOW_STATEMENT, "Operating Cash Flow", _value()),
        ),
    )


def test_preserves_values_metadata_and_source_provenance(acquisition):
    silver = to_silver(acquisition)

    assert (silver.market, silver.ticker, silver.provider, silver.retrieved_at) == (
        "EGX",
        "SWDY",
        "StockAnalysis",
        RETRIEVED_AT,
    )
    assert len(silver.statements) == len(silver.observations) == 3
    balance = silver.observations[1]
    assert (balance.market, balance.ticker) == ("EGX", "SWDY")
    assert balance.statement is silver.statements[1]
    assert balance.statement.statement_type is StatementType.BALANCE_SHEET
    assert balance.statement.source_url == BASE + "balance-sheet/?p=quarterly"
    assert balance.statement.periods == (PERIOD,)
    assert balance.statement.metadata == BALANCE_METADATA
    assert (balance.position.statement_index, balance.position.table_index) == (1, 2)
    assert (balance.position.section, balance.position.row_index) == ("Reported figures", 7)
    assert balance.position.period_end is PERIOD
    assert balance.source_label == "  Total \t Assets  "
    assert balance.normalized_label == "total assets"
    assert balance.measurement.period_end is PERIOD
    assert balance.measurement.raw == str(FINE_AMOUNT)
    assert balance.measurement.value is FINE_AMOUNT
    assert silver.issues == silver.source_errors == ()


@pytest.mark.parametrize(
    ("measurement", "issue"),
    [
        (_value("0.00", Decimal("0.00")), None),
        (_value("—", None, ValueStatus.MISSING, None), "missing_value"),
        (_value("irregular", None, ValueStatus.UNPARSEABLE, None), "unparseable_value"),
        (_value("4.50%", Decimal("4.50"), kind=ValueKind.PERCENTAGE), None),
    ],
)
def test_preserves_zero_missing_invalid_and_percentages(acquisition, measurement, issue):
    _, balance, cash = acquisition.statements
    income = _statement(StatementType.INCOME_STATEMENT, "Surveyed value", measurement)
    silver = to_silver(replace(acquisition, statements=(income, balance, cash)))

    observation = silver.observations[0]
    assert observation.measurement is measurement
    if issue is None:
        assert silver.issues == ()
    else:
        assert len(silver.issues) == 1
        quality_issue = silver.issues[0]
        assert quality_issue.code == issue
        assert quality_issue.severity != "error"
        assert quality_issue.statement_type is StatementType.INCOME_STATEMENT
        assert quality_issue.positions == (observation.position,)


def test_retains_duplicate_candidate_across_sections_without_choosing_a_winner(acquisition):
    income, balance, cash = acquisition.statements
    extra_table = FinancialTable(
        3,
        "Supplemental",
        (PERIOD,),
        (FinancialRow("TOTAL ASSETS", 7, (_value("3", Decimal(3)),)),),
    )
    balance = replace(
        balance, tables=(*balance.tables, extra_table), warnings=("Provider warning",)
    )
    silver = to_silver(replace(acquisition, statements=(income, balance, cash)))

    original, extra = silver.observations[1:3]
    assert original.normalized_label == extra.normalized_label == "total assets"
    assert original.source_label != extra.source_label
    assert original.position.table_index != extra.position.table_index
    assert extra.position.section == "Supplemental"
    assert (original.measurement.value, extra.measurement.value) == (FINE_AMOUNT, Decimal(3))
    assert extra.statement.warnings == ("Provider warning",)
    (duplicate,) = silver.issues
    assert duplicate.code == "duplicate_candidate"
    assert duplicate.positions == (original.position, extra.position)


def test_failed_statement_preserves_acquisition_error_and_other_observations(acquisition):
    income, balance, cash = acquisition.statements
    error = AcquisitionError(cash.statement_type, ErrorKind.HTTP, "Upstream unavailable", 503)
    silver = to_silver(
        replace(acquisition, statements=(income, balance, replace(cash, tables=(), error=error)))
    )

    assert len(silver.observations) == 2
    assert silver.source_errors == (error,)
    assert silver.statements[-1].error is error
    (failed,) = silver.issues
    assert failed.code == "statement_failed"
    assert failed.statement_type is StatementType.CASH_FLOW_STATEMENT
    assert failed.message == error.message


def test_empty_success_and_omitted_statement_are_distinct(acquisition):
    income, balance, _ = acquisition.statements
    empty_table = replace(balance.tables[0], rows=())
    silver = to_silver(
        replace(acquisition, statements=(income, replace(balance, tables=(empty_table,))))
    )

    assert len(silver.observations) == 1
    assert silver.statements[1].periods == (PERIOD,)
    assert {(issue.code, issue.statement_type) for issue in silver.issues} == {
        ("statement_empty", StatementType.BALANCE_SHEET),
        ("statement_missing", StatementType.CASH_FLOW_STATEMENT),
    }
    assert silver.source_errors == ()


def test_keeps_unknown_and_non_egp_metadata_without_a_scale_default(acquisition):
    income, balance, cash = acquisition.statements
    other_currency = PageMetadata(currency="USD", scale="thousands")
    silver = to_silver(
        replace(acquisition, statements=(replace(income, metadata=other_currency), balance, cash))
    )

    assert silver.statements[0].metadata == other_currency
    assert silver.statements[1].metadata == BALANCE_METADATA
    assert silver.statements[2].metadata == PageMetadata()
    assert all(observation.measurement.value == FINE_AMOUNT for observation in silver.observations)
    assert [issue.code for issue in silver.issues] == ["metadata_conflict", "metadata_conflict"]
    assert "currency" in silver.issues[0].message
    assert "scale" in silver.issues[1].message


def test_reports_invalid_dates_and_value_contract_without_dropping_observations(acquisition):
    income, balance, cash = acquisition.statements
    wrong_date = replace(_value(), period_end=date(2026, 8, 25))
    no_date = replace(_value(value=Decimal("NaN")), period_end=None)
    table = replace(
        income.tables[0],
        periods=(PERIOD, PERIOD),
        rows=(FinancialRow(" ", 1, (wrong_date, no_date)),),
    )
    silver = to_silver(
        replace(acquisition, statements=(replace(income, tables=(table,)), balance, cash))
    )

    assert len(silver.observations) == 4
    assert silver.observations[0].position.period_end == date(2026, 8, 25)
    assert silver.observations[1].position.period_end is None
    assert {issue.code for issue in silver.issues} == {
        "invalid_table_periods",
        "unexpected_period",
        "invalid_period",
        "empty_label",
        "inconsistent_value",
    }


def test_reports_missing_company_identity_and_inconsistent_statement(acquisition):
    income, balance, cash = acquisition.statements
    error = AcquisitionError(cash.statement_type, ErrorKind.PARSE, "Invalid source page")
    wrong_statement = replace(income, statement_type="unsupported", error=error)
    silver = to_silver(
        replace(acquisition, ticker=" ", statements=(wrong_statement, balance, cash))
    )

    assert len(silver.observations) == 3
    assert {issue.code for issue in silver.issues} == {
        "missing_identity",
        "unknown_statement",
        "statement_missing",
        "statement_failed",
        "inconsistent_statement",
    }


def test_transform_is_deterministic_and_does_not_mutate_input(acquisition):
    original = deepcopy(acquisition)

    assert to_silver(acquisition) == to_silver(acquisition)
    assert acquisition == original
