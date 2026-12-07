"""Schema v44: lecture materials, ingestion, tracker and settings, plus the Level 1 Hub.

Accepted starting points:

* an empty database, which is created at the current version;
* a v43 database, which gains the Level 1 Hub tables and their seed (v44);
* a database already at v44, which is validated and left unchanged.

Anything else is refused. The Mac mini Hub starts from an empty database: the
NUC's v42 data is not carried over (owner, Dec 7 2026: "those dont need to be
moved over from the nuc. Those classes are over."), so neither the historical
upgrade chain nor the v42 retirement is kept.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from sqlalchemy import inspect, text

from oms_hub.boards.models import BOARDS_MODELS
from oms_hub.boards.seed import seed_boards
from oms_hub.models import (
    Base,
    LecturePassResourceModel,
    SchemaVersionModel,
)

if TYPE_CHECKING:
    from oms_hub.db import Database

LATEST_SCHEMA_VERSION = 44
_LEVEL1_BASE_VERSION = 43

# Exam tracker resources offered before the owner adds their own.
DEFAULT_PASS_RESOURCES = ("Lecture", "Anki", "Lecture outline", "Practice questions")


class MigrationRefused(RuntimeError):
    """The database cannot be brought to the current schema safely."""


def kept_tables() -> frozenset[str]:
    return frozenset(Base.metadata.tables)


def migrate_database(database: Database) -> None:
    version = _schema_version(database)
    if version is None:
        _create_baseline(database)
    elif version == _LEVEL1_BASE_VERSION:
        _add_level1_tables(database)
    elif version != LATEST_SCHEMA_VERSION:
        raise MigrationRefused(
            f"schema version {version}: this Study Hub starts from an empty database; "
            "point it at a new database file"
        )
    _validate_current(database)


def _schema_version(database: Database) -> int | None:
    inspector = inspect(database.engine)
    if not inspector.has_table("schema_version"):
        user_tables = [
            name for name in inspector.get_table_names() if not name.startswith("sqlite_")
        ]
        if user_tables:
            raise MigrationRefused(
                "database has tables but no schema version: " + ", ".join(sorted(user_tables))
            )
        return None
    with database.engine.connect() as connection:
        version = connection.execute(
            text("SELECT version FROM schema_version WHERE id=1")
        ).scalar_one_or_none()
    if version is None:
        raise MigrationRefused("schema_version table has no version row")
    return int(version)


def _create_baseline(database: Database) -> None:
    database.create_schema()
    with database.session() as session:
        session.add_all(LecturePassResourceModel(name=name) for name in DEFAULT_PASS_RESOURCES)
        session.add(SchemaVersionModel(id=1, version=LATEST_SCHEMA_VERSION))
    seed_boards(database)


def _add_level1_tables(database: Database) -> None:
    """v43 → v44: create the ``boards_*`` tables, seed them, then record the version."""
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in BOARDS_MODELS],
    )
    seed_boards(database)
    with database.engine.begin() as connection:
        connection.execute(
            text("UPDATE schema_version SET version=:version WHERE id=1"),
            {"version": LATEST_SCHEMA_VERSION},
        )


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _dangling_references(connection: sqlite3.Connection) -> str:
    tables = _table_names(connection)
    dangling = sorted(
        f"{table}->{row[2]}"
        for table in tables
        for row in connection.execute(f"PRAGMA foreign_key_list('{table}')")
        if row[2] not in tables
    )
    return ", ".join(dangling)


def _validate_current(database: Database) -> None:
    """Exactly the mapped tables exist, with their mapped columns."""
    inspector = inspect(database.engine)
    tables = {name for name in inspector.get_table_names() if not name.startswith("sqlite_")}
    kept = kept_tables()
    missing = sorted(kept - tables)
    extra = sorted(tables - kept)
    if missing or extra:
        raise MigrationRefused(
            f"schema v{LATEST_SCHEMA_VERSION} mismatch: missing={missing} unexpected={extra}"
        )
    for name, table in Base.metadata.tables.items():
        present = {column["name"] for column in inspector.get_columns(name)}
        absent = sorted({column.name for column in table.columns} - present)
        if absent:
            raise MigrationRefused(f"{name} is missing columns: {', '.join(absent)}")
    with database.engine.connect() as connection:
        driver = connection.connection.driver_connection
        if isinstance(driver, sqlite3.Connection):
            dangling = _dangling_references(driver)
            if dangling:
                raise MigrationRefused("tables reference missing tables: " + dangling)
