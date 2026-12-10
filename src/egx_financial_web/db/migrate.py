"""Apply ordered SQL migrations with the development migration role."""

import hashlib
import re
from pathlib import Path

from .connection import connect_migration

_MIGRATION = re.compile(r"([0-9]{3,})_[a-z0-9_]+\.sql")
_SQL_DIRECTORY = Path(__file__).resolve().parents[3] / "sql"
_MIGRATION_LOCK = 19_235_006


def migrate(directory: Path = _SQL_DIRECTORY) -> tuple[str, ...]:
    files = []
    for path in sorted(directory.glob("*.sql")):
        match = _MIGRATION.fullmatch(path.name)
        if match is None:
            raise ValueError(f"Invalid migration filename: {path.name}")
        files.append((match[1], path.read_bytes()))
    versions = [version for version, _ in files]
    if not versions or len({int(version) for version in versions}) != len(versions):
        raise ValueError("Expected at least one migration and unique version numbers.")
    files.sort(key=lambda item: int(item[0]))

    applied = []
    with connect_migration() as connection:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        connection.execute("CREATE SCHEMA IF NOT EXISTS financial")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS financial.schema_migration (
                version text PRIMARY KEY,
                checksum text NOT NULL CHECK (checksum ~ '^[a-f0-9]{64}$'),
                applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
            )
        """)
        recorded = dict(
            connection.execute(
                "SELECT version, checksum FROM financial.schema_migration"
            ).fetchall()
        )
        if recorded.keys() - set(versions):
            raise ValueError("An applied migration is absent from the migration directory.")
        if set(recorded) != {version for version, _ in files[: len(recorded)]}:
            raise ValueError("A new migration precedes an already applied migration.")
        for version, content in files:
            checksum = hashlib.sha256(content).hexdigest()
            if version in recorded:
                if recorded[version] != checksum:
                    raise ValueError(f"Checksum mismatch for applied migration {version}.")
                continue
            connection.execute(content.decode("utf-8"), prepare=False)
            connection.execute(
                "INSERT INTO financial.schema_migration (version, checksum) VALUES (%s, %s)",
                (version, checksum),
            )
            applied.append(version)
    return tuple(applied)


if __name__ == "__main__":
    applied = migrate()
    print(f"Applied migrations: {', '.join(applied)}" if applied else "Migrations are up to date.")
