import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from egx_financial_web.analytics import analyze_financials
from egx_financial_web.analytics.models import Metric
from egx_financial_web.db import repository
from egx_financial_web.db.connection import connect_migration, connect_target
from egx_financial_web.db.migrate import migrate
from egx_financial_web.db.refresh import (
    RefreshPolicy,
    prepare_outcomes,
    refresh_company,
    sanitize_error,
)
from egx_financial_web.db.repository import Claim, CurrentStatement, LeaseLost, RefreshResult
from egx_financial_web.db.snapshots import hydrate_statement, snapshot, statement_url
from egx_financial_web.etl import to_gold, to_silver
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
CASH = StatementType.CASH_FLOW_STATEMENT
Q4 = date(2025, 12, 31)
NOW = datetime(2026, 12, 10, tzinfo=UTC)
POLICY = RefreshPolicy(ttl_seconds=86400, lease_seconds=180)
EXACT = Decimal("1111111111111111111111.1234567890123456789")


def _parsed(value, period=Q4):
    return FinancialValue(period, str(value), Decimal(value), ValueStatus.PARSED, ValueKind.NUMBER)


def _fixture(ticker="SWDY", *, revenue=81341, failures=(), observed=None):
    rows = {
        INCOME: [
            ("Revenue", _parsed(revenue)),
            ("Operating Income", _parsed(6108)),
            ("Net Income", _parsed(4657)),
            ("Exact fixture amount", _parsed(EXACT)),
            ("Zero fixture amount", _parsed(0)),
            ("Missing fixture amount", FinancialValue(Q4, "—", None, ValueStatus.MISSING)),
            (
                "Invalid fixture amount",
                FinancialValue(Q4, "invalid", None, ValueStatus.UNPARSEABLE),
            ),
        ],
        BALANCE: [("Total Assets", _parsed(311099)), ("Total Debt", _parsed(63223))],
        CASH: [("Operating Cash Flow", _parsed(6412)), ("Capital Expenditures", _parsed(-5288))],
    }
    statements = []
    for kind, values in rows.items():
        url = statement_url(ticker, kind)
        if kind in failures:
            error = AcquisitionError(kind, ErrorKind.HTTP, "private upstream body or header", 503)
            statements.append(StatementResult(kind, url, error=error))
            continue
        tables = [
            FinancialTable(
                2,
                "Reported",
                (Q4,),
                tuple(
                    FinancialRow(label, index, (value,))
                    for index, (label, value) in enumerate(values)
                ),
            )
        ]
        if kind is BALANCE:
            tables += [
                FinancialTable(
                    3, "Section A", (Q4,), (FinancialRow("Receivables", 0, (_parsed(1),)),)
                ),
                FinancialTable(
                    4, "Section B", (Q4,), (FinancialRow("Receivables", 0, (_parsed(2),)),)
                ),
            ]
        statements.append(
            StatementResult(
                kind, url, tuple(tables), PageMetadata("EGP", "millions", "January - December")
            )
        )
    return AcquisitionResult("EGX", ticker, "StockAnalysis", observed or NOW, tuple(statements))


def test_hash_and_hydration_preserve_exact_decimal_zero_missing_and_invalid():
    statement = _fixture().statements[0]
    content = snapshot(statement, "SWDY")
    assert len(content.content_hash) == 64
    assert content.content_hash == snapshot(statement, "SWDY").content_hash
    assert snapshot(_fixture(revenue=1).statements[0], "SWDY").content_hash != content.content_hash
    changed_layout = replace(statement, tables=(replace(statement.tables[0], heading="Changed"),))
    assert snapshot(changed_layout, "SWDY").content_hash != content.content_hash
    assert (
        snapshot(replace(statement, warnings=("Diagnostics only",)), "SWDY").content_hash
        == content.content_hash
    )
    hydrated = hydrate_statement(
        INCOME,
        content.source_url,
        content.metadata,
        [layout.json_values() for layout in content.layout],
        content.cells,
    )
    assert hydrated == statement
    assert content.cells[3].amount == EXACT
    assert content.cells[4].amount == Decimal(0)
    assert [cell.status for cell in content.cells[4:]] == [
        ValueStatus.PARSED,
        ValueStatus.MISSING,
        ValueStatus.UNPARSEABLE,
    ]


def test_acquisition_timestamp_is_excluded_from_hash_and_partial_failure_is_sanitized():
    acquisition = _fixture(failures=(CASH,))
    old = prepare_outcomes(acquisition)
    new = prepare_outcomes(replace(acquisition, retrieved_at=NOW + timedelta(hours=2)))
    assert old[INCOME].snapshot.content_hash == new[INCOME].snapshot.content_hash
    assert old[CASH].acquisition == "failed" and old[CASH].publication == "skipped"
    assert old[CASH].error == sanitize_error(acquisition.errors[0])
    assert old[CASH].error.retryable and old[CASH].error.http_status == 503
    assert "private" not in old[CASH].error.message
    assert all(
        outcome.snapshot is None
        for outcome in prepare_outcomes(_fixture(failures=tuple(StatementType))).values()
    )


def test_snapshot_rejects_nonfinite_decimal_duplicate_coordinates_and_unsafe_urls():
    statement = _fixture().statements[0]
    table = statement.tables[0]
    bad_tables = [
        replace(table, rows=(FinancialRow("Bad", 0, (_parsed("NaN"),)),)),
        replace(table, rows=(table.rows[0], table.rows[0])),
    ]
    for bad in bad_tables:
        with pytest.raises(ValueError):
            snapshot(replace(statement, tables=(bad,)), "SWDY")
    with pytest.raises(ValueError, match="expected provider URL"):
        snapshot(replace(statement, source_url=statement.source_url + "&secret=sample"), "SWDY")


def test_freshness_expires_at_boundary_and_rolling_coverage_is_distinguished():
    state = CurrentStatement(INCOME, 1, uuid4(), NOW, frozenset({Q4}))
    assert state.is_fresh(NOW + timedelta(seconds=59), 60)
    assert not state.is_fresh(NOW + timedelta(seconds=60), 60)
    previous = frozenset({date(2025, 9, 30), Q4})
    assert not repository._coverage_regressed(previous, frozenset({Q4, date(2026, 3, 31)}))
    assert repository._coverage_regressed(previous, frozenset({Q4}))
    assert repository._coverage_regressed(
        previous, frozenset({date(2025, 9, 30), date(2026, 3, 31)})
    )


def test_refresh_claim_states_skip_http_and_lease_loss_does_not_attempt_recovery(monkeypatch):
    from egx_financial_web.db import refresh

    def no_http(*_):
        pytest.fail("Acquisition should not run.")

    monkeypatch.setattr(refresh, "claim_refresh", lambda *_, **__: RefreshResult("fresh"))
    assert refresh_company("EGX", "SWDY", policy=POLICY, acquire=no_http).status == "fresh"
    claim = Claim(uuid4(), 1, "EGX", "SWDY")
    monkeypatch.setattr(refresh, "claim_refresh", lambda *_, **__: claim)

    def expired(*_):
        raise LeaseLost("expired")

    monkeypatch.setattr(refresh, "publish_refresh", expired)
    monkeypatch.setattr(refresh, "_failed", no_http)
    with pytest.raises(LeaseLost):
        refresh_company("EGX", "SWDY", policy=POLICY, acquire=lambda *_: _fixture())


def test_runtime_guard_rejects_legacy_database_before_connecting(monkeypatch):
    monkeypatch.setenv("TARGET_DATABASE_URL", "postgresql://localhost/egx_financial_db")
    monkeypatch.setenv("TARGET_MIGRATION_DATABASE_URL", "postgresql://localhost/egx_financial_db")

    def no_connect(*_, **__):
        pytest.fail("Must reject before opening any connection.")

    monkeypatch.setattr(psycopg, "connect", no_connect)
    from egx_financial_web.db.connection import DatabaseSafetyError

    with pytest.raises(DatabaseSafetyError):
        repository.current_statements("EGX", "SWDY")
    with pytest.raises(DatabaseSafetyError):
        migrate()


@pytest.fixture(scope="module")
def integration():
    if os.getenv("EGX_PERSISTENCE_INTEGRATION_TESTS") != "1":
        pytest.skip("Requires an explicitly selected isolated egx_web_dev integration target.")
    first = migrate()
    assert first in (("001",), ())
    assert migrate() == ()


@pytest.fixture
def ticker(integration):
    return "TEST" + uuid4().hex[:10].upper()


def _run(ticker, acquisition=None, *, force=True):
    return refresh_company(
        "EGX",
        ticker,
        policy=POLICY,
        force=force,
        acquire=lambda *_: acquisition or _fixture(ticker, observed=datetime.now(UTC)),
    )


def _pointers(ticker):
    return {state.statement_type: state for state in repository.current_statements("EGX", ticker)}


def _claim(ticker):
    return repository.claim_refresh(
        "EGX",
        ticker,
        ttl_seconds=86400,
        lease_seconds=180,
        force=True,
    )


def test_integration_migrations_drift_and_runtime_permissions(integration, tmp_path):
    with connect_migration() as connection:
        assert connection.execute("SELECT version FROM financial.schema_migration").fetchall() == [
            ("001",)
        ]
    original = Path(__file__).resolve().parents[1] / "sql/001_initial.sql"
    (tmp_path / original.name).write_bytes(original.read_bytes() + b"\n-- changed fixture")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        migrate(tmp_path)
    with pytest.raises(psycopg.errors.InsufficientPrivilege), connect_target() as connection:
        connection.execute("CREATE TABLE financial.runtime_ddl_probe (value integer)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), connect_target() as connection:
        connection.execute("DELETE FROM financial.source_observation WHERE false")
    with pytest.raises(psycopg.errors.InsufficientPrivilege), connect_target() as connection:
        connection.execute(
            "UPDATE financial.statement_revision SET parser_version = 'changed' WHERE false"
        )
    with connect_target() as connection:
        attributes = connection.execute("""
            SELECT rolsuper, rolcreatedb, rolcreaterole, rolbypassrls,
                has_database_privilege(current_database(), 'CREATE'),
                has_schema_privilege('financial', 'CREATE')
            FROM pg_roles WHERE rolname = current_user
        """).fetchone()
        assert attributes == (False, False, False, False, False, False)


def test_integration_exact_roundtrip_lineage_and_existing_pipeline(integration):
    data = _fixture(observed=datetime.now(UTC))
    refreshed = _run("SWDY", data)
    assert refreshed.status == "success"
    restored = repository.hydrate_run(refreshed.run_id)
    assert restored.acquisition == data
    silver = to_silver(restored.acquisition)
    for row in silver.observations:
        lineage = repository.source_lineage(restored.references[row.position])
        assert lineage.source_url == row.statement.source_url
        assert lineage.cell.raw == row.measurement.raw
        assert lineage.cell.amount == row.measurement.value
    exact = next(row for row in silver.observations if row.source_label == "Exact fixture amount")
    assert exact.measurement.value.as_tuple() == EXACT.as_tuple()
    analysis = analyze_financials(to_gold(silver))
    fcf = next(item for item in analysis.metrics if item.metric is Metric.FREE_CASH_FLOW)
    assert fcf.value == Decimal(1124)
    assert [
        repository.source_lineage(restored.references[item.position]).cell.amount
        for item in fcf.inputs
    ] == [Decimal(6412), Decimal(-5288)]
    assert analysis.reported == analyze_financials(to_gold(to_silver(data))).reported
    cash_pointer = _pointers("SWDY")[CASH]
    partial = _run("SWDY", _fixture(revenue=81342, failures=(CASH,), observed=data.retrieved_at))
    assert partial.status == "partial_success"
    assert _pointers("SWDY")[CASH] == cash_pointer
    partial_capture = repository.hydrate_run(partial.run_id).acquisition
    partial_fcf = next(
        item
        for item in analyze_financials(to_gold(to_silver(partial_capture))).metrics
        if item.metric is Metric.FREE_CASH_FLOW
    )
    assert partial_fcf.value is None


def test_integration_company_cell_and_cross_statement_constraints(ticker):
    assert _run(ticker).status == "success"
    current = _pointers(ticker)
    with connect_target() as connection:
        (count,) = connection.execute(
            """
            SELECT count(*) FROM financial.source_observation
            WHERE revision_id = %s AND source_label = 'Receivables'
        """,
            (current[BALANCE].revision_id,),
        ).fetchone()
        assert count == 2
    with pytest.raises(psycopg.errors.UniqueViolation), connect_target() as connection:
        connection.execute(
            "INSERT INTO financial.company (market, ticker) VALUES ('EGX', %s)", (ticker,)
        )
    with pytest.raises(psycopg.errors.UniqueViolation), connect_target() as connection:
        connection.execute(
            """
            INSERT INTO financial.source_observation (
                revision_id, table_index, row_index, period_end, source_label,
                raw_value, parsed_amount, value_status, value_kind
            )
            SELECT revision_id, table_index, row_index, period_end, source_label,
                raw_value, parsed_amount, value_status, value_kind
            FROM financial.source_observation WHERE revision_id = %s LIMIT 1
        """,
            (current[BALANCE].revision_id,),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation), connect_target() as connection:
        connection.execute(
            """
            UPDATE financial.refresh_statement SET revision_id = %s
            WHERE run_id = %s AND statement_type = 'income_statement'
        """,
            (current[BALANCE].revision_id, current[INCOME].run_id),
        )
    with pytest.raises(psycopg.errors.CheckViolation), connect_target() as connection:
        connection.execute(
            """
            INSERT INTO financial.source_observation (
                revision_id, table_index, row_index, period_end, source_label,
                parsed_amount, value_status, value_kind
            ) VALUES (%s, 99, 99, %s, 'test', 'NaN'::numeric, 'parsed', 'number')
        """,
            (current[BALANCE].revision_id, Q4),
        )


def test_integration_refresh_identical_changed_reverted_and_fresh(ticker):
    first = _run(ticker)
    original = _pointers(ticker)
    second = _run(ticker)
    identical = _pointers(ticker)
    assert first.run_id != second.run_id == identical[INCOME].run_id
    assert identical[INCOME].retrieved_at >= original[INCOME].retrieved_at
    assert {kind: item.revision_id for kind, item in original.items()} == {
        kind: item.revision_id for kind, item in identical.items()
    }
    changed = _run(ticker, _fixture(ticker, revenue=7))
    assert _pointers(ticker)[INCOME].revision_id != original[INCOME].revision_id
    reverted = _run(ticker)
    assert _pointers(ticker)[INCOME].revision_id == original[INCOME].revision_id
    assert _run(ticker, force=False).status == "fresh"
    assert [run.run_id for run in repository.refresh_history("EGX", ticker)] == [
        reverted.run_id,
        changed.run_id,
        second.run_id,
        first.run_id,
    ]
    with connect_target() as connection:
        assert connection.execute(
            """
            SELECT count(*) FROM financial.source_observation WHERE revision_id = %s
        """,
            (original[INCOME].revision_id,),
        ).fetchone() == (7,)


def test_integration_partial_and_failed_refreshes_keep_previous_good_statement(ticker):
    _run(ticker)
    before = _pointers(ticker)
    partial = _run(ticker, _fixture(ticker, revenue=8, failures=(CASH,)))
    after = _pointers(ticker)
    assert partial.status == "partial_success"
    assert after[INCOME].run_id == after[BALANCE].run_id == partial.run_id
    assert after[CASH] == before[CASH]
    hydrated = repository.hydrate_run(partial.run_id)
    assert hydrated.acquisition.retrieved_at == NOW
    assert hydrated.acquisition.errors[0].statement_type is CASH
    assert "private" not in hydrated.acquisition.errors[0].message
    assert not hydrated.acquisition.statements[-1].tables
    failed = _run(ticker, _fixture(ticker, failures=tuple(StatementType)))
    assert failed.status == "failed"
    assert repository.hydrate_run(failed.run_id) is None
    assert _pointers(ticker) == after
    assert repository.latest_accepted_run("EGX", ticker) == partial.run_id


def test_integration_publication_rollback_recovers_without_advancing_pointers(ticker, monkeypatch):
    _run(ticker)
    before = _pointers(ticker)
    save = repository._save_revision

    def fail_second(connection, claim, kind, content):
        if kind is BALANCE:
            connection.execute("SELECT 1 / 0")
        return save(connection, claim, kind, content)

    monkeypatch.setattr(repository, "_save_revision", fail_second)
    with pytest.raises(RuntimeError, match="rolled back"):
        _run(ticker, _fixture(ticker, revenue=7))
    assert _pointers(ticker) == before
    failed, _ = repository.refresh_history("EGX", ticker)
    assert failed.status == "failed"
    with connect_target() as connection:
        assert connection.execute(
            "SELECT count(*) FROM financial.statement_revision WHERE first_seen_run_id = %s",
            (failed.run_id,),
        ).fetchone() == (0,)


def test_integration_concurrent_claim_and_expired_worker_fence(ticker):
    start = Barrier(2)

    def contender():
        start.wait(timeout=5)
        return _claim(ticker)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [
            future.result(timeout=10) for future in (pool.submit(contender), pool.submit(contender))
        ]
    winner = next(item for item in (first, second) if isinstance(item, Claim))
    assert (
        next(item for item in (first, second) if isinstance(item, RefreshResult)).status
        == "in_progress"
    )
    with connect_migration() as connection:
        connection.execute(
            """
            UPDATE financial.refresh_run
            SET started_at = clock_timestamp() - interval '10 seconds',
                lease_expires_at = clock_timestamp() - interval '5 seconds'
            WHERE run_id = %s
        """,
            (winner.run_id,),
        )
    with pytest.raises(LeaseLost):
        repository.publish_refresh(winner, NOW, prepare_outcomes(_fixture(ticker)))
    new = _run(ticker)
    assert new.status == "success"
    with pytest.raises(LeaseLost):
        repository.publish_refresh(winner, NOW, prepare_outcomes(_fixture(ticker, revenue=99)))
    assert all(state.run_id == new.run_id for state in _pointers(ticker).values())
    assert {run.run_id: run.status for run in repository.refresh_history("EGX", ticker)}[
        winner.run_id
    ] == "interrupted"


def test_integration_claim_commits_before_acquisition_and_refuses_mismatched_snapshot(ticker):
    def acquire(_market, symbol):
        attempts = repository.refresh_history("EGX", ticker)
        assert len(attempts) == 1 and attempts[0].status == "running"
        return _fixture(symbol)

    assert refresh_company("EGX", ticker, policy=POLICY, acquire=acquire).status == "success"
    claim = _claim(ticker)
    with pytest.raises(ValueError, match="claimed ticker"):
        repository.publish_refresh(claim, NOW, prepare_outcomes(_fixture("SWDY")))
    assert (
        repository.publish_refresh(claim, NOW, prepare_outcomes(_fixture(ticker))).status
        == "success"
    )
