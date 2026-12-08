"""Schema baseline: the Hub starts from an empty database (or v43-v45) and refuses anything else."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from oms_hub.db import Database
from oms_hub.migrations import (
    DEFAULT_PASS_RESOURCES,
    LATEST_SCHEMA_VERSION,
    MigrationRefused,
    kept_tables,
)


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _tables(path: Path) -> set[str]:
    with _connect(path) as connection:
        return {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }


def _version(path: Path) -> int:
    with _connect(path) as connection:
        return connection.execute("SELECT version FROM schema_version WHERE id=1").fetchone()[0]


def _migrate(path: Path) -> None:
    database = Database(f"sqlite:///{path}")
    try:
        database.migrate()
    finally:
        database.close()


def test_fresh_database_is_created_at_v46_with_only_kept_tables(tmp_path):
    path = tmp_path / "hub.db"
    _migrate(path)
    assert _version(path) == LATEST_SCHEMA_VERSION == 46
    assert _tables(path) == set(kept_tables())
    with _connect(path) as connection:
        resources = connection.execute("SELECT name FROM lecture_pass_resources ORDER BY id")
        assert tuple(row[0] for row in resources) == DEFAULT_PASS_RESOURCES
        assert connection.execute("SELECT COUNT(*) FROM transcript_prompt_versions").fetchone() == (
            0,
        )


def test_migrating_twice_is_a_no_op(tmp_path):
    path = tmp_path / "hub.db"
    _migrate(path)
    tables = _tables(path)

    _migrate(path)

    assert _version(path) == 46
    assert _tables(path) == tables
    with _connect(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM lecture_pass_resources").fetchone() == (
            len(DEFAULT_PASS_RESOURCES),
        )


@pytest.mark.parametrize("version", [41, 42, 47])
def test_other_schema_versions_are_refused_without_changes(tmp_path, version):
    path = tmp_path / "hub.db"
    _migrate(path)
    with _connect(path) as connection:
        connection.execute("UPDATE schema_version SET version=? WHERE id=1", (version,))
    tables = _tables(path)

    with pytest.raises(MigrationRefused, match="starts from an empty database"):
        _migrate(path)

    assert _version(path) == version
    assert _tables(path) == tables


def test_unknown_table_at_current_version_is_refused(tmp_path):
    path = tmp_path / "hub.db"
    _migrate(path)
    with _connect(path) as connection:
        connection.execute("CREATE TABLE quiz_outputs (id INTEGER PRIMARY KEY)")

    with pytest.raises(MigrationRefused, match="unexpected=\\['quiz_outputs'\\]"):
        _migrate(path)


def test_tables_without_a_schema_version_are_refused(tmp_path):
    path = tmp_path / "hub.db"
    with _connect(path) as connection:
        connection.execute("CREATE TABLE lectures (id INTEGER PRIMARY KEY)")

    with pytest.raises(MigrationRefused, match="no schema version"):
        _migrate(path)
