"""Schema v44: Level 1 Hub tables and the provisional DOSYS 790 seed."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from oms_hub.boards.seed import DEFAULT_CONFIG
from oms_hub.db import Database
from oms_hub.migrations import LATEST_SCHEMA_VERSION

BOARDS_TABLES = {
    "boards_requirement_week",
    "boards_question_block",
    "boards_missed_question",
    "boards_anking_qid_index",
    "boards_anki_queue_item",
    "boards_schedule_config",
    "boards_school_event_snapshot",
}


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
    assert LATEST_SCHEMA_VERSION == 44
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
        "comsa1_date": "2027-05-24",
        "daily_card_cap": "10",
        "overdue_pause_threshold": "50",
        "last_mac_pull_at": "",
        "last_mac_overdue_count": "0",
    }
    assert dict(DEFAULT_CONFIG) == rows


def test_v43_database_upgrades_to_v44_and_seeds(hub_db):
    with _connect(hub_db) as connection:
        connection.execute("PRAGMA foreign_keys=OFF")
        for table in BOARDS_TABLES:
            connection.execute(f"DROP TABLE {table}")
        connection.execute("UPDATE schema_version SET version=43 WHERE id=1")

    _migrate(hub_db)

    with _connect(hub_db) as connection:
        assert connection.execute("SELECT version FROM schema_version").fetchone() == (44,)
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert BOARDS_TABLES <= tables
        assert connection.execute("SELECT COUNT(*) FROM boards_requirement_week").fetchone() == (
            15,
        )
        assert connection.execute("SELECT COUNT(*) FROM boards_schedule_config").fetchone() == (6,)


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
