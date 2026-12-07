"""Schema v43: quiz and outline data retire; lectures, uploads and revisions survive."""

import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from oms_hub.db import Database
from oms_hub.migrations import (
    DEFAULT_PASS_RESOURCES,
    LATEST_SCHEMA_VERSION,
    NEW_TABLES,
    RETIRED_TABLES,
    UNMAPPED_TABLES,
    MigrationRefused,
    _without_retired_reference,
    kept_tables,
)

SCHEMA_V42 = Path(__file__).parents[1] / "fixtures" / "schema_v42.sql"
IMPORT_ID = str(uuid.UUID(int=7))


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


def _insert(connection: sqlite3.Connection, table: str, **values: object) -> None:
    """Insert a row, filling NOT NULL columns without defaults with placeholders."""
    for _, name, kind, notnull, default, pk in connection.execute(f"PRAGMA table_info('{table}')"):
        if name in values or not notnull or default is not None or pk:
            continue
        values[name] = 0 if "INT" in kind.upper() or "BOOL" in kind.upper() else f"{name}-x"
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    connection.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values()))


def _v42_database(path: Path) -> None:
    with _connect(path) as connection:
        connection.executescript(SCHEMA_V42.read_text())
        _insert(connection, "schema_version", id=1, version=42)
        _insert(connection, "lectures", id=1)
        _insert(connection, "upload_batches", id="batch-1")
        _insert(connection, "upload_items", id="item-1", batch_id="batch-1", lecture_id=1)
        _insert(
            connection,
            "study_revisions",
            id=1,
            upload_item_id="item-1",
            lecture_id=1,
            kind="slides",
            provenance_kind="imported_derived",
            import_id=IMPORT_ID,
            current=1,
            state="current",
        )
        _insert(connection, "study_usage", id=1, revision_id=1)
        _insert(
            connection,
            "ingestion_jobs",
            id=1,
            upload_item_id="item-1",
            backend="codex_subscription",
        )
        _insert(
            connection, "llm_task_assignments", task="transcripts", provider="gemini", model="g"
        )
        _insert(connection, "study_prompt_settings", kind="transcript", path="C:/prompt.md")
        _insert(connection, "lecture_steps", id=1, lecture_id=1, name="slides_filed")
        _insert(connection, "lecture_steps", id=2, lecture_id=1, name="quiz_published")
        _insert(connection, "process_controls", family="ingestion", job_id="1")
        _insert(connection, "process_controls", family="studio", job_id="5")
        _insert(connection, "generation_jobs", id=1, lecture_id=1, pdf_revision_id=1)
        _insert(
            connection,
            "existing_artifact_imports",
            id=IMPORT_ID,
            lecture_id=1,
            slide_revision_id=1,
            outline_id=1,
        )
        _insert(connection, "outline_outputs", id=1, lecture_id=1, job_id=1, import_id=IMPORT_ID)
        _insert(connection, "quiz_outputs", id=1, lecture_id=1, job_id=1)
        _insert(connection, "published_quizzes", token="quiz-token", lecture_id=1, job_id=1)
        _insert(connection, "anki_curation_jobs", id="anki-job-1", lecture_id=1)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def _migrate(path: Path) -> None:
    database = Database(f"sqlite:///{path}")
    try:
        database.migrate()
    finally:
        database.close()


def test_fresh_database_is_created_at_v43_with_only_kept_tables(tmp_path):
    path = tmp_path / "hub.db"
    _migrate(path)
    assert _version(path) == LATEST_SCHEMA_VERSION == 43
    assert _tables(path) == set(kept_tables())
    with _connect(path) as connection:
        resources = connection.execute("SELECT name FROM lecture_pass_resources ORDER BY id")
        assert tuple(row[0] for row in resources) == DEFAULT_PASS_RESOURCES


def test_kept_retired_and_unmapped_tables_partition_the_v42_schema(tmp_path):
    path = tmp_path / "v42.db"
    with _connect(path) as connection:
        connection.executescript(SCHEMA_V42.read_text())
    tables = _tables(path)
    kept = set(kept_tables())
    assert not NEW_TABLES & tables and NEW_TABLES <= kept
    assert (kept - NEW_TABLES) | RETIRED_TABLES | UNMAPPED_TABLES == tables
    assert not kept & RETIRED_TABLES and not kept & UNMAPPED_TABLES
    assert not RETIRED_TABLES & UNMAPPED_TABLES


def test_v42_database_loses_quiz_and_outline_data_and_keeps_lecture_materials(tmp_path):
    path = tmp_path / "hub.db"
    _v42_database(path)
    with _connect(path) as connection:
        indexes_before = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='study_revisions' AND sql IS NOT NULL"
            )
        }

    _migrate(path)

    assert _version(path) == 43
    tables = _tables(path)
    assert not tables & RETIRED_TABLES
    assert "anki_curation_jobs" in tables
    with _connect(path) as connection:
        assert connection.execute("SELECT id FROM lectures").fetchall() == [(1,)]
        assert connection.execute("SELECT id FROM upload_items").fetchall() == [("item-1",)]
        assert connection.execute(
            "SELECT id, provenance_kind, import_id, current FROM study_revisions"
        ).fetchall() == [(1, "imported_derived", IMPORT_ID, 1)]
        assert connection.execute("SELECT revision_id FROM study_usage").fetchall() == [(1,)]
        # The retired ChatGPT backend's jobs now clean through OpenAI.
        assert connection.execute(
            "SELECT upload_item_id, backend FROM ingestion_jobs"
        ).fetchall() == [("item-1", "legacy_api")]
        # The prompt table starts empty: cleaning waits until a prompt is saved.
        assert connection.execute("SELECT COUNT(*) FROM transcript_prompt_versions").fetchone() == (
            0,
        )
        # Task assignments and the old prompt path stay as unmapped history.
        assert connection.execute("SELECT provider FROM llm_task_assignments").fetchall() == [
            ("gemini",)
        ]
        assert connection.execute("SELECT path FROM study_prompt_settings").fetchall() == [
            ("C:/prompt.md",)
        ]
        assert connection.execute("SELECT id FROM anki_curation_jobs").fetchall() == [
            ("anki-job-1",)
        ]
        assert connection.execute("SELECT name FROM lecture_steps").fetchall() == [
            ("slides_filed",)
        ]
        assert connection.execute("SELECT family FROM process_controls").fetchall() == [
            ("ingestion",)
        ]
        references = {
            row[2] for row in connection.execute("PRAGMA foreign_key_list('study_revisions')")
        }
        assert references == {"upload_items", "lectures"}
        indexes_after = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='study_revisions' AND sql IS NOT NULL"
            )
        }
        assert indexes_after == indexes_before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_v42_retirement_keeps_a_verified_backup_beside_the_database(tmp_path):
    path = tmp_path / "hub.db"
    _v42_database(path)

    _migrate(path)

    backups = sorted(tmp_path.glob("hub.db.pre-v43-*.sqlite"))
    assert len(backups) == 1
    assert _version(backups[0]) == 42
    assert {"quiz_outputs", "outline_outputs", "published_quizzes"} <= _tables(backups[0])


def test_migrating_twice_is_a_no_op(tmp_path):
    path = tmp_path / "hub.db"
    _v42_database(path)
    _migrate(path)
    tables = _tables(path)

    _migrate(path)

    assert _version(path) == 43
    assert _tables(path) == tables
    assert len(list(tmp_path.glob("hub.db.pre-v43-*.sqlite"))) == 1


def test_older_schema_is_refused_without_changes(tmp_path):
    path = tmp_path / "hub.db"
    _v42_database(path)
    with _connect(path) as connection:
        connection.execute("UPDATE schema_version SET version=41 WHERE id=1")
    tables = _tables(path)

    with pytest.raises(MigrationRefused, match="upgrade this database to schema 42"):
        _migrate(path)

    assert _version(path) == 41
    assert _tables(path) == tables


def test_unknown_table_aborts_retirement_atomically(tmp_path):
    path = tmp_path / "hub.db"
    _v42_database(path)
    with _connect(path) as connection:
        connection.execute("CREATE TABLE operator_notes (id INTEGER PRIMARY KEY)")
    tables = _tables(path)

    with pytest.raises(MigrationRefused, match="unknown tables: operator_notes"):
        _migrate(path)

    assert _version(path) == 42
    assert _tables(path) == tables


def test_tables_without_a_schema_version_are_refused(tmp_path):
    path = tmp_path / "hub.db"
    with _connect(path) as connection:
        connection.execute("CREATE TABLE lectures (id INTEGER PRIMARY KEY)")

    with pytest.raises(MigrationRefused, match="no schema version"):
        _migrate(path)


@pytest.mark.parametrize(
    "create_sql",
    [
        # create_all form (fresh v42 databases)
        "CREATE TABLE study_revisions (\n\tid INTEGER NOT NULL, \n\timport_id VARCHAR(36), "
        "\n\tPRIMARY KEY (id), \n\tFOREIGN KEY(import_id) REFERENCES "
        "existing_artifact_imports (id) ON DELETE RESTRICT\n)",
        # inline form (databases rebuilt by the v21 upgrade, as on the NUC)
        "CREATE TABLE study_revisions (\n    id INTEGER PRIMARY KEY,\n    import_id "
        "VARCHAR(36) REFERENCES existing_artifact_imports(id) ON DELETE RESTRICT,\n"
        "    state VARCHAR(30) NOT NULL\n)",
    ],
)
def test_import_reference_is_removed_in_both_stored_forms(tmp_path, create_sql):
    rewritten = _without_retired_reference(create_sql)
    assert "existing_artifact_imports" not in rewritten
    assert "import_id VARCHAR(36)" in rewritten
    with _connect(tmp_path / "check.db") as connection:
        connection.execute(rewritten)
