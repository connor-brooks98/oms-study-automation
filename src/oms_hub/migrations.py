"""Schema v53: lecture materials, ingestion, tracker and settings, plus the Level 1 Hub.

Accepted starting points:

* an empty database, which is created at the current version;
* a v43 database, which gains the Level 1 Hub tables and their seed (v44), then v45 to v53;
* a v44 database, which gains the assessment and related-suggestion tables, the
  blueprint columns on missed questions and the new seed rows in place (v45), then v46
  to v53;
* a v45 database, which gains the dedicated day-plan table, the removed and
  dismissed columns on school events and the new seed rows in place (v46), then v47 to v53;
* a v46 database, whose Anki queue items gain an optional card ID in place (v47), then v48
  to v53;
* a v47 database, which gains the TrueLearn report tables in place (v48), then v49 to v53;
* a v48 database, which gains the lecture card deck table in place (v49), then v50 to v53;
* a v49 database, which gains the class grade tables in place (v50), then v51 to v53;
* a v50 database, which gains the tables for the owner's choices on a deck in place (v51),
  then v52 and v53;
* a v51 database, which gains the lab slides table in place (v52), then v53;
* a v52 database, whose report misses gain the model that picked their cards in place (v53);
* a database already at v53, which is validated and left unchanged.

Anything else is refused. The Mac mini Hub starts from an empty database: the
NUC's v42 data is not carried over (owner, Dec 7 2026: "those dont need to be
moved over from the nuc. Those classes are over."), so neither the historical
upgrade chain nor the v42 retirement is kept.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Connection, Table, inspect, text
from sqlalchemy.schema import CreateColumn

from oms_hub.boards.models import (
    BOARDS_MODELS,
    AnkiQueueItemModel,
    AssessmentModel,
    DedicatedDayOverrideModel,
    MissedQuestionModel,
    RelatedSuggestionModel,
    SchoolEventModel,
)
from oms_hub.boards.report_models import REPORT_MODELS, ReportMissModel
from oms_hub.boards.seed import seed_boards
from oms_hub.grades.models import GRADE_MODELS
from oms_hub.labs.models import LAB_MODELS
from oms_hub.lecture_cards.models import LECTURE_REVIEW_MODELS, LectureDeckModel
from oms_hub.models import (
    Base,
    LecturePassResourceModel,
    SchemaVersionModel,
)

if TYPE_CHECKING:
    from oms_hub.db import Database

LATEST_SCHEMA_VERSION = 53
_LEVEL1_BASE_VERSION = 43
_LEVEL1_MVP1_VERSION = 44
_LEVEL1_MVP2_VERSION = 45
_LEVEL1_MVP3_VERSION = 46
_CARD_QUEUE_VERSION = 47
_REPORT_VERSION = 48
_LECTURE_DECK_VERSION = 49
_GRADES_VERSION = 50
_LECTURE_REVIEW_VERSION = 51
_LAB_VERSION = 52

# v45 additions: new tables, and new missed-question columns with their CHECK names.
_V45_MODELS = (AssessmentModel, RelatedSuggestionModel)
_V45_MISSED_COLUMNS = {
    "blueprint_version": None,
    "dim1_competency": "ck_boards_missed_dim1",
    "dim2_presentation": "ck_boards_missed_dim2",
    "related_searched_at": None,
}

# v46 additions: the dedicated day-plan table and the school-event sync columns.
_V46_MODELS = (DedicatedDayOverrideModel,)
_V46_EVENT_COLUMNS: dict[str, str | None] = {
    "removed_at": None,
    "dismissed_at": None,
}

# Pass tracker resources offered before the owner adds their own with "Other".
DEFAULT_PASS_RESOURCES = ("Lecture", "Anki")


class MigrationRefused(RuntimeError):
    """The database cannot be brought to the current schema safely."""


def kept_tables() -> frozenset[str]:
    return frozenset(Base.metadata.tables)


def migrate_database(database: Database) -> None:
    version = _schema_version(database)
    if version is None:
        _create_baseline(database)
    elif version not in (
        _LEVEL1_BASE_VERSION,
        _LEVEL1_MVP1_VERSION,
        _LEVEL1_MVP2_VERSION,
        _LEVEL1_MVP3_VERSION,
        _CARD_QUEUE_VERSION,
        _REPORT_VERSION,
        _LECTURE_DECK_VERSION,
        _GRADES_VERSION,
        _LECTURE_REVIEW_VERSION,
        _LAB_VERSION,
        LATEST_SCHEMA_VERSION,
    ):
        raise MigrationRefused(
            f"schema version {version}: this Study Hub starts from an empty database; "
            "point it at a new database file"
        )
    else:
        if version == _LEVEL1_BASE_VERSION:
            _add_level1_tables(database)
            version = _LEVEL1_MVP1_VERSION
        if version == _LEVEL1_MVP1_VERSION:
            _upgrade_v44_to_v45(database)
            version = _LEVEL1_MVP2_VERSION
        if version == _LEVEL1_MVP2_VERSION:
            _upgrade_v45_to_v46(database)
            version = _LEVEL1_MVP3_VERSION
        if version == _LEVEL1_MVP3_VERSION:
            _upgrade_v46_to_v47(database)
            version = _CARD_QUEUE_VERSION
        if version == _CARD_QUEUE_VERSION:
            _upgrade_v47_to_v48(database)
            version = _REPORT_VERSION
        if version == _REPORT_VERSION:
            _upgrade_v48_to_v49(database)
            version = _LECTURE_DECK_VERSION
        if version == _LECTURE_DECK_VERSION:
            _upgrade_v49_to_v50(database)
            version = _GRADES_VERSION
        if version == _GRADES_VERSION:
            _upgrade_v50_to_v51(database)
            version = _LECTURE_REVIEW_VERSION
        if version == _LECTURE_REVIEW_VERSION:
            _upgrade_v51_to_v52(database)
            version = _LAB_VERSION
        if version == _LAB_VERSION:
            _upgrade_v52_to_v53(database)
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
    """v43 → v44: create the ``boards_*`` tables, seed them, then record the version.

    The tables are created in their current shape, so the v45 and v46 steps that
    follow find their tables and columns already there and skip them.
    """
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in BOARDS_MODELS],
    )
    seed_boards(database)
    _record_version(database, _LEVEL1_MVP1_VERSION)


def _upgrade_v44_to_v45(database: Database) -> None:
    """v44 → v45 in place: new tables, blueprint columns on misses, seed, then the version.

    Every step skips what already exists, so an upgrade interrupted before the
    version was recorded can simply run again.
    """
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in _V45_MODELS],
    )
    missed = Base.metadata.tables[MissedQuestionModel.__tablename__]
    with database.engine.begin() as connection:
        present = {column["name"] for column in inspect(connection).get_columns(missed.name)}
        for name, check in _V45_MISSED_COLUMNS.items():
            if name not in present:
                column = _column_ddl(connection, missed, name, check)
                connection.execute(text(f"ALTER TABLE {missed.name} ADD COLUMN {column}"))
    seed_boards(database)
    _record_version(database, _LEVEL1_MVP2_VERSION)


def _upgrade_v45_to_v46(database: Database) -> None:
    """v45 → v46 in place: the day-plan table, event sync columns, seed, then the version.

    Every step skips what already exists, so an upgrade interrupted before the
    version was recorded can simply run again.
    """
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in _V46_MODELS],
    )
    events = Base.metadata.tables[SchoolEventModel.__tablename__]
    with database.engine.begin() as connection:
        present = {column["name"] for column in inspect(connection).get_columns(events.name)}
        for name, check in _V46_EVENT_COLUMNS.items():
            if name not in present:
                column = _column_ddl(connection, events, name, check)
                connection.execute(text(f"ALTER TABLE {events.name} ADD COLUMN {column}"))
    seed_boards(database)
    _record_version(database, _LEVEL1_MVP3_VERSION)


def _upgrade_v46_to_v47(database: Database) -> None:
    """v46 → v47 in place: an Anki queue item may name one card instead of its whole note."""
    items = Base.metadata.tables[AnkiQueueItemModel.__tablename__]
    with database.engine.begin() as connection:
        present = {column["name"] for column in inspect(connection).get_columns(items.name)}
        if "card_id" not in present:
            column = _column_ddl(connection, items, "card_id", None)
            connection.execute(text(f"ALTER TABLE {items.name} ADD COLUMN {column}"))
    _record_version(database, _CARD_QUEUE_VERSION)


def _upgrade_v47_to_v48(database: Database) -> None:
    """v47 → v48 in place: the TrueLearn report tables."""
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in REPORT_MODELS],
    )
    _record_version(database, _REPORT_VERSION)


def _upgrade_v48_to_v49(database: Database) -> None:
    """v48 → v49 in place: the lecture card deck table."""
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[LectureDeckModel.__tablename__]],
    )
    _record_version(database, _LECTURE_DECK_VERSION)


def _upgrade_v49_to_v50(database: Database) -> None:
    """v49 → v50 in place: the class grade tables."""
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in GRADE_MODELS],
    )
    _record_version(database, _GRADES_VERSION)


def _upgrade_v50_to_v51(database: Database) -> None:
    """v50 → v51 in place: the owner's choices on a deck, and what became of its cards."""
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in LECTURE_REVIEW_MODELS],
    )
    _record_version(database, _LECTURE_REVIEW_VERSION)


def _upgrade_v51_to_v52(database: Database) -> None:
    """v51 → v52 in place: the lab slides table."""
    Base.metadata.create_all(
        database.engine,
        tables=[Base.metadata.tables[model.__tablename__] for model in LAB_MODELS],
    )
    _record_version(database, _LAB_VERSION)


def _upgrade_v52_to_v53(database: Database) -> None:
    """v52 → v53 in place: which model picked the cards for each missed question."""
    misses = Base.metadata.tables[ReportMissModel.__tablename__]
    with database.engine.begin() as connection:
        present = {column["name"] for column in inspect(connection).get_columns(misses.name)}
        if "picked_by" not in present:
            column = _column_ddl(connection, misses, "picked_by", "ck_boards_report_miss_picker")
            connection.execute(text(f"ALTER TABLE {misses.name} ADD COLUMN {column}"))
    _record_version(database, LATEST_SCHEMA_VERSION)


def _column_ddl(connection: Connection, table: Table, name: str, check: str | None) -> str:
    """The mapped column's definition, with its CHECK as a column constraint."""
    ddl = str(CreateColumn(table.c[name]).compile(dialect=connection.dialect))
    if check is None:
        return ddl
    (constraint,) = (
        constraint
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint) and constraint.name == check
    )
    return f"{ddl} CONSTRAINT {check} CHECK ({constraint.sqltext})"


def _record_version(database: Database, version: int) -> None:
    with database.engine.begin() as connection:
        connection.execute(
            text("UPDATE schema_version SET version=:version WHERE id=1"),
            {"version": version},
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
