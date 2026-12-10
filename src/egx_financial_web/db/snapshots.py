"""Convert parsed statement cells to and from immutable database revisions."""

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple

from ..etl.models import (
    FinancialRow,
    FinancialTable,
    FinancialValue,
    PageMetadata,
    StatementResult,
    StatementType,
    ValueKind,
    ValueStatus,
)

HASH_VERSION = 1
PARSER_VERSION = "stockanalysis-quarterly-1"
FREQUENCY = "quarterly"
PROVIDER = "stockanalysis"
PROVIDER_NAME = "StockAnalysis"


def statement_url(ticker: str, statement: StatementType) -> str:
    slug = statement.value.replace("_", "-")
    return f"https://stockanalysis.com/quote/egx/{ticker}/financials/{slug}/?p=quarterly"


class Cell(NamedTuple):
    table_index: int
    row_index: int
    period_end: date
    source_label: str
    raw: str | None
    amount: Decimal | None
    status: ValueStatus
    kind: ValueKind | None


@dataclass(frozen=True, slots=True)
class TableLayout:
    index: int
    heading: str | None
    periods: tuple[date, ...]
    rows: tuple[int, ...]

    def json_values(self) -> list:
        return [
            self.index,
            self.heading,
            [period.isoformat() for period in self.periods],
            self.rows,
        ]


@dataclass(frozen=True, slots=True)
class StatementSnapshot:
    content_hash: str
    source_url: str
    metadata: PageMetadata
    layout: tuple[TableLayout, ...]
    cells: tuple[Cell, ...]
    periods: frozenset[date]


def _validate_cell(value: FinancialValue) -> None:
    if value.status is ValueStatus.PARSED:
        if (
            not isinstance(value.value, Decimal)
            or not value.value.is_finite()
            or not isinstance(value.kind, ValueKind)
        ):
            raise ValueError("Invalid parsed financial value.")
    elif (
        value.status not in (ValueStatus.MISSING, ValueStatus.UNPARSEABLE)
        or value.value is not None
        or value.kind is not None
    ):
        raise ValueError("Missing or unparseable value has invalid fields.")


def snapshot(statement: StatementResult, ticker: str) -> StatementSnapshot:
    url = statement_url(ticker, statement.statement_type)
    if not statement.success or statement.source_url != url:
        raise ValueError("Statement failed or did not use the expected provider URL.")

    layouts = []
    cells = []
    table_indexes = set()
    periods = set()
    for table in statement.tables:
        if table.table_index < 0 or table.table_index in table_indexes:
            raise ValueError("Duplicate or invalid table coordinate.")
        table_indexes.add(table.table_index)
        declared = set(table.periods)
        if (
            not declared
            or len(declared) != len(table.periods)
            or any(type(p) is not date for p in declared)
        ):
            raise ValueError("Invalid table periods.")
        periods.update(declared)
        row_indexes = tuple(row.row_index for row in table.rows)
        if any(index < 0 for index in row_indexes) or len(set(row_indexes)) != len(row_indexes):
            raise ValueError("Duplicate or invalid source row coordinate.")
        layouts.append(TableLayout(table.table_index, table.heading, table.periods, row_indexes))
        for row in table.rows:
            actual = [value.period_end for value in row.values]
            if (
                len(actual) != len(declared)
                or set(actual) != declared
                or any(type(p) is not date for p in actual)
            ):
                raise ValueError("Source row dates do not match table periods.")
            by_period = {value.period_end: value for value in row.values}
            for period in table.periods:
                value = by_period[period]
                _validate_cell(value)
                cells.append(
                    Cell(
                        table.table_index,
                        row.row_index,
                        period,
                        row.source_label,
                        value.raw,
                        value.value,
                        value.status,
                        value.kind,
                    )
                )
    if not any(cell.status is ValueStatus.PARSED for cell in cells):
        raise ValueError("Statement has no parsed observations.")

    metadata = statement.metadata
    payload = [
        HASH_VERSION,
        PARSER_VERSION,
        FREQUENCY,
        statement.statement_type,
        url,
        [metadata.currency, metadata.scale, metadata.fiscal_year],
        [layout.json_values() for layout in layouts],
        [
            [
                cell.table_index,
                cell.row_index,
                cell.period_end.isoformat(),
                cell.source_label,
                cell.raw,
                format(cell.amount, "f") if cell.amount is not None else None,
                cell.status,
                cell.kind,
            ]
            for cell in cells
        ],
    ]
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    return StatementSnapshot(
        digest.hexdigest(), url, metadata, tuple(layouts), tuple(cells), frozenset(periods)
    )


def hydrate_statement(
    statement_type: StatementType,
    url: str,
    metadata: PageMetadata,
    layout: list,
    cells: tuple[Cell, ...],
) -> StatementResult:
    by_position = {(cell.table_index, cell.row_index, cell.period_end): cell for cell in cells}
    tables = []
    for index, heading, date_strings, row_indexes in layout:
        periods = tuple(date.fromisoformat(period) for period in date_strings)
        rows = []
        for row_index in row_indexes:
            measurements = [by_position[index, row_index, period] for period in periods]
            rows.append(
                FinancialRow(
                    measurements[0].source_label,
                    row_index,
                    tuple(
                        FinancialValue(
                            cell.period_end, cell.raw, cell.amount, cell.status, cell.kind
                        )
                        for cell in measurements
                    ),
                )
            )
        tables.append(FinancialTable(index, heading, periods, tuple(rows)))
    return StatementResult(statement_type, url, tuple(tables), metadata)
