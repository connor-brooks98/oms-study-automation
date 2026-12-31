"""Schema v46: Level 1 Hub tables, the provisional DOSYS 790 seed, the MVP 2 and MVP 3 additions."""

import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    text,
)

from oms_hub.boards.models import DIM1_CODES, DIM2_CODES
from oms_hub.boards.seed import DEFAULT_CONFIG, seed_boards
from oms_hub.db import Database
from oms_hub.migrations import LATEST_SCHEMA_VERSION, kept_tables
from oms_hub.models import Base

BOARDS_TABLES = {
    "boards_requirement_week",
    "boards_question_block",
    "boards_missed_question",
    "boards_anking_qid_index",
    "boards_anki_queue_item",
    "boards_schedule_config",
    "boards_school_event_snapshot",
    "boards_assessment",
    "boards_related_suggestion",
    "boards_dedicated_day_plan",
}
V45_TABLES = {"boards_assessment", "boards_related_suggestion"}
V46_TABLES = {"boards_dedicated_day_plan"}
V48_TABLES = {"boards_truelearn_report", "boards_report_miss", "boards_report_match"}
V49_TABLES = {"lecture_card_deck"}
V50_TABLES = {"grade_courses", "grade_items", "grade_syllabi"}
V51_TABLES = {"lecture_card_draft", "lecture_card_review", "lecture_card_feedback"}
V52_TABLES = {"lab_decks"}
LATER_TABLES = V46_TABLES | V48_TABLES | V49_TABLES | V50_TABLES | V51_TABLES | V52_TABLES
NEW_V46_CONFIG = {
    "dedicated_start_date": "2027-04-13",
    "review_min_per_q": "3.0",
    "dedicated_q_target": "1600",
    "last_calendar_sync_at": "",
}
ISO_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


@contextmanager
def _connect(path: Path) -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _migrate(path: Path) -> None:
    database = Database(f"sqlite:///{path}")
    try:
        database.migrate()
    finally:
        database.close()


@pytest.fixture
def hub_db(tmp_path):
    path = tmp_path / "hub.db"
    _migrate(path)
    return path


def _week(path: Path, number: int) -> tuple:
    with _connect(path) as connection:
        return connection.execute(
            "SELECT week_id, week_number, start_date, end_date, deadline_at, min_questions,"
            " required_mode, rule_status, rule_version, min_truelearn_pct, completion_pct,"
            " video_required, video_completed"
            " FROM boards_requirement_week WHERE week_number=?",
            (number,),
        ).fetchone()


def test_fresh_database_seeds_fifteen_provisional_weeks(hub_db):
    with _connect(hub_db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM boards_requirement_week").fetchone() == (
            15,
        )
        statuses = connection.execute(
            "SELECT DISTINCT rule_status, rule_version FROM boards_requirement_week"
        ).fetchall()
    assert statuses == [("provisional", "2026-11-13-draft")]

    assert _week(hub_db, 1) == (
        "2027-W01",
        1,
        "2027-01-05",
        "2027-01-10",
        "2027-01-10T23:59:00-05:00",
        40,
        "untimed",
        "provisional",
        "2026-11-13-draft",
        0.5,
        0.9,
        1,
        0,
    )
    assert _week(hub_db, 2)[2:5] == ("2027-01-11", "2027-01-17", "2027-01-17T23:59:00-05:00")
    assert _week(hub_db, 5)[5:7] == (40, "untimed")
    assert _week(hub_db, 6)[5:7] == (80, "timed")
    assert _week(hub_db, 10)[5:7] == (80, "timed")
    assert _week(hub_db, 11)[5:7] == (120, "timed")
    # Daylight saving time starts Mar 14 2027.
    assert _week(hub_db, 15)[:5] == (
        "2027-W15",
        15,
        "2027-04-12",
        "2027-04-18",
        "2027-04-18T23:59:00-04:00",
    )
    assert _week(hub_db, 15)[5:7] == (120, "timed")


def test_fresh_database_seeds_default_config(hub_db):
    with _connect(hub_db) as connection:
        rows = dict(connection.execute("SELECT key, value FROM boards_schedule_config"))
    assert rows == {
        "target_exam_date": "2027-06-05",
        "daily_card_cap": "10",
        "overdue_pause_threshold": "50",
        "last_mac_pull_at": "",
        "last_mac_overdue_count": "0",
        "booked_exam_date": "",
        "dedicated_start_date": "2027-04-13",
        "review_min_per_q": "3.0",
        "dedicated_q_target": "1600",
        "last_calendar_sync_at": "",
    }
    assert dict(DEFAULT_CONFIG) == rows


def test_v43_database_upgrades_to_v53_and_seeds(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for table in BOARDS_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("UPDATE schema_version SET version=43 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert BOARDS_TABLES <= tables
        assert connection.execute("SELECT COUNT(*) FROM boards_requirement_week").fetchone() == (
            15,
        )
        assert connection.execute("SELECT COUNT(*) FROM boards_schedule_config").fetchone() == (10,)
        assert connection.execute("SELECT COUNT(*) FROM boards_assessment").fetchone() == (3,)


def test_migrate_is_idempotent_and_preserves_edits(hub_db):
    with _connect(hub_db) as connection:
        connection.execute(
            "UPDATE boards_requirement_week SET min_questions=60 WHERE week_number=3"
        )
        connection.execute("UPDATE boards_schedule_config SET value='7' WHERE key='daily_card_cap'")

    _migrate(hub_db)
    _migrate(hub_db)

    assert _week(hub_db, 3)[5] == 60
    with _connect(hub_db) as connection:
        assert connection.execute(
            "SELECT value FROM boards_schedule_config WHERE key='daily_card_cap'"
        ).fetchone() == ("7",)
        assert connection.execute("SELECT COUNT(*) FROM boards_requirement_week").fetchone() == (
            15,
        )


def _insert_block(connection: sqlite3.Connection, block_id: str, **overrides: object) -> None:
    values: dict[str, object] = {
        "id": block_id,
        "completed_at": "2027-01-06T15:00:00Z",
        "week_id": "2027-W01",
        "provider": "truelearn",
        "attempted": 40,
        "correct": 30,
        "timing_mode": "timed",
        "selection_mode": "mixed",
        "updated_at": "2027-01-06T15:00:00Z",
    }
    values.update(overrides)
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    connection.execute(
        f"INSERT INTO boards_question_block ({columns}) VALUES ({marks})", tuple(values.values())
    )


def test_block_defaults(hub_db):
    with _connect(hub_db) as connection:
        _insert_block(connection, "b1")
        row = connection.execute(
            "SELECT pass_type, review_status, counts_toward_dosys, deleted_at"
            " FROM boards_question_block WHERE id='b1'"
        ).fetchone()
    assert row == ("first_pass", "not_reviewed", 1, None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"provider": "kaplan"},
        {"correct": 41},
        {"attempted": 0, "correct": 0},
        {"timing_mode": "tutor"},
        {"review_status": "done"},
        {"week_id": "2027-W99"},
    ],
)
def test_constraints_reject_bad_blocks(hub_db, overrides):
    with _connect(hub_db) as connection, pytest.raises(sqlite3.IntegrityError):
        _insert_block(connection, "bad", **overrides)


def test_constraints_reject_duplicate_missed_qid(hub_db):
    with _connect(hub_db) as connection:
        _insert_block(connection, "b1")
        insert = (
            "INSERT INTO boards_missed_question (id, block_id, provider, raw_qid, created_at)"
            " VALUES (?, 'b1', 'truelearn', '0123', '2027-01-06T15:00:00Z')"
        )
        connection.execute(insert, ("m1",))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(insert, ("m2",))
        row = connection.execute(
            "SELECT system_tag, discipline_tag, is_omm FROM boards_missed_question"
        ).fetchone()
    assert row == ("Unknown", "Unknown", 0)


def test_constraints_reject_bad_queue_status_and_event_flag(hub_db):
    with _connect(hub_db) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO boards_anki_queue_item (id, note_id, status, created_at)"
                " VALUES ('q1', 1, 'deleted', '2027-01-06T15:00:00Z')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO boards_school_event_snapshot"
                " (external_id, title, event_date, capacity_flag, last_seen_at)"
                " VALUES ('manual:x', 'Renal exam', '2027-02-01', 'huge', '2027-01-06T15:00:00Z')"
            )


ASSESSMENT_COLUMNS = (
    "name, exam_type, exam_date, score_value, score_unit, target_threshold,"
    " blueprint_version, breakdown_json, clearance_status, notes"
)


def _assessments(path: Path) -> list[tuple]:
    with _connect(path) as connection:
        return connection.execute(
            f"SELECT {ASSESSMENT_COLUMNS} FROM boards_assessment ORDER BY exam_date"
        ).fetchall()


def test_fresh_database_is_v53_with_assessments_seeded(hub_db):
    assert LATEST_SCHEMA_VERSION == 53
    assert _assessments(hub_db) == [
        (
            "TrueLearn Midterm",
            "truelearn_midterm",
            "2027-02-26",
            None,
            "percent",
            50.0,
            "2025-02",
            None,
            "not_applicable",
            None,
        ),
        (
            "Baseline COMSAE",
            "comsae",
            "2027-04-26",
            None,
            "comsae_3digit",
            400.0,
            "2025-02",
            None,
            "not_applicable",
            None,
        ),
        (
            "Benchmark COMSAE #1",
            "comsae",
            "2027-05-24",
            None,
            "comsae_3digit",
            450.0,
            "2025-02",
            None,
            "pending",
            None,
        ),
    ]
    with _connect(hub_db) as connection:
        rows = connection.execute(
            "SELECT id, created_at, updated_at FROM boards_assessment"
        ).fetchall()
        assert connection.execute("SELECT COUNT(*) FROM boards_related_suggestion").fetchone() == (
            0,
        )
    for assessment_id, created_at, updated_at in rows:
        assert uuid.UUID(assessment_id).version == 4
        assert ISO_UTC.fullmatch(created_at)
        assert updated_at == created_at


def _v45_event_table(metadata: MetaData) -> None:
    """The school-event table before v46 added ``removed_at`` and ``dismissed_at``."""
    Table(
        "boards_school_event_snapshot",
        metadata,
        Column("external_id", String(60), primary_key=True),
        Column("source", String(20), nullable=False, server_default=text("'manual'")),
        Column("title", String(120), nullable=False),
        Column("event_date", String(10), nullable=False),
        Column("capacity_flag", String(8), nullable=False, server_default=text("'heavy'")),
        Column("manual_override", Boolean, nullable=False, server_default=text("1")),
        Column("last_seen_at", String(20), nullable=False),
        CheckConstraint(
            "capacity_flag IN ('light', 'normal', 'heavy', 'exam')",
            name="ck_boards_event_capacity",
        ),
    )


def _v45_metadata() -> MetaData:
    """The v45 schema: today's tables without the v46 table, and the v45 event table."""
    metadata = MetaData()
    _v45_event_table(metadata)
    for name, table in Base.metadata.tables.items():
        if name not in LATER_TABLES and name not in metadata.tables:
            table.to_metadata(metadata)
    return metadata


def _v44_metadata() -> MetaData:
    """The v44 schema: the v45 schema without the v45 tables, and the v44 missed-question table."""
    metadata = MetaData()
    _v45_event_table(metadata)
    Table(
        "boards_missed_question",
        metadata,
        Column("id", String(36), primary_key=True),
        Column(
            "block_id",
            ForeignKey("boards_question_block.id", ondelete="CASCADE"),
            nullable=False,
        ),
        Column("provider", String(10), nullable=False),
        Column("raw_qid", String(32), nullable=False),
        Column("system_tag", String(40), nullable=False, server_default=text("'Unknown'")),
        Column("discipline_tag", String(40), nullable=False, server_default=text("'Unknown'")),
        Column("is_omm", Boolean, nullable=False, server_default=text("0")),
        Column("error_type", String(12)),
        Column("error_subtype", String(40)),
        Column("takeaway", String(220)),
        Column("created_at", String(20), nullable=False),
        UniqueConstraint("block_id", "raw_qid", name="uq_boards_missed_block_qid"),
        CheckConstraint("provider IN ('truelearn', 'uworld', 'amboss')"),
        CheckConstraint(
            "error_type IS NULL OR error_type IN ('knowledge', 'reasoning', 'test_taking')"
        ),
    )
    for name, table in Base.metadata.tables.items():
        if name not in V45_TABLES | LATER_TABLES and name not in metadata.tables:
            table.to_metadata(metadata)
    return metadata


def _create_v44(path: Path) -> None:
    engine = create_engine(f"sqlite:///{path}")
    try:
        _v44_metadata().create_all(engine)
    finally:
        engine.dispose()
    with _connect(path) as connection:
        connection.execute(
            "INSERT INTO schema_version (id, version, updated_at)"
            " VALUES (1, 44, '2027-01-01T00:00:00Z')"
        )


def _insert_v44_rows(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO boards_requirement_week (week_id, week_number, start_date, end_date,"
        " deadline_at, min_questions, required_mode)"
        " VALUES ('2027-W01', 1, '2027-01-05', '2027-01-10', '2027-01-10T23:59:00-05:00', 60,"
        " 'untimed')"
    )
    connection.execute(
        "INSERT INTO boards_schedule_config (key, value, updated_at)"
        " VALUES ('daily_card_cap', '7', '2027-01-01T00:00:00Z')"
    )
    _insert_block(connection, "b1")
    for missed_id, qid, system in (("m1", "0123", "GI"), ("m2", "0456", "MSK")):
        connection.execute(
            "INSERT INTO boards_missed_question"
            " (id, block_id, provider, raw_qid, system_tag, is_omm, created_at)"
            " VALUES (?, 'b1', 'truelearn', ?, ?, 1, '2027-01-06T15:00:00Z')",
            (missed_id, qid, system),
        )
    connection.execute(
        "INSERT INTO boards_anki_queue_item (id, missed_q_id, note_id, created_at)"
        " VALUES ('q1', 'm1', 1230, '2027-01-06T15:00:00Z')"
    )


@pytest.fixture
def upgraded_db(tmp_path):
    path = tmp_path / "v44.db"
    _create_v44(path)
    _migrate(path)
    return path


def test_v44_database_upgrades_in_place_keeping_blocks_misses_and_queue(tmp_path):
    path = tmp_path / "v44.db"
    _create_v44(path)
    with _connect(path) as connection:
        _insert_v44_rows(connection)

    _migrate(path)

    with _connect(path) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert tables == set(kept_tables())
        assert connection.execute(
            "SELECT id, provider, attempted, correct FROM boards_question_block"
        ).fetchall() == [("b1", "truelearn", 40, 30)]
        assert connection.execute(
            "SELECT id, raw_qid, system_tag, is_omm, blueprint_version, dim1_competency,"
            " dim2_presentation FROM boards_missed_question ORDER BY id"
        ).fetchall() == [
            ("m1", "0123", "GI", 1, "2025-02", None, None),
            ("m2", "0456", "MSK", 1, "2025-02", None, None),
        ]
        assert connection.execute(
            "SELECT id, missed_q_id, note_id, status FROM boards_anki_queue_item"
        ).fetchall() == [("q1", "m1", 1230, "pending_approval")]
        # Seeding fills what is missing and keeps what the owner already had.
        assert connection.execute("SELECT COUNT(*) FROM boards_requirement_week").fetchone() == (
            15,
        )
        config = dict(connection.execute("SELECT key, value FROM boards_schedule_config"))
    assert _week(path, 1)[5] == 60
    assert config == {**DEFAULT_CONFIG, "daily_card_cap": "7"}
    assert [row[0] for row in _assessments(path)] == [
        "TrueLearn Midterm",
        "Baseline COMSAE",
        "Benchmark COMSAE #1",
    ]

    _migrate(path)

    assert len(_assessments(path)) == 3


def test_seed_does_not_overwrite_an_edited_assessment(hub_db):
    with _connect(hub_db) as connection:
        connection.execute(
            "UPDATE boards_assessment SET exam_date='2027-05-31', score_value=455,"
            " clearance_status='remediation', notes='Moved a week.'"
            " WHERE name='Benchmark COMSAE #1'"
        )
    before = _assessments(hub_db)

    database = Database(f"sqlite:///{hub_db}")
    try:
        seed_boards(database)
        seed_boards(database)
    finally:
        database.close()

    after = _assessments(hub_db)
    assert after == before
    assert after[-1][:4] == ("Benchmark COMSAE #1", "comsae", "2027-05-31", 455.0)
    assert after[-1][8:] == ("remediation", "Moved a week.")


def test_seed_does_not_bring_back_a_deleted_or_renamed_assessment(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("DELETE FROM boards_assessment WHERE name='TrueLearn Midterm'")
        connection.execute(
            "UPDATE boards_assessment SET name='COMSAE Phase 1' WHERE name='Baseline COMSAE'"
        )
    before = _assessments(hub_db)

    database = Database(f"sqlite:///{hub_db}")
    try:
        seed_boards(database)
    finally:
        database.close()

    assert _assessments(hub_db) == before
    assert [row[0] for row in before] == ["COMSAE Phase 1", "Benchmark COMSAE #1"]


def _insert_assessment(connection: sqlite3.Connection, **overrides: object) -> None:
    values: dict[str, object] = {
        "id": str(uuid.uuid4()),
        "name": "UWSA 1",
        "exam_type": "uworld_sa",
        "exam_date": "2027-03-01",
        "score_unit": "percent",
        "target_threshold": 60,
        "created_at": "2027-01-06T15:00:00Z",
        "updated_at": "2027-01-06T15:00:00Z",
    }
    values.update(overrides)
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    connection.execute(
        f"INSERT INTO boards_assessment ({columns}) VALUES ({marks})", tuple(values.values())
    )


def test_assessment_defaults(hub_db):
    with _connect(hub_db) as connection:
        _insert_assessment(connection, id="a1")
        row = connection.execute(
            "SELECT blueprint_version, clearance_status, score_value, breakdown_json, notes"
            " FROM boards_assessment WHERE id='a1'"
        ).fetchone()
    assert row == ("2025-02", "pending", None, None, None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"exam_type": "nbme"},
        {"score_unit": "points"},
        {"clearance_status": "passed"},
        {"name": None},
        {"exam_date": None},
        {"target_threshold": None},
    ],
)
def test_assessment_constraints_reject_bad_type_unit_and_status(hub_db, overrides):
    with _connect(hub_db) as connection, pytest.raises(sqlite3.IntegrityError):
        _insert_assessment(connection, **overrides)


@pytest.mark.parametrize("source", ["hub_db", "upgraded_db"])
def test_missed_blueprint_columns_reject_unknown_codes(request, source):
    path = request.getfixturevalue(source)
    insert = (
        "INSERT INTO boards_missed_question"
        " (id, block_id, provider, raw_qid, dim1_competency, dim2_presentation, created_at)"
        " VALUES (?, 'b1', 'truelearn', ?, ?, ?, '2027-01-06T15:00:00Z')"
    )
    with _connect(path) as connection:
        _insert_block(connection, "b1", week_id=None)
        connection.execute(insert, ("m1", "1", None, None))
        for n, (dim1, dim2) in enumerate(zip(DIM1_CODES, DIM2_CODES, strict=False)):
            connection.execute(insert, (f"ok{n}", f"ok{n}", dim1, dim2))
        connection.execute(insert, ("m2", "2", None, DIM2_CODES[-1]))
        for dim1, dim2 in (("unknown", None), (None, "unknown"), ("cardio_heme", None)):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(insert, ("bad", "bad", dim1, dim2))
        assert connection.execute(
            "SELECT blueprint_version FROM boards_missed_question WHERE id='m1'"
        ).fetchone() == ("2025-02",)


@pytest.mark.parametrize("source", ["hub_db", "upgraded_db"])
def test_related_suggestions_are_unique_per_miss_and_cascade(request, source):
    path = request.getfixturevalue(source)
    insert = (
        "INSERT INTO boards_related_suggestion"
        " (id, missed_q_id, note_id, card_preview, search_text, status, created_at)"
        " VALUES (?, 'm1', ?, 'Front', 'portal hypertension', ?, '2027-01-06T15:00:00Z')"
    )
    with _connect(path) as connection:
        _insert_block(connection, "b1", week_id=None)
        connection.execute(
            "INSERT INTO boards_missed_question (id, block_id, provider, raw_qid, created_at)"
            " VALUES ('m1', 'b1', 'truelearn', '0123', '2027-01-06T15:00:00Z')"
        )
        connection.execute(
            "INSERT INTO boards_related_suggestion"
            " (id, missed_q_id, note_id, search_text, created_at)"
            " VALUES ('s0', 'm1', 99, 'portal', '2027-01-06T15:00:00Z')"
        )
        for n, status in enumerate(("suggested", "queued", "dismissed"), start=1):
            connection.execute(insert, (f"s{n}", n, status))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(insert, ("dup", 1, "suggested"))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(insert, ("bad", 7, "approved"))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO boards_related_suggestion"
                " (id, missed_q_id, note_id, search_text, created_at)"
                " VALUES ('orphan', 'missing', 1, 'x', '2027-01-06T15:00:00Z')"
            )
        assert connection.execute(
            "SELECT status FROM boards_related_suggestion WHERE id='s0'"
        ).fetchone() == ("suggested",)

        connection.execute("DELETE FROM boards_missed_question WHERE id='m1'")
        assert connection.execute("SELECT COUNT(*) FROM boards_related_suggestion").fetchone() == (
            0,
        )


@pytest.mark.parametrize("source", ["hub_db", "upgraded_db"])
def test_missed_question_has_a_related_searched_at_column(request, source):
    path = request.getfixturevalue(source)
    with _connect(path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(boards_missed_question)")
        }
    assert "related_searched_at" in columns


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def test_fresh_database_is_v53_with_plan_table(hub_db):
    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert _columns(connection, "boards_dedicated_day_plan") == {
            "plan_date",
            "capacity_flag",
            "available_minutes",
            "planned_questions",
            "is_stamina_day",
            "updated_at",
        }
        assert {"removed_at", "dismissed_at"} <= _columns(
            connection, "boards_school_event_snapshot"
        )
        config = dict(connection.execute("SELECT key, value FROM boards_schedule_config"))
    assert {key: config[key] for key in NEW_V46_CONFIG} == NEW_V46_CONFIG


def _create_v45(path: Path) -> None:
    engine = create_engine(f"sqlite:///{path}")
    try:
        _v45_metadata().create_all(engine)
    finally:
        engine.dispose()
    with _connect(path) as connection:
        connection.execute(
            "INSERT INTO schema_version (id, version, updated_at)"
            " VALUES (1, 45, '2027-01-01T00:00:00Z')"
        )


def _insert_v45_rows(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO boards_schedule_config (key, value, updated_at)"
        " VALUES ('daily_card_cap', '7', '2027-01-01T00:00:00Z')"
    )
    for block_id in ("b1", "b2", "b3"):
        _insert_block(connection, block_id, week_id=None)
    for missed_id, block_id, qid in (("m1", "b1", "0123"), ("m2", "b2", "0456")):
        connection.execute(
            "INSERT INTO boards_missed_question"
            " (id, block_id, provider, raw_qid, dim2_presentation, created_at)"
            " VALUES (?, ?, 'truelearn', ?, 'msk', '2027-01-06T15:00:00Z')",
            (missed_id, block_id, qid),
        )
    connection.execute(
        "INSERT INTO boards_anki_queue_item (id, missed_q_id, note_id, created_at)"
        " VALUES ('q1', 'm1', 1230, '2027-01-06T15:00:00Z')"
    )
    connection.execute(
        "INSERT INTO boards_school_event_snapshot"
        " (external_id, title, event_date, capacity_flag, last_seen_at)"
        " VALUES ('manual:renal', 'Renal exam', '2027-02-01', 'exam', '2027-01-06T15:00:00Z')"
    )


def _v45_snapshot(connection: sqlite3.Connection) -> dict[str, list[tuple]]:
    return {
        "blocks": connection.execute(
            "SELECT id, provider, attempted, correct FROM boards_question_block ORDER BY id"
        ).fetchall(),
        "misses": connection.execute(
            "SELECT id, block_id, raw_qid, dim2_presentation"
            " FROM boards_missed_question ORDER BY id"
        ).fetchall(),
        "queue": connection.execute(
            "SELECT id, missed_q_id, note_id, status FROM boards_anki_queue_item"
        ).fetchall(),
        "events": connection.execute(
            "SELECT external_id, source, title, event_date, capacity_flag, manual_override,"
            " last_seen_at FROM boards_school_event_snapshot"
        ).fetchall(),
    }


def test_v45_database_upgrades_in_place_to_current(tmp_path):
    path = tmp_path / "v45.db"
    _create_v45(path)
    with _connect(path) as connection:
        _insert_v45_rows(connection)
        before = _v45_snapshot(connection)

    _migrate(path)

    with _connect(path) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert tables == set(kept_tables())
        assert _v45_snapshot(connection) == before
        assert [row[0] for row in before["blocks"]] == ["b1", "b2", "b3"]
        assert connection.execute(
            "SELECT external_id, removed_at, dismissed_at FROM boards_school_event_snapshot"
        ).fetchall() == [("manual:renal", None, None)]
        config = dict(connection.execute("SELECT key, value FROM boards_schedule_config"))
        schema = connection.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall()
    assert config["daily_card_cap"] == "7"
    assert config == {**DEFAULT_CONFIG, "daily_card_cap": "7"}
    assert {key: config[key] for key in NEW_V46_CONFIG} == NEW_V46_CONFIG

    _migrate(path)

    with _connect(path) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert _v45_snapshot(connection) == before
        assert dict(connection.execute("SELECT key, value FROM boards_schedule_config")) == config
        assert connection.execute("SELECT * FROM sqlite_master ORDER BY name").fetchall() == schema


def _insert_plan(connection: sqlite3.Connection, **overrides: object) -> None:
    values: dict[str, object] = {
        "plan_date": "2027-04-20",
        "capacity_flag": "normal",
        "available_minutes": 480,
        "planned_questions": 80,
        "updated_at": "2027-04-01T12:00:00Z",
    }
    values.update(overrides)
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    connection.execute(
        f"INSERT INTO boards_dedicated_day_plan ({columns}) VALUES ({marks})",
        tuple(values.values()),
    )


def test_plan_override_defaults_and_boundaries(hub_db):
    with _connect(hub_db) as connection:
        _insert_plan(connection)
        for n, flag in enumerate(("light", "heavy", "exam", "rest"), start=1):
            _insert_plan(connection, plan_date=f"2027-04-2{n}", capacity_flag=flag)
        _insert_plan(connection, plan_date="2027-04-30", available_minutes=0, planned_questions=400)
        _insert_plan(
            connection, plan_date="2027-05-01", available_minutes=1440, planned_questions=0
        )
        assert connection.execute(
            "SELECT is_stamina_day FROM boards_dedicated_day_plan WHERE plan_date='2027-04-20'"
        ).fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM boards_dedicated_day_plan").fetchone() == (
            7,
        )


@pytest.mark.parametrize(
    "overrides",
    [
        {"capacity_flag": "busy"},
        {"available_minutes": 1441},
        {"planned_questions": -1},
        {"available_minutes": -1},
        {"planned_questions": 401},
        {"capacity_flag": None},
    ],
)
def test_plan_override_constraints_reject_bad_values(hub_db, overrides):
    with _connect(hub_db) as connection, pytest.raises(sqlite3.IntegrityError):
        _insert_plan(connection, **overrides)


def test_v47_database_gains_the_report_tables(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for table in V48_TABLES | V49_TABLES | V50_TABLES | V51_TABLES | V52_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute(
            "INSERT INTO boards_anki_queue_item (id, note_id, card_id, created_at)"
            " VALUES ('q1', 1, 11, '2027-01-01T00:00:00Z')"
        )
        connection.execute("UPDATE schema_version SET version=47 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert connection.execute("SELECT id, card_id FROM boards_anki_queue_item").fetchall() == [
            ("q1", 11)
        ]
        assert connection.execute("SELECT COUNT(*) FROM boards_report_match").fetchone() == (0,)


def test_v48_database_gains_the_lecture_deck_table(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for table in V49_TABLES | V50_TABLES | V51_TABLES | V52_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("UPDATE schema_version SET version=48 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert connection.execute("SELECT COUNT(*) FROM lecture_card_deck").fetchone() == (0,)


def test_v49_database_gains_the_grade_tables(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for table in V50_TABLES | V51_TABLES | V52_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("UPDATE schema_version SET version=49 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert connection.execute("SELECT COUNT(*) FROM grade_items").fetchone() == (0,)


def test_v50_database_keeps_its_decks_and_gains_the_review_tables(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for table in V51_TABLES | V52_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute(
            "INSERT INTO lecture_card_deck (lecture_id, status, started_at, sources, deck)"
            " VALUES (7, 'ready', '2027-01-01T00:00:00Z', '1,2', '{}')"
        )
        connection.execute("UPDATE schema_version SET version=50 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert connection.execute("SELECT lecture_id, deck FROM lecture_card_deck").fetchall() == [
            (7, "{}")
        ]
        for table in V51_TABLES | V52_TABLES:
            assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


def test_v51_database_gains_the_lab_slides_table(hub_db):
    with _connect(hub_db) as connection:
        for table in V52_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("UPDATE schema_version SET version=51 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert connection.execute("SELECT COUNT(*) FROM lab_decks").fetchone() == (0,)


def test_v52_database_keeps_its_misses_and_gains_the_picker(hub_db):
    with _connect(hub_db) as connection:
        connection.execute(
            "INSERT INTO boards_truelearn_report"
            " (id, fingerprint, title, question_count, status, created_at)"
            " VALUES ('r1', 'f', 'Quiz', 1, 'ready', '2027-01-01T00:00:00Z')"
        )
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("DROP TABLE boards_report_miss")
        # As v52 had it.
        connection.execute(
            "CREATE TABLE boards_report_miss (id VARCHAR(36) NOT NULL, report_id VARCHAR(36)"
            " NOT NULL, number INTEGER NOT NULL, topic VARCHAR(300) NOT NULL, national_average"
            " FLOAT, query VARCHAR(300) NOT NULL, matched_at VARCHAR(20), PRIMARY KEY (id),"
            " CONSTRAINT uq_boards_report_miss UNIQUE (report_id, number), FOREIGN KEY(report_id)"
            " REFERENCES boards_truelearn_report (id) ON DELETE CASCADE)"
        )
        connection.execute(
            "INSERT INTO boards_report_miss (id, report_id, number, topic, query)"
            " VALUES ('m1', 'r1', 1, 'A / B', 'A / B')"
        )
        connection.execute("UPDATE schema_version SET version=52 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (53,)
        assert connection.execute("SELECT id, picked_by FROM boards_report_miss").fetchall() == [
            ("m1", None)
        ]
        connection.execute("UPDATE boards_report_miss SET picked_by='sonnet'")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("UPDATE boards_report_miss SET picked_by='other'")
