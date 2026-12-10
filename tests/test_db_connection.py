from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest

from egx_financial_web.db import connection as db

SOURCE = "SOURCE_DATABASE_URL"
TARGET = "TARGET_DATABASE_URL"
VALID_SOURCE = "postgresql://reader@localhost/egx_financial_db"
VALID_TARGET = "postgresql://writer@localhost/egx_web_dev"


@pytest.fixture
def driver(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(db.psycopg, "connect", connect)
    return connect


@pytest.mark.parametrize(
    ("open_connection", "variable"),
    [
        (db.connect_source, SOURCE),
        (db.connect_target, TARGET),
    ],
)
def test_missing_configuration(monkeypatch, driver, open_connection, variable):
    monkeypatch.delenv(variable, raising=False)

    with pytest.raises(db.DatabaseSafetyError, match=f"{variable} is required"), open_connection():
        pytest.fail("A connection was yielded")

    driver.assert_not_called()


@pytest.mark.parametrize(
    ("open_connection", "variable", "url", "message"),
    [
        (db.connect_source, SOURCE, "not-a-url", "valid PostgreSQL URL"),
        (
            db.connect_target,
            TARGET,
            "postgresql://test:EXAMPLE_ONLY%ZZ@localhost/egx_web_dev",
            "valid PostgreSQL URL",
        ),
        (db.connect_source, SOURCE, VALID_TARGET, "explicitly name egx_financial_db"),
        (db.connect_target, TARGET, VALID_SOURCE, "explicitly name egx_web_dev"),
        (db.connect_target, TARGET, "postgresql://localhost", "explicitly name egx_web_dev"),
        (
            db.connect_target,
            TARGET,
            VALID_TARGET + "?dbname=postgres",
            "explicitly name egx_web_dev",
        ),
        (db.connect_source, SOURCE, VALID_SOURCE + "?options=-c", "must omit"),
        (db.connect_target, TARGET, VALID_TARGET + "?service=alternate", "must omit"),
        (db.connect_source, SOURCE, VALID_SOURCE + "?replication=true", "must omit"),
    ],
)
def test_invalid_configuration(monkeypatch, driver, open_connection, variable, url, message):
    monkeypatch.setenv(variable, url)

    with pytest.raises(db.DatabaseSafetyError, match=message) as error, open_connection():
        pytest.fail("A connection was yielded")

    assert "EXAMPLE_ONLY" not in str(error.value)
    driver.assert_not_called()


def test_source_is_read_only_before_first_query(monkeypatch, driver):
    monkeypatch.setenv(SOURCE, VALID_SOURCE)
    connection = driver.return_value.__enter__.return_value

    def check_mode(sql):
        assert connection.read_only is True
        assert "transaction_read_only" in sql
        return MagicMock(**{"fetchone.return_value": ("egx_financial_db", "on")})

    connection.execute.side_effect = check_mode

    with db.connect_source() as opened:
        assert opened is connection

    driver.assert_called_once_with(
        host="localhost",
        user="reader",
        dbname="egx_financial_db",
        options="-c default_transaction_read_only=on",
        autocommit=False,
    )


def test_target_yields_writable_connection(monkeypatch, driver):
    monkeypatch.setenv(TARGET, VALID_TARGET)
    connection = driver.return_value.__enter__.return_value
    connection.execute.return_value.fetchone.return_value = ("egx_web_dev", "off")

    with db.connect_target() as opened:
        assert opened is connection

    driver.assert_called_once_with(
        host="localhost", user="writer", dbname="egx_web_dev", autocommit=False
    )


@pytest.mark.parametrize(
    ("open_connection", "variable", "url", "state", "message"),
    [
        (
            db.connect_source,
            SOURCE,
            VALID_SOURCE,
            ("egx_web_dev", "on"),
            "connect to egx_financial_db",
        ),
        (
            db.connect_target,
            TARGET,
            VALID_TARGET,
            ("egx_financial_db", "off"),
            "connect to egx_web_dev",
        ),
        (
            db.connect_source,
            SOURCE,
            VALID_SOURCE,
            ("egx_financial_db", "off"),
            "read-only transaction",
        ),
        (db.connect_target, TARGET, VALID_TARGET, ("egx_web_dev", "on"), "read-write transaction"),
    ],
)
def test_rejects_unexpected_server_state(
    monkeypatch, driver, open_connection, variable, url, state, message
):
    monkeypatch.setenv(variable, url)
    driver.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = state

    with pytest.raises(db.DatabaseSafetyError, match=message), open_connection():
        pytest.fail("A connection was yielded")

    assert driver.return_value.__exit__.call_args.args[0] is db.DatabaseSafetyError


def test_example_contains_only_database_credential_placeholders():
    example = Path(__file__).resolve().parents[1] / ".env.example"
    settings = dict(
        line.split("=", 1)
        for line in example.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )

    for variable, database in [(SOURCE, "egx_financial_db"), (TARGET, "egx_web_dev")]:
        url = urlsplit(settings[variable])
        assert url.hostname == "localhost"
        assert url.path == f"/{database}"
        assert url.password == "REPLACE_ME"
        assert not url.query
