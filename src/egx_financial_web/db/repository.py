"""Guarded refresh publication, source history, and pipeline hydration."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from time import monotonic
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from ..etl.acquisition import normalize_company
from ..etl.models import (
    AcquisitionError,
    AcquisitionResult,
    ErrorKind,
    PageMetadata,
    StatementResult,
    StatementType,
    ValueKind,
    ValueStatus,
)
from ..etl.silver import SourcePosition
from .connection import connect_target
from .snapshots import (
    FREQUENCY,
    HASH_VERSION,
    PARSER_VERSION,
    PROVIDER,
    PROVIDER_NAME,
    Cell,
    StatementSnapshot,
    hydrate_statement,
    statement_url,
)


class LeaseLost(RuntimeError):
    """The refresh no longer owns publication rights."""


@dataclass(frozen=True, slots=True)
class Claim:
    run_id: UUID
    company_id: int
    market: str
    ticker: str


@dataclass(frozen=True, slots=True)
class RefreshResult:
    status: str
    run_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class StoredError:
    code: str
    message: str
    retryable: bool | None = None
    http_status: int | None = None


@dataclass(frozen=True, slots=True)
class StatementOutcome:
    acquisition: str
    publication: str
    snapshot: StatementSnapshot | None
    observation_count: int
    quality: dict[str, int]
    error: StoredError | None = None


@dataclass(frozen=True, slots=True)
class CurrentStatement:
    statement_type: StatementType
    revision_id: int
    run_id: UUID
    retrieved_at: datetime
    periods: frozenset[date]

    def is_fresh(self, now: datetime, ttl_seconds: int) -> bool:
        return now < self.retrieved_at + timedelta(seconds=ttl_seconds)


@dataclass(frozen=True, slots=True)
class ObservationReference:
    revision_id: int
    observation_id: int


@dataclass(frozen=True, slots=True)
class HydratedRun:
    acquisition: AcquisitionResult
    references: dict[SourcePosition, ObservationReference]


def _current(connection, company_id: int) -> tuple[CurrentStatement, ...]:
    rows = connection.execute(
        """
        SELECT s.statement_type, a.revision_id, r.run_id, r.retrieved_at, v.table_layout
        FROM financial.company_statement_state s
        JOIN financial.refresh_statement a
            ON (a.company_id, a.provider, a.frequency, a.statement_type, a.run_id) =
               (s.company_id, s.provider, s.frequency, s.statement_type, s.accepted_run_id)
        JOIN financial.refresh_run r ON r.run_id = a.run_id
        JOIN financial.statement_revision v ON v.revision_id = a.revision_id
        WHERE s.company_id = %s AND s.provider = %s AND s.frequency = %s
            AND a.publication_outcome = 'accepted'
        ORDER BY a.request_order
    """,
        (company_id, PROVIDER, FREQUENCY),
    ).fetchall()
    return tuple(
        CurrentStatement(
            StatementType(kind),
            revision,
            run,
            retrieved,
            frozenset(
                date.fromisoformat(period) for _, _, periods, _ in layout for period in periods
            ),
        )
        for kind, revision, run, retrieved, layout in rows
    )


def _all_fresh(connection, company_id: int, ttl_seconds: int) -> bool:
    current = _current(connection, company_id)
    (now,) = connection.execute("SELECT clock_timestamp()").fetchone()
    return len(current) == len(StatementType) and all(
        item.is_fresh(now, ttl_seconds) for item in current
    )


def _cooling_down(connection, scope, cooldown_seconds: int) -> bool:
    if not cooldown_seconds:
        return False
    row = connection.execute(
        """
        SELECT status IN ('failed', 'partial_success', 'interrupted')
            AND completed_at + %s * interval '1 second' > clock_timestamp()
        FROM financial.refresh_run
        WHERE (company_id, provider, frequency) = (%s, %s, %s) AND status <> 'running'
        ORDER BY started_at DESC, run_id LIMIT 1
        """,
        (cooldown_seconds, *scope),
    ).fetchone()
    return bool(row and row[0])


def claim_refresh(
    market: str,
    ticker: str,
    *,
    ttl_seconds: int,
    lease_seconds: int,
    cooldown_seconds: int = 0,
    force: bool = False,
    trigger: str = "manual",
) -> Claim | RefreshResult:
    market, ticker = normalize_company(market, ticker)
    if ttl_seconds <= 0 or lease_seconds <= 0:
        raise ValueError("TTL and lease must be positive.")
    with connect_target() as connection:
        connection.execute(
            """
            INSERT INTO financial.company (market, ticker) VALUES (%s, %s)
            ON CONFLICT (market, ticker) DO NOTHING
        """,
            (market, ticker),
        )
        (company_id,) = connection.execute(
            "SELECT company_id FROM financial.company WHERE market = %s AND ticker = %s",
            (market, ticker),
        ).fetchone()
        scope = (company_id, PROVIDER, FREQUENCY)
        expired = connection.execute(
            """
            UPDATE financial.refresh_run
            SET status = 'interrupted', completed_at = clock_timestamp(),
                error_code = 'lease_expired', error_message = 'Refresh lease expired.'
            WHERE (company_id, provider, frequency) = (%s, %s, %s)
                AND status = 'running' AND lease_expires_at <= clock_timestamp()
            RETURNING run_id
        """,
            scope,
        ).fetchall()
        for (expired_id,) in expired:
            connection.execute(
                """
                UPDATE financial.refresh_statement
                SET acquisition_outcome = 'skipped', publication_outcome = 'skipped'
                WHERE run_id = %s AND acquisition_outcome = 'pending'
            """,
                (expired_id,),
            )
        if not force and _all_fresh(connection, company_id, ttl_seconds):
            return RefreshResult("fresh")

        if not force and _cooling_down(connection, scope, cooldown_seconds):
            active = connection.execute(
                """
                SELECT 1 FROM financial.refresh_run
                WHERE (company_id, provider, frequency) = (%s, %s, %s)
                    AND status = 'running' AND lease_expires_at > clock_timestamp()
                """,
                scope,
            ).fetchone()
            return RefreshResult("in_progress" if active else "cooldown")

        run_id = uuid4()
        claimed = connection.execute(
            """
            WITH clock AS (SELECT clock_timestamp() AS started)
            INSERT INTO financial.refresh_run (
                company_id, provider, frequency, run_id, source_market, source_ticker, trigger,
                started_at, lease_expires_at, status
            )
            SELECT %s, %s, %s, %s, %s, %s, %s, started,
                started + %s * interval '1 second', 'running'
            FROM clock
            ON CONFLICT (company_id, provider, frequency) WHERE status = 'running' DO NOTHING
            RETURNING run_id
        """,
            (*scope, run_id, market.lower(), ticker, trigger, lease_seconds),
        ).fetchone()
        if claimed is None:
            return RefreshResult("in_progress")

        if not force and _all_fresh(connection, company_id, ttl_seconds):
            connection.rollback()
            return RefreshResult("fresh")

        if not force and _cooling_down(connection, scope, cooldown_seconds):
            connection.rollback()
            return RefreshResult("cooldown")

        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO financial.refresh_statement
                    (company_id, provider, frequency, statement_type, run_id, request_order)
                VALUES (%s, %s, %s, %s, %s, %s)
            """,
                [(*scope, kind, run_id, order) for order, kind in enumerate(StatementType)],
            )
    return Claim(run_id, company_id, market, ticker)


def _save_revision(
    connection, claim: Claim, kind: StatementType, snapshot: StatementSnapshot
) -> int:
    scope = (claim.company_id, PROVIDER, FREQUENCY, kind)
    identity = (*scope, HASH_VERSION, snapshot.content_hash)
    metadata = snapshot.metadata
    result = connection.execute(
        """
        INSERT INTO financial.statement_revision (
            company_id, provider, frequency, statement_type, hash_version, content_hash,
            source_url, parser_version, currency, scale, fiscal_year, table_layout, first_seen_run_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (company_id, provider, frequency, statement_type, hash_version, content_hash)
            DO NOTHING
        RETURNING revision_id
    """,
        (
            *identity,
            snapshot.source_url,
            PARSER_VERSION,
            metadata.currency,
            metadata.scale,
            metadata.fiscal_year,
            Jsonb([layout.json_values() for layout in snapshot.layout]),
            claim.run_id,
        ),
    ).fetchone()
    if result is None:
        (revision_id,) = connection.execute(
            """
            SELECT revision_id FROM financial.statement_revision
            WHERE (company_id, provider, frequency, statement_type, hash_version, content_hash) =
                  (%s, %s, %s, %s, %s, %s)
        """,
            identity,
        ).fetchone()
        return revision_id

    (revision_id,) = result
    with connection.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO financial.source_observation (
                revision_id, table_index, row_index, period_end, source_label,
                raw_value, parsed_amount, value_status, value_kind
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
            [(revision_id, *cell) for cell in snapshot.cells],
        )
    return revision_id


def _coverage_regressed(previous: frozenset[date], current: frozenset[date]) -> bool:
    # A rolling provider window may drop its oldest periods as new periods arrive.
    if len(current) < len(previous):
        return True
    return bool(previous) and any(period >= min(current) for period in previous - current)


def publish_refresh(
    claim: Claim,
    retrieved_at: datetime | None,
    outcomes: dict[StatementType, StatementOutcome],
    run_error: StoredError | None = None,
    *,
    deadline: float | None = None,
) -> RefreshResult:
    if outcomes.keys() != set(StatementType):
        raise ValueError("Publication requires an outcome for each requested statement.")
    for kind, outcome in outcomes.items():
        if outcome.snapshot is not None and outcome.snapshot.source_url != statement_url(
            claim.ticker, kind
        ):
            raise ValueError("Snapshot does not match the claimed ticker and statement.")
    with connect_target() as connection:
        scope = (claim.company_id, PROVIDER, FREQUENCY)
        row = connection.execute(
            """
            SELECT status, lease_expires_at > clock_timestamp()
            FROM financial.refresh_run
            WHERE (company_id, provider, frequency, run_id) = (%s, %s, %s, %s)
                AND source_market = %s AND source_ticker = %s
            FOR UPDATE
        """,
            (*scope, claim.run_id, claim.market.lower(), claim.ticker),
        ).fetchone()
        if row is None or row[0] == "interrupted" or (row[0] == "running" and not row[1]):
            raise LeaseLost("Refresh claim is absent, interrupted, or expired.")
        if row[0] != "running":
            return RefreshResult(row[0], claim.run_id)

        current_periods = {
            item.statement_type: item.periods for item in _current(connection, claim.company_id)
        }
        accepted = 0
        for kind, outcome in outcomes.items():
            revision_id = None
            publication = outcome.publication
            error = outcome.error
            if outcome.snapshot is not None:
                if _coverage_regressed(
                    current_periods.get(kind, frozenset()), outcome.snapshot.periods
                ):
                    publication = "rejected"
                    error = StoredError(
                        "coverage_regression", "Reporting period coverage regressed.", False
                    )
                else:
                    revision_id = _save_revision(connection, claim, kind, outcome.snapshot)

            connection.execute(
                """
                UPDATE financial.refresh_statement
                SET acquisition_outcome = %s, publication_outcome = %s, revision_id = %s,
                    observation_count = %s, source_url = %s, quality_summary = %s,
                    error_code = %s, error_message = %s, retryable = %s, http_status = %s
                WHERE (company_id, provider, frequency, statement_type, run_id) = (%s, %s, %s, %s, %s)
            """,
                (
                    outcome.acquisition,
                    publication,
                    revision_id,
                    outcome.observation_count,
                    statement_url(claim.ticker, kind),
                    Jsonb(outcome.quality),
                    error.code if error else None,
                    error.message if error else None,
                    error.retryable if error else None,
                    error.http_status if error else None,
                    *scope,
                    kind,
                    claim.run_id,
                ),
            )
            if publication == "accepted":
                accepted += 1
                connection.execute(
                    """
                    INSERT INTO financial.company_statement_state (
                        company_id, provider, frequency, statement_type, accepted_run_id
                    ) VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (company_id, provider, frequency, statement_type)
                        DO UPDATE SET accepted_run_id = EXCLUDED.accepted_run_id
                """,
                    (*scope, kind, claim.run_id),
                )

        status = "failed"
        if accepted:
            status = "success" if accepted == len(outcomes) else "partial_success"
        if deadline is not None and monotonic() >= deadline:
            raise TimeoutError("Refresh publication exceeded its execution budget.")
        final = connection.execute(
            """
            UPDATE financial.refresh_run SET status = %s, completed_at = clock_timestamp(),
                retrieved_at = %s, error_code = %s, error_message = %s
            WHERE run_id = %s AND status = 'running' AND lease_expires_at > clock_timestamp()
            RETURNING run_id
        """,
            (
                status,
                retrieved_at,
                run_error.code if run_error else None,
                run_error.message if run_error else None,
                claim.run_id,
            ),
        ).fetchone()
        if final is None:
            raise LeaseLost("Lease expired during publication; publication was rolled back.")
        if deadline is not None and monotonic() >= deadline:
            raise TimeoutError("Refresh publication exceeded its execution budget.")
    return RefreshResult(status, claim.run_id)


@dataclass(frozen=True, slots=True)
class RefreshAttempt:
    started_at: datetime
    status: str
    failures: tuple[tuple[str, int | None], ...] = ()


@dataclass(frozen=True, slots=True)
class ServingState:
    now: datetime
    display_name: str | None = None
    current: tuple[CurrentStatement, ...] = ()
    accepted_run_id: UUID | None = None
    last_attempt: RefreshAttempt | None = None
    refresh_in_progress: bool = False


def read_serving_state(market: str, ticker: str) -> ServingState:
    """Pin serving pointers and attempt metadata from the same database snapshot."""
    market, ticker = normalize_company(market, ticker)
    with connect_target(repeatable_read=True) as connection:
        (now,) = connection.execute("SELECT transaction_timestamp()").fetchone()
        company = connection.execute(
            "SELECT company_id, display_name FROM financial.company WHERE market = %s AND ticker = %s",
            (market, ticker),
        ).fetchone()
        if company is None:
            return ServingState(now)
        company_id, display_name = company
        scope = (company_id, PROVIDER, FREQUENCY)
        last = connection.execute(
            """
            SELECT run_id, started_at, status, error_code, lease_expires_at > %s
            FROM financial.refresh_run WHERE (company_id, provider, frequency) = (%s, %s, %s)
            ORDER BY started_at DESC, run_id LIMIT 1
            """,
            (now, *scope),
        ).fetchone()
        accepted = connection.execute(
            """
            SELECT run_id FROM financial.refresh_run
            WHERE (company_id, provider, frequency) = (%s, %s, %s)
                AND status IN ('success', 'partial_success')
            ORDER BY completed_at DESC, run_id LIMIT 1
            """,
            scope,
        ).fetchone()
        attempt = None
        active = False
        if last:
            run_id, started, status, error_code, lease_active = last
            active = status == "running" and lease_active
            failures = connection.execute(
                """
                SELECT error_code, http_status FROM financial.refresh_statement
                WHERE run_id = %s AND error_code IS NOT NULL ORDER BY request_order
                """,
                (run_id,),
            ).fetchall()
            if error_code:
                failures.append((error_code, None))
            attempt = RefreshAttempt(
                started, status if active or status != "running" else "interrupted", tuple(failures)
            )
        return ServingState(
            now,
            display_name,
            _current(connection, company_id),
            accepted[0] if accepted else None,
            attempt,
            active,
        )


def current_statements(market: str, ticker: str) -> tuple[CurrentStatement, ...]:
    market, ticker = normalize_company(market, ticker)
    with connect_target() as connection:
        company = connection.execute(
            "SELECT company_id FROM financial.company WHERE market = %s AND ticker = %s",
            (market, ticker),
        ).fetchone()
        return _current(connection, company[0]) if company else ()


def refresh_history(market: str, ticker: str, *, limit: int = 20) -> tuple[RefreshResult, ...]:
    market, ticker = normalize_company(market, ticker)
    with connect_target() as connection:
        rows = connection.execute(
            """
            SELECT r.status, r.run_id FROM financial.refresh_run r
            JOIN financial.company c USING (company_id)
            WHERE c.market = %s AND c.ticker = %s AND r.provider = %s AND r.frequency = %s
            ORDER BY r.started_at DESC, r.run_id LIMIT %s
        """,
            (market, ticker, PROVIDER, FREQUENCY, limit),
        ).fetchall()
    return tuple(RefreshResult(*row) for row in rows)


def latest_accepted_run(market: str, ticker: str) -> UUID | None:
    """Select one actual accepted batch for consistent analysis hydration."""
    market, ticker = normalize_company(market, ticker)
    with connect_target() as connection:
        row = connection.execute(
            """
            SELECT r.run_id FROM financial.refresh_run r
            JOIN financial.company c USING (company_id)
            WHERE c.market = %s AND c.ticker = %s AND r.provider = %s AND r.frequency = %s
                AND r.status IN ('success', 'partial_success')
            ORDER BY r.completed_at DESC, r.run_id LIMIT 1
            """,
            (market, ticker, PROVIDER, FREQUENCY),
        ).fetchone()
    return row[0] if row else None


@dataclass(frozen=True, slots=True)
class SourceLineage:
    source_url: str
    first_seen_run_id: UUID
    first_seen_at: datetime
    cell: Cell


def source_lineage(reference: ObservationReference) -> SourceLineage | None:
    with connect_target() as connection:
        row = connection.execute(
            """
            SELECT v.source_url, v.first_seen_run_id, r.retrieved_at,
                o.table_index, o.row_index, o.period_end, o.source_label,
                o.raw_value, o.parsed_amount, o.value_status, o.value_kind
            FROM financial.source_observation o
            JOIN financial.statement_revision v USING (revision_id)
            JOIN financial.refresh_run r ON r.run_id = v.first_seen_run_id
            WHERE o.observation_id = %s AND v.revision_id = %s
        """,
            (reference.observation_id, reference.revision_id),
        ).fetchone()
    if row is None:
        return None
    url, run_id, seen_at, table, index, period, label, raw, amount, status, kind = row
    cell = Cell(
        table,
        index,
        period,
        label,
        raw,
        amount,
        ValueStatus(status),
        ValueKind(kind) if kind else None,
    )
    return SourceLineage(url, run_id, seen_at, cell)


def hydrate_run(run_id: UUID) -> HydratedRun | None:
    """Hydrate one immutable run's accepted results and original acquisition errors."""
    statements = []
    references = {}
    with connect_target() as connection:
        run = connection.execute(
            """
            SELECT c.market, c.ticker, r.retrieved_at
            FROM financial.refresh_run r JOIN financial.company c USING (company_id)
            WHERE r.run_id = %s AND r.status IN ('success', 'partial_success')
        """,
            (run_id,),
        ).fetchone()
        if run is None:
            return None
        market, ticker, retrieved_at = run
        attempts = connection.execute(
            """
            SELECT a.statement_type, a.revision_id, a.error_code, a.error_message, a.http_status,
                v.source_url, v.currency, v.scale, v.fiscal_year, v.table_layout
            FROM financial.refresh_statement a
            LEFT JOIN financial.statement_revision v ON v.revision_id = a.revision_id
            WHERE a.run_id = %s ORDER BY a.request_order
        """,
            (run_id,),
        ).fetchall()
        for (
            kind,
            revision,
            code,
            message,
            http,
            url,
            currency,
            scale,
            fiscal_year,
            layout,
        ) in attempts:
            kind = StatementType(kind)
            if revision is None:
                if code in {item.value for item in ErrorKind}:
                    statements.append(
                        StatementResult(
                            kind,
                            statement_url(ticker, kind),
                            error=AcquisitionError(kind, ErrorKind(code), message, http),
                        )
                    )
                continue
            rows = connection.execute(
                """
                SELECT observation_id, table_index, row_index, period_end, source_label,
                    raw_value, parsed_amount, value_status, value_kind
                FROM financial.source_observation WHERE revision_id = %s
            """,
                (revision,),
            ).fetchall()
            headings = {table[0]: table[1] for table in layout}
            cells = []
            for observation_id, table, row, period, label, raw, amount, status, value_kind in rows:
                cells.append(
                    Cell(
                        table,
                        row,
                        period,
                        label,
                        raw,
                        amount,
                        ValueStatus(status),
                        ValueKind(value_kind) if value_kind else None,
                    )
                )
                position = SourcePosition(len(statements), table, headings[table], row, period)
                references[position] = ObservationReference(revision, observation_id)
            statements.append(
                hydrate_statement(
                    kind, url, PageMetadata(currency, scale, fiscal_year), layout, tuple(cells)
                )
            )
    return HydratedRun(
        AcquisitionResult(market, ticker, PROVIDER_NAME, retrieved_at, tuple(statements)),
        references,
    )
