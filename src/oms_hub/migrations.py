"""Schema baseline v43: lecture materials, ingestion, tracker and settings only.

Accepted starting points:

* an empty database, which is created at the current version;
* a v42 Study Hub database (the last NUC release), which is backed up and then
  retired to v43 by removing the quiz, outline, question-bank, study-session
  and NotebookLM tables (owner, Dec 6 2026: "remove the old quizzes and
  outlines").  Other tables of removed features (Anki curation history, study
  chat, runtime and provider settings) stay in the file, unmapped and untouched;
* a database already at v43, which is validated and left unchanged.

Any other version is refused: the historical v1–v41 upgrade chain was removed
with the features it served. Upgrade such a database with a v42 release first.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import inspect, select, text

from oms_hub.llm.catalog import FALLBACK_MODELS
from oms_hub.llm.domain import LLMTask, ProviderName
from oms_hub.llm.repository import DEFAULT_MODELS
from oms_hub.models import (
    Base,
    LecturePassResourceModel,
    LLMProviderSettingModel,
    LLMTaskAssignmentModel,
    SchemaVersionModel,
)

if TYPE_CHECKING:
    from oms_hub.db import Database

LATEST_SCHEMA_VERSION = 43
RETIREMENT_SOURCE_VERSION = 42

# Lecture steps that tracked delivery features retired in v43.
RETIRED_STEP_NAMES = (
    "notebook_created",
    "sources_uploaded",
    "summary_filed",
    "quiz_published",
    "anki_synced",
)
# Quiz, outline and question data removed by the v43 retirement.  The
# existing-artifact import audit goes too: it references outline_outputs.
RETIRED_TABLES = frozenset(
    {
        "bank_attempts",
        "bank_import_rows",
        "bank_imports",
        "bank_questions",
        "bank_review_questions",
        "bank_review_runs",
        "bank_topic_reviews",
        "course_quiz_documents",
        "exam_quiz_tabs",
        "existing_artifact_imports",
        "generation_attempts",
        "generation_jobs",
        "notebook_mappings",
        "notebook_scope_leases",
        "notebook_source_mappings",
        "outline_outputs",
        "outline_replacement_reviews",
        "published_quiz_flags",
        "published_quiz_media",
        "published_quizzes",
        "quiz_instruction_presets",
        "quiz_outputs",
        "studio_import_run_sources",
        "studio_question_reviews",
        "studio_quiz_image_overrides",
        "studio_quiz_image_requirements",
        "studio_run_artifacts",
        "studio_run_attempts",
        "studio_run_sources",
        "studio_runs",
        "studio_source_operations",
        "studio_sources",
        "study_session_questions",
        "study_sessions",
        "study_topic_suggestions",
    }
)
# Tables of removed features that v43 leaves in place without a mapping.
UNMAPPED_TABLES = frozenset(
    {
        "anki_agent_commands",
        "anki_agent_state",
        "anki_candidates",
        "anki_card_audit_cache",
        "anki_card_ledger_attempts",
        "anki_coverage_judgment_cache",
        "anki_curation_instructions",
        "anki_curation_jobs",
        "anki_envelope_operations",
        "anki_envelopes",
        "anki_gap_cards",
        "anki_job_stages",
        "anki_provider_attempt_events",
        "anki_review_changesets",
        "anki_reviewed_reconciliations",
        "anki_source_evidence",
        "anki_stage_artifacts",
        "anki_stage_replay_inputs",
        "anki_stage_settings",
        "anki_tag_patches",
        "anki_verdict_cache",
        "course_curation_policy",
        "google_connection",
        "runtime_setting_audit",
        "runtime_settings",
        "study_ai_settings",
        "study_chat_conversations",
        "study_chat_requests",
    }
)
# study_revisions keeps import_id as data once the import audit is removed.
_RETIRED_REFERENCE = "existing_artifact_imports"
_FK_ACTIONS = (
    r"(?:\s+ON\s+(?:DELETE|UPDATE)\s+"
    r"(?:RESTRICT|CASCADE|SET\s+NULL|SET\s+DEFAULT|NO\s+ACTION))*"
)


# Exam tracker resources offered before the owner adds their own (first seeded in v31).
DEFAULT_PASS_RESOURCES = ("Lecture", "Anki", "Lecture outline", "Practice questions")


class MigrationRefused(RuntimeError):
    """The database cannot be brought to the current schema safely."""


def kept_tables() -> frozenset[str]:
    return frozenset(Base.metadata.tables)


def migrate_database(database: Database) -> None:
    version = _schema_version(database)
    if version is None:
        _create_baseline(database)
    elif version == RETIREMENT_SOURCE_VERSION:
        _backup_before_retirement(database)
        _retire_v43(database)
    elif version != LATEST_SCHEMA_VERSION:
        raise MigrationRefused(
            f"schema version {version}: upgrade this database to schema 42 with the "
            "previous Study Hub release first"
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
    _seed_llm_task_assignments(database)
    with database.session() as session:
        session.add_all(LecturePassResourceModel(name=name) for name in DEFAULT_PASS_RESOURCES)
        session.add(SchemaVersionModel(id=1, version=LATEST_SCHEMA_VERSION))


def _seed_llm_task_assignments(database: Database) -> None:
    """Give every LLM task an assignment, leaving existing rows untouched."""
    with database.session() as session:
        existing = {row.task for row in session.scalars(select(LLMTaskAssignmentModel))}
        missing = {task.value for task in LLMTask} - existing
        if not missing:
            return
        active = session.scalar(
            select(LLMProviderSettingModel).where(LLMProviderSettingModel.active.is_(True))
        )
        if active is not None:
            default = (active.provider, active.model)
        else:
            default = (ProviderName.OPENAI.value, DEFAULT_MODELS[ProviderName.OPENAI])
        seeds = {
            LLMTask.ACCURACY_REVIEW.value: (
                ProviderName.OPENROUTER.value,
                FALLBACK_MODELS[ProviderName.OPENROUTER][0],
            ),
        }
        for task in sorted(missing):
            provider, model = seeds.get(task, default)
            session.add(LLMTaskAssignmentModel(task=task, provider=provider, model=model))


def _sqlite_path(database: Database) -> Path | None:
    url = database.engine.url
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    return Path(url.database)


def _backup_before_retirement(database: Database) -> Path | None:
    """Write a verified copy of the v42 database next to it before dropping data."""
    from oms_hub.db import backup_sqlite_database

    path = _sqlite_path(database)
    if path is None:
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    destination = path.with_name(f"{path.name}.pre-v43-{stamp}.sqlite")
    backup_sqlite_database(path, destination)
    return destination


def _without_retired_reference(create_sql: str) -> str:
    """Remove the study_revisions.import_id foreign key from its CREATE TABLE text."""
    table_constraint = re.compile(
        r",\s*(?:CONSTRAINT\s+\w+\s+)?FOREIGN\s+KEY\s*\(\s*\"?import_id\"?\s*\)\s*"
        rf"REFERENCES\s+\"?{_RETIRED_REFERENCE}\"?\s*\([^)]*\)" + _FK_ACTIONS,
        re.IGNORECASE,
    )
    inline = re.compile(
        rf"\s+REFERENCES\s+\"?{_RETIRED_REFERENCE}\"?\s*\([^)]*\)" + _FK_ACTIONS,
        re.IGNORECASE,
    )
    rewritten = inline.sub("", table_constraint.sub("", create_sql))
    if _RETIRED_REFERENCE in rewritten:
        raise MigrationRefused("study_revisions has an unexpected import reference")
    return rewritten


def _retire_v43(database: Database) -> None:
    """Drop retired tables and rebuild study_revisions without the import FK.

    Follows SQLite's documented table-rebuild procedure: foreign keys are off
    for the transaction, and ``foreign_key_check`` must be clean before commit.
    """
    kept = kept_tables()
    raw = database.engine.raw_connection()
    try:
        connection = raw.driver_connection
        if not isinstance(connection, sqlite3.Connection):
            raise MigrationRefused("schema retirement requires SQLite")
        previous_isolation = connection.isolation_level
        connection.isolation_level = None
        try:
            connection.execute("PRAGMA foreign_keys=OFF")
            connection.execute("BEGIN IMMEDIATE")
            try:
                _retire_in_transaction(connection, kept)
            except BaseException:
                connection.execute("ROLLBACK")
                raise
            connection.execute("COMMIT")
        finally:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.isolation_level = previous_isolation
    finally:
        raw.close()


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _retire_in_transaction(connection: sqlite3.Connection, kept: frozenset[str]) -> None:
    version = connection.execute("SELECT version FROM schema_version WHERE id=1").fetchone()
    if version is None or version[0] != RETIREMENT_SOURCE_VERSION:
        raise MigrationRefused("database changed version during retirement")
    tables = _table_names(connection)
    missing = sorted(kept - tables)
    if missing:
        raise MigrationRefused("v42 database is missing kept tables: " + ", ".join(missing))
    unknown = sorted(tables - kept - RETIRED_TABLES - UNMAPPED_TABLES)
    if unknown:
        raise MigrationRefused("v42 database has unknown tables: " + ", ".join(unknown))

    # Retired tables go first: their triggers mention study_revisions, and SQLite
    # re-validates every trigger when the rebuilt table is renamed into place.
    for table in sorted(tables & RETIRED_TABLES):
        connection.execute(f'DROP TABLE "{table}"')

    revisions_sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='study_revisions'"
    ).fetchone()[0]
    if _RETIRED_REFERENCE in revisions_sql:
        _rebuild_study_revisions(connection, revisions_sql)

    placeholders = ", ".join("?" for _ in RETIRED_STEP_NAMES)
    connection.execute(
        f"DELETE FROM lecture_steps WHERE name IN ({placeholders})", RETIRED_STEP_NAMES
    )
    connection.execute("DELETE FROM process_controls WHERE family <> 'ingestion'")

    dangling = _dangling_references(connection)
    if dangling:
        raise MigrationRefused("kept tables still reference dropped tables: " + dangling)
    violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise MigrationRefused(f"foreign key check failed after retirement: {violations[:5]}")
    connection.execute("UPDATE schema_version SET version=? WHERE id=1", (LATEST_SCHEMA_VERSION,))


def _rebuild_study_revisions(connection: sqlite3.Connection, create_sql: str) -> None:
    index_sql = [
        row[0]
        for row in connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' "
            "AND tbl_name='study_revisions' AND sql IS NOT NULL"
        )
    ]
    rebuilt = re.sub(
        r"^CREATE TABLE\s+\"?study_revisions\"?",
        'CREATE TABLE "study_revisions_v43"',
        _without_retired_reference(create_sql),
        count=1,
        flags=re.IGNORECASE,
    )
    columns = ", ".join(
        f'"{row[1]}"' for row in connection.execute("PRAGMA table_info('study_revisions')")
    )
    connection.execute(rebuilt)
    connection.execute(
        f"INSERT INTO study_revisions_v43 ({columns}) SELECT {columns} FROM study_revisions"
    )
    connection.execute("DROP TABLE study_revisions")
    connection.execute("ALTER TABLE study_revisions_v43 RENAME TO study_revisions")
    for statement in index_sql:
        connection.execute(statement)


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
    """Kept tables exist with their mapped columns; no retired table remains."""
    inspector = inspect(database.engine)
    tables = {name for name in inspector.get_table_names() if not name.startswith("sqlite_")}
    kept = kept_tables()
    missing = sorted(kept - tables)
    extra = sorted(tables - kept - UNMAPPED_TABLES)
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
