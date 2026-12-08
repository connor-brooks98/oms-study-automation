"""Private activity projection and cooperative holds over the existing workers."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import String, cast, select, text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from oms_hub.db import Database
from oms_hub.models import (
    IngestionJobModel,
    ProcessControlModel,
    StudyRevisionModel,
    UploadItemModel,
)

_MODELS = {"ingestion": IngestionJobModel}
_FINISHED = {
    "complete",
    "completed",
    "ready",
    "attached",
    "awaiting_review",
    "awaiting_images",
    "ready_for_review",
    "failed",
    "needs_review",
    "quarantined",
    "awaiting_confirmation",
    "discarded",
    "deleted",
    "canceled",
    "removed",
    "skipped",
}
_OPERATION: ContextVar[tuple[Database, str, str] | None] = ContextVar(
    "process_operation", default=None
)


class ProcessHeld(Exception):
    """The worker reached a safe boundary with a durable user hold."""


def claim_allowed(family: str, job_id: Any) -> ColumnElement[bool]:
    return (
        ~select(ProcessControlModel.job_id)
        .where(
            ProcessControlModel.family == family,
            ProcessControlModel.job_id == cast(job_id, String),
            ProcessControlModel.requested_action.in_(("pause", "remove")),
        )
        .exists()
    )


def acknowledge_boundary(database: Database, family: str, job_id: str) -> bool:
    with database.session() as session:
        control = session.get(ProcessControlModel, (family, str(job_id)))
        held = control is not None and control.requested_action in {"pause", "remove"}
        if held and control is not None:
            control.acknowledged_at = control.acknowledged_at or datetime.now(UTC).isoformat()
            if control.requested_action == "remove":
                control.hidden_at = control.acknowledged_at
        return held


def recover_hold(session: Session, family: str, job_id: str) -> bool:
    """Acknowledge an old worker only inside existing pre-worker startup recovery."""
    control = session.get(ProcessControlModel, (family, str(job_id)))
    if control is None or control.requested_action not in {"pause", "remove"}:
        return False
    if not control.acknowledged_at:
        control.events_json = json.dumps(
            json.loads(control.events_json)
            + [
                {
                    "action": "recovered_unacknowledged",
                    "at": datetime.now(UTC).isoformat(),
                }
            ]
        )
    control.acknowledged_at = control.acknowledged_at or datetime.now(UTC).isoformat()
    if control.requested_action == "remove":
        control.hidden_at = control.acknowledged_at
    return True


def checkpoint() -> None:
    operation = _OPERATION.get()
    if operation is not None and acknowledge_boundary(*operation):
        raise ProcessHeld()


@contextmanager
def process_operation(database: Database, family: str, job_id: str) -> Iterator[None]:
    token = _OPERATION.set((database, family, str(job_id)))
    try:
        checkpoint()
        yield
    except BaseException:
        raise
    else:
        acknowledge_boundary(database, family, str(job_id))
    finally:
        _OPERATION.reset(token)


class ProcessService:
    def __init__(self, database: Database) -> None:
        self.database = database

    def list(self, owner_id: str) -> dict[str, object]:
        if not owner_id:
            raise ValueError("private owner is required")
        items = []
        with self.database.session() as session:
            for family, model in _MODELS.items():
                for row in session.scalars(select(model)):
                    card = self._card(session, family, row)
                    if not card["hidden"]:
                        items.append(card)
        # Retain every unfinished/review item; bound only completed history.
        ongoing = [
            item
            for item in items
            if item["state"]
            not in {
                "complete",
                "completed",
                "ready",
                "attached",
                "discarded",
                "deleted",
                "canceled",
                "removed",
                "skipped",
            }
        ]
        completed = [item for item in items if item not in ongoing]
        completed.sort(key=lambda item: str(item["updated_at"]), reverse=True)
        visible = ongoing + completed[:100]
        visible.sort(key=lambda item: str(item["updated_at"]), reverse=True)
        return {
            "items": visible,
            "completed_limit": 100,
            "completed_history_truncated": len(completed) > 100,
        }

    def _row(self, session: Session, family: str, job_id: str, owner: str) -> Any:
        model = _MODELS.get(family)
        if model is None or not owner:
            raise KeyError(job_id)
        try:
            identity = int(job_id)
        except ValueError as error:
            raise KeyError(job_id) from error
        row = session.get(model, identity)
        if row is None:
            raise KeyError(job_id)
        # Ingestion jobs share the Hub's single private owner.
        return row

    def _card(self, session: Session, family: str, row: Any) -> dict[str, Any]:
        control = session.get(ProcessControlModel, (family, str(row.id)))
        state = getattr(row, "state", "complete")
        lecture_id = getattr(row, "lecture_id", None)
        title = family.title()
        backend = getattr(row, "backend", "")
        detail_url = "/lectures"
        upload = session.get(UploadItemModel, row.upload_item_id)
        if upload is not None:
            title, lecture_id = upload.original_filename, upload.lecture_id
            detail_url = f"/lectures/{lecture_id}" if lecture_id else "/processes#unmatched"
        stage = row.action
        # Restarting transcript cleaning repeats a paid OpenAI request.
        unsafe_paid_recovery = bool(upload and upload.kind == "transcripts")
        active = state in {"processing", "running", "attaching"}
        held = control is not None and control.requested_action in {"pause", "remove"}
        acknowledged = held and control is not None and bool(control.acknowledged_at)
        active = active and not acknowledged
        terminal = state in _FINISHED
        control_state = (
            "terminal"
            if terminal
            else "paused"
            if acknowledged
            else "pause_requested"
            if held
            else "paused"
            if state in {"paused", "interrupted"}
            else "running"
        )
        labels = {
            "terminal": state.replace("_", " ").capitalize(),
            "paused": "Paused",
            "pause_requested": "Pausing after current operation",
            "running": state.replace("_", " ").capitalize(),
        }
        pause = not terminal and not held and state not in {"paused", "interrupted"}
        restart = (
            not active
            and (not terminal or state == "failed")
            and (acknowledged or state in {"paused", "interrupted", "failed"})
        )
        if state == "failed":
            restart = False
        uncertain_recovery = bool(
            unsafe_paid_recovery
            and control
            and any(
                event.get("action") == "recovered_unacknowledged"
                for event in json.loads(control.events_json)
            )
        )
        if uncertain_recovery:
            restart = False
        if held and not acknowledged:
            restart = False
        remove = not (control and control.hidden_at)
        reason = "This action is unavailable in the current state."
        restart_reason = reason
        if uncertain_recovery or state == "failed":
            restart_reason = (
                "Retained provider work requires its existing review flow before retry."
            )
        if (
            held
            and not acknowledged
            and control is not None
            and control.requested_action == "remove"
        ):
            labels[control_state] = "Removing after current operation"
        return {
            "id": f"{family}:{row.id}",
            "family": family,
            "job_id": str(row.id),
            "title": title,
            "lecture_id": lecture_id,
            "detail_url": detail_url,
            "state": state,
            "stage": stage,
            "backend": backend,
            "attempts": getattr(row, "attempts", 0),
            "created_at": getattr(row, "created_at", ""),
            "updated_at": getattr(row, "updated_at", ""),
            "error": getattr(row, "error", None),
            "next_attempt_at": getattr(row, "next_attempt_at", None),
            "control_state": control_state,
            "control_label": labels[control_state],
            "hidden": bool(control and control.hidden_at),
            "actions": {
                name: {
                    "enabled": enabled,
                    "reason": "" if enabled else restart_reason if name == "restart" else reason,
                }
                for name, enabled in (("pause", pause), ("restart", restart), ("remove", remove))
            },
            "active": active,
        }

    def action(self, family: str, job_id: str, action: str, *, owner_id: str) -> dict[str, Any]:
        if action not in {"pause", "restart", "remove"}:
            raise ValueError("unsupported process action")
        with self.database.session() as session:
            if session.get_bind().dialect.name == "sqlite":
                session.execute(text("BEGIN IMMEDIATE"))
            row = self._row(session, family, job_id, owner_id)
            card = self._card(session, family, row)
            if not card["actions"][action]["enabled"]:
                raise ValueError(card["actions"][action]["reason"])
            if action == "restart":
                self._restart(session, row)
            control = session.get(ProcessControlModel, (family, str(row.id)))
            if control is None:
                control = ProcessControlModel(
                    family=family, job_id=str(row.id), owner_id=owner_id, events_json="[]"
                )
                session.add(control)
            control.events_json = json.dumps(
                json.loads(control.events_json)
                + [{"action": action, "owner_id": owner_id, "at": datetime.now(UTC).isoformat()}]
            )
            control.requested_action = None if action == "restart" else action
            control.acknowledged_at = None
            control.hidden_at = None
            if action != "restart" and not card["active"]:
                control.acknowledged_at = datetime.now(UTC).isoformat()
                if action == "remove":
                    control.hidden_at = control.acknowledged_at
            session.flush()
        with self.database.session() as session:
            return self._card(session, family, self._row(session, family, job_id, owner_id))

    def _restart(self, session: Session, row: Any) -> None:
        revision = session.scalar(
            select(StudyRevisionModel).where(
                StudyRevisionModel.upload_item_id == row.upload_item_id
            )
        )
        if revision is not None and revision.state == "removed":
            raise ValueError("Restore or reupload removed material before restarting.")
        upload = session.get(UploadItemModel, row.upload_item_id)
        if upload is None:
            raise ValueError("upload is missing")
        exact = session.scalar(
            select(StudyRevisionModel).where(
                StudyRevisionModel.lecture_id == upload.lecture_id,
                StudyRevisionModel.kind == upload.kind,
                StudyRevisionModel.source_sha256 == upload.sha256,
            )
        )
        if exact is not None and exact.upload_item_id != upload.id:
            raise ValueError("This retained upload was superseded; use its current upload.")
        row.state = upload.state = "queued"
        row.next_attempt_at = None
        from oms_hub.ingestion.repository import IngestionRepository

        IngestionRepository(self.database)._sync_batch_state(session, upload.batch_id)
