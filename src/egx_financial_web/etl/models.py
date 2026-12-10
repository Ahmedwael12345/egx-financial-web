"""Structured provider data before financial validation or transformation."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum


class StatementType(StrEnum):
    INCOME_STATEMENT = "income_statement"
    BALANCE_SHEET = "balance_sheet"
    CASH_FLOW_STATEMENT = "cash_flow_statement"


class ValueStatus(StrEnum):
    PARSED = "parsed"
    MISSING = "missing"
    UNPARSEABLE = "unparseable"


class ValueKind(StrEnum):
    NUMBER = "number"
    PERCENTAGE = "percentage"


class ErrorKind(StrEnum):
    HTTP = "http"
    TRANSPORT = "transport"
    TIMEOUT = "timeout"
    PARSE = "parse"


@dataclass(frozen=True, slots=True)
class FinancialValue:
    period_end: date
    raw: str | None
    value: Decimal | None
    status: ValueStatus
    kind: ValueKind | None = None


@dataclass(frozen=True, slots=True)
class FinancialRow:
    source_label: str
    row_index: int
    values: tuple[FinancialValue, ...]


@dataclass(frozen=True, slots=True)
class FinancialTable:
    table_index: int
    heading: str | None
    periods: tuple[date, ...]
    rows: tuple[FinancialRow, ...]


@dataclass(frozen=True, slots=True)
class PageMetadata:
    currency: str | None = None
    scale: str | None = None
    fiscal_year: str | None = None


@dataclass(frozen=True, slots=True)
class AcquisitionError:
    statement_type: StatementType
    kind: ErrorKind
    message: str
    http_status: int | None = None


@dataclass(frozen=True, slots=True)
class StatementResult:
    statement_type: StatementType
    source_url: str
    tables: tuple[FinancialTable, ...] = ()
    metadata: PageMetadata = PageMetadata()
    warnings: tuple[str, ...] = ()
    error: AcquisitionError | None = None

    @property
    def success(self) -> bool:
        return self.error is None

    @property
    def periods(self) -> tuple[date, ...]:
        return tuple(sorted({period for table in self.tables for period in table.periods}))


@dataclass(frozen=True, slots=True)
class AcquisitionResult:
    market: str
    ticker: str
    provider: str
    retrieved_at: datetime
    statements: tuple[StatementResult, ...]

    @property
    def errors(self) -> tuple[AcquisitionError, ...]:
        return tuple(
            statement.error for statement in self.statements if statement.error is not None
        )
