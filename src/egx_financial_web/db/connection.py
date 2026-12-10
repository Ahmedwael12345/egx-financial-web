"""Guarded PostgreSQL connections for the financial source and development target."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import psycopg
from psycopg.conninfo import conninfo_to_dict


class DatabaseSafetyError(RuntimeError):
    """A database configuration or connection failed a safety check."""


@dataclass(frozen=True, slots=True)
class TargetTimeouts:
    connect_seconds: int = 2
    statement_ms: int = 3000
    lock_ms: int = 750


_target_timeouts: ContextVar[TargetTimeouts | None] = ContextVar("target_timeouts", default=None)


@contextmanager
def bounded_target(timeouts: TargetTimeouts) -> Iterator[None]:
    token = _target_timeouts.set(timeouts)
    try:
        yield
    finally:
        _target_timeouts.reset(token)


def _connection_parameters(variable: str, expected_database: str) -> dict[str, str]:
    url = os.environ.get(variable, "").strip()
    if not url:
        raise DatabaseSafetyError(f"{variable} is required")
    if not url.startswith(("postgresql://", "postgres://")):
        raise DatabaseSafetyError(f"{variable} must be a valid PostgreSQL URL")

    try:
        parameters = conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        raise DatabaseSafetyError(f"{variable} must be a valid PostgreSQL URL") from None

    if parameters.keys() & {"service", "options", "replication"}:
        raise DatabaseSafetyError(f"{variable} must omit service, options, and replication")
    if parameters.get("dbname") != expected_database:
        raise DatabaseSafetyError(f"{variable} must explicitly name {expected_database}")

    return parameters


@contextmanager
def _connect(
    variable: str, expected_database: str, *, read_only: bool, repeatable_read: bool = False
) -> Iterator[psycopg.Connection]:
    parameters = _connection_parameters(variable, expected_database)
    if read_only:
        parameters["options"] = "-c default_transaction_read_only=on"

    timeouts = _target_timeouts.get() if variable == "TARGET_DATABASE_URL" else None
    if timeouts is not None:
        parameters["connect_timeout"] = str(timeouts.connect_seconds)
        parameters["options"] = (
            f"-c statement_timeout={timeouts.statement_ms} -c lock_timeout={timeouts.lock_ms}"
        )

    with psycopg.connect(**parameters, autocommit=False) as connection:
        if repeatable_read:
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        if read_only:
            connection.read_only = True

        state = connection.execute(
            "SELECT pg_catalog.current_database(), "
            "pg_catalog.current_setting('transaction_read_only')"
        ).fetchone()
        if state is None or state[0] != expected_database:
            raise DatabaseSafetyError(f"{variable} must connect to {expected_database}")
        if state[1] != ("on" if read_only else "off"):
            mode = "read-only" if read_only else "read-write"
            raise DatabaseSafetyError(f"{variable} must open a {mode} transaction")

        yield connection


@contextmanager
def connect_source() -> Iterator[psycopg.Connection]:
    """Open a read-only transaction using the configured SELECT-only role."""
    with _connect("SOURCE_DATABASE_URL", "egx_financial_db", read_only=True) as connection:
        yield connection


@contextmanager
def connect_target(*, repeatable_read: bool = False) -> Iterator[psycopg.Connection]:
    """Open a transaction on the writable development database."""
    with _connect(
        "TARGET_DATABASE_URL", "egx_web_dev", read_only=False, repeatable_read=repeatable_read
    ) as connection:
        yield connection


@contextmanager
def connect_migration() -> Iterator[psycopg.Connection]:
    """Open a guarded development transaction with the operator's DDL role."""
    with _connect("TARGET_MIGRATION_DATABASE_URL", "egx_web_dev", read_only=False) as connection:
        yield connection
