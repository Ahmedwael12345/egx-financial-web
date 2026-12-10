"""StockAnalysis transport and parser for the verified quarterly page layout."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from time import monotonic, sleep

from curl_cffi import CurlECode, CurlOpt, requests
from lxml import etree, html

from .models import (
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

_STATEMENTS = {
    StatementType.INCOME_STATEMENT: ("income-statement", "Income Statement"),
    StatementType.BALANCE_SHEET: ("balance-sheet", "Balance Sheet"),
    StatementType.CASH_FLOW_STATEMENT: ("cash-flow-statement", "Cash Flow Statement"),
}
_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://stockanalysis.com/",
}
_TRANSIENT_HTTP = {429, 500, 502, 503, 504}
_TRANSIENT_CURL = {
    CurlECode.COULDNT_CONNECT,
    CurlECode.OPERATION_TIMEDOUT,
    CurlECode.GOT_NOTHING,
    CurlECode.SEND_ERROR,
    CurlECode.RECV_ERROR,
}
_MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
_MONTH_INDEX = {name[:3].lower(): index for index, name in enumerate(_MONTHS, start=1)}
_MONTH_PATTERN = "|".join(
    f"{name[:3]}(?:{name[3:]})?" if len(name) > 3 else name for name in _MONTHS
)
_PERIOD = re.compile(
    rf"(?:(?:{_MONTH_PATTERN})\s*['’][0-9]{{2}}\s+)?"
    rf"({_MONTH_PATTERN})\s+([0-9]{{1,2}}),\s*([0-9]{{4}})",
    re.IGNORECASE,
)
_FINANCIAL_UNITS = re.compile(
    r"\bfinancials in (units|thousands|millions|billions|trillions) ([A-Z]{3})\b",
    re.IGNORECASE,
)
_FISCAL_YEAR = re.compile(
    rf"\bfiscal year is ({_MONTH_PATTERN})\s*[-–—]\s*({_MONTH_PATTERN})\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?|[+-]?\.[0-9]+")
_MISSING = {"", "-", "–", "—", "−", "n/a", "na", "n.m.", "nm"}


def _period_end(text: str) -> date | None:
    match = _PERIOD.fullmatch(text)
    if match is None:
        return None
    month, day, year = match.groups()
    try:
        return date(int(year), _MONTH_INDEX[month[:3].lower()], int(day))
    except ValueError:
        return None


def _financial_value(period: date, raw: str | None) -> FinancialValue:
    text = " ".join(raw.split()) if raw is not None else ""
    if text.casefold() in _MISSING:
        return FinancialValue(period, raw, None, ValueStatus.MISSING)

    text = text.replace("−", "-")
    parenthesized = text.startswith("(") and text.endswith(")")
    if parenthesized:
        text = text[1:-1].strip()
    percentage = text.endswith("%")
    if percentage:
        text = text[:-1].rstrip()

    if (parenthesized and text.startswith(("+", "-"))) or not _NUMBER.fullmatch(text):
        return FinancialValue(period, raw, None, ValueStatus.UNPARSEABLE)

    value = Decimal(text.replace(",", ""))
    if parenthesized:
        value = value.copy_negate()
    kind = ValueKind.PERCENTAGE if percentage else ValueKind.NUMBER
    return FinancialValue(period, raw, value, ValueStatus.PARSED, kind)


def _text(element: html.HtmlElement) -> str:
    return " ".join(" ".join(element.itertext()).split())


def _metadata(page: html.HtmlElement) -> PageMetadata:
    currencies = set()
    scales = set()
    fiscal_years = set()
    for node in page.xpath("//body//*[not(self::script or self::style)]/text()"):
        text = " ".join(node.split())
        for scale, currency in _FINANCIAL_UNITS.findall(text):
            scales.add(scale.lower())
            currencies.add(currency.upper())
        for start, end in _FISCAL_YEAR.findall(text):
            fiscal_years.add(
                " - ".join(_MONTHS[_MONTH_INDEX[month[:3].lower()] - 1] for month in (start, end))
            )
    return PageMetadata(
        currency=next(iter(currencies)) if len(currencies) == 1 else None,
        scale=next(iter(scales)) if len(scales) == 1 else None,
        fiscal_year=next(iter(fiscal_years)) if len(fiscal_years) == 1 else None,
    )


def _table_heading(table: html.HtmlElement) -> str | None:
    headings = table.xpath("./caption | preceding-sibling::*[1][self::h2 or self::h3 or self::h4]")
    explicit = table.get("aria-label")
    if headings:
        explicit = _text(headings[-1]) or explicit
    return " ".join(explicit.split()) if explicit else None


def _parse_table(
    table: html.HtmlElement, table_index: int, warnings: list[str]
) -> FinancialTable | None:
    rows = table.xpath("./thead/tr | ./tbody/tr | ./tr")
    if not rows:
        return None
    header_index = 0
    headers = rows[header_index].xpath("./th | ./td")
    if not headers:
        return None
    if _text(headers[0]).casefold() == "fiscal quarter" and len(rows) > 1:
        header_index = 1
        headers = rows[header_index].xpath("./th | ./td")
        if not headers or _text(headers[0]).casefold() != "period ending":
            warnings.append(f"Table {table_index}: Fiscal Quarter header has no Period Ending row.")
            return None
    columns = {
        index: period
        for index, header in enumerate(headers[1:], start=1)
        if (period := _period_end(_text(header))) is not None
    }
    if _text(headers[0]).casefold() != "period ending":
        if columns:
            warnings.append(f"Table {table_index}: dated columns without a Period Ending header.")
        return None
    if not columns or len(columns) != len(set(columns.values())):
        warnings.append(f"Table {table_index}: missing or duplicate reporting periods.")
        return None
    if any(cell.get("colspan", "1") != "1" for cell in headers) or any(
        cell.get("rowspan", "1") != "1" for cell in table.xpath(".//th | .//td")
    ):
        warnings.append(f"Table {table_index}: spanning cells prevent reliable period alignment.")
        return None

    financial_rows = []
    for row_index, row in enumerate(rows[header_index + 1 :], start=header_index + 1):
        cells = row.xpath("./th | ./td")
        if not cells or not _text(cells[0]):
            continue
        if any(cell.get("colspan", "1") != "1" for cell in cells):
            warnings.append(f"Table {table_index}, row {row_index}: skipped spanning cells.")
            continue
        financial_rows.append(
            FinancialRow(
                source_label=cells[0].text_content(),
                row_index=row_index,
                values=tuple(
                    _financial_value(
                        period, cells[index].text_content() if index < len(cells) else None
                    )
                    for index, period in columns.items()
                ),
            )
        )
    if not financial_rows:
        warnings.append(f"Table {table_index}: no labeled financial rows.")
        return None
    return FinancialTable(
        table_index, _table_heading(table), tuple(columns.values()), tuple(financial_rows)
    )


def _parse_statement(
    body: str, statement: StatementType, url: str, market: str, ticker: str
) -> StatementResult:
    page = html.fromstring(body)
    expected_heading = f"{market}:{ticker} {_STATEMENTS[statement][1]}".casefold()
    if not any(_text(heading).casefold() == expected_heading for heading in page.xpath("//h1")):
        return _failure(
            statement, url, ErrorKind.PARSE, "Expected ticker and statement heading is absent."
        )

    warnings: list[str] = []
    tables = tuple(
        parsed
        for index, table in enumerate(page.xpath("//table"), start=1)
        if (parsed := _parse_table(table, index, warnings)) is not None
    )
    error = None
    if tables:
        counts: dict[str, int] = {}
        for row in (row for table in tables for row in table.rows):
            label = " ".join(row.source_label.split()).casefold()
            counts[label] = counts.get(label, 0) + 1
        warnings.extend(
            f"Repeated account label {label!r}: {count} occurrences preserved."
            for label, count in counts.items()
            if count > 1
        )
    else:
        error = AcquisitionError(statement, ErrorKind.PARSE, "No identifiable financial tables.")
    return StatementResult(statement, url, tables, _metadata(page), tuple(warnings), error)


def _failure(
    statement: StatementType, url: str, kind: ErrorKind, message: str, status: int | None = None
) -> StatementResult:
    return StatementResult(statement, url, error=AcquisitionError(statement, kind, message, status))


def _retry_delay(header: str | None) -> float:
    if header:
        header = header.strip()
        if re.fullmatch(r"[0-9]+", header):
            return float(header)
        try:
            retry_at = parsedate_to_datetime(header)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
        except (ValueError, OverflowError):
            pass
    return 0.25


def _can_retry(delay: float, deadline: float | None) -> bool:
    return delay <= 5 and (deadline is None or deadline - monotonic() > delay + 0.1)


def _acquire_statement(
    session: requests.Session,
    market: str,
    market_path: str,
    ticker: str,
    statement: StatementType,
    deadline: float | None,
) -> StatementResult:
    slug = _STATEMENTS[statement][0]
    url = f"https://stockanalysis.com/quote/{market_path}/{ticker}/financials/{slug}/?p=quarterly"

    def timed_out() -> StatementResult:
        return _failure(statement, url, ErrorKind.TIMEOUT, "Provider acquisition timed out.")

    for attempt in range(2):
        remaining = 15 if deadline is None else deadline - monotonic()
        if remaining < 0.1:
            return timed_out()
        try:
            response = session.get(url, timeout=min(15, remaining), allow_redirects=False)
        except requests.exceptions.RequestException as error:
            if deadline is not None and deadline <= monotonic():
                return timed_out()
            timeout = isinstance(error, requests.exceptions.Timeout) or (
                error.code == CurlECode.OPERATION_TIMEDOUT
            )
            if (
                attempt == 0
                and (timeout or error.code in _TRANSIENT_CURL)
                and _can_retry(0.25, deadline)
            ):
                sleep(0.25)
                continue
            if timeout and deadline is not None:
                return timed_out()
            if error.code == CurlECode.FILESIZE_EXCEEDED:
                return _failure(statement, url, ErrorKind.PARSE, "Provider response is too large.")
            return _failure(statement, url, ErrorKind.TRANSPORT, "Provider transport failed.")

        if deadline is not None and deadline <= monotonic():
            return timed_out()
        if response.status_code == 200:
            try:
                result = _parse_statement(response.text, statement, url, market, ticker)
            except (etree.LxmlError, ValueError):
                return _failure(statement, url, ErrorKind.PARSE, "Invalid statement HTML.")
            return timed_out() if deadline is not None and deadline <= monotonic() else result

        if attempt == 0 and response.status_code in _TRANSIENT_HTTP:
            delay = _retry_delay(response.headers.get("Retry-After"))
            if _can_retry(delay, deadline):
                sleep(delay)
                continue
        message = f"StockAnalysis returned HTTP {response.status_code}."
        return _failure(statement, url, ErrorKind.HTTP, message, response.status_code)
    raise AssertionError("The request must return a result on the final attempt.")


def acquire(
    market: str, market_path: str, ticker: str, *, deadline: float | None = None
) -> AcquisitionResult:
    options = {"impersonate": "chrome120"}
    if deadline is not None:
        options["curl_options"] = {CurlOpt.MAXFILESIZE_LARGE: 8 * 1024 * 1024}
    with requests.Session(**options) as session:
        session.headers.update(_HEADERS)
        statements = tuple(
            _acquire_statement(session, market, market_path, ticker, statement, deadline)
            for statement in _STATEMENTS
        )
    return AcquisitionResult(market, ticker, "StockAnalysis", datetime.now(UTC), statements)
