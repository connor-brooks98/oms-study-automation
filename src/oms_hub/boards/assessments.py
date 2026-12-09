"""Assessments: owner-entered scores and manual school clearance.

A saved score never changes ``clearance_status``; ``cleared`` needs an explicit
``confirm_school_authorization`` in the same request.
"""

import json
from collections.abc import Callable
from datetime import date, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import select

from oms_hub.boards.blueprint import load_blueprint
from oms_hub.boards.clock import to_utc_iso
from oms_hub.boards.models import AssessmentModel, BoardsConfigModel
from oms_hub.boards.schemas import (
    AssessmentIn,
    AssessmentOut,
    AssessmentPatch,
    Breakdown,
    ClearanceBanner,
)
from oms_hub.boards.seed import DEFAULT_CONFIG
from oms_hub.boards.service import BoardsInvalid, BoardsNotFound
from oms_hub.db import Database

_SCORE_RANGES = {"percent": (0.0, 100.0), "comsae_3digit": (200.0, 800.0)}
_REQUIRED = ("name", "exam_type", "exam_date", "score_unit", "target_threshold", "clearance_status")


def _breakdown_json(breakdown: Breakdown | None) -> str | None:
    if breakdown is None:
        return None
    blueprint = load_blueprint()
    allowed = {
        "dim1": {category.code for category in blueprint.dim1},
        "dim2": {category.code for category in blueprint.dim2},
    }
    data = breakdown.model_dump(exclude_unset=True)
    for dimension, ratings in data.items():
        unknown = sorted(set(ratings) - allowed[dimension])
        if unknown:
            raise BoardsInvalid(f"Unknown {dimension} categories: {', '.join(unknown)}.")
    return json.dumps(data, sort_keys=True)


def _check_score(value: float | None, unit: str) -> None:
    if value is None:
        return
    low, high = _SCORE_RANGES[unit]
    if not low <= value <= high:
        raise BoardsInvalid(f"A {unit} score must be between {low:g} and {high:g}.")


def _require_confirmation(status: str | None, confirmed: bool) -> None:
    if status == "cleared" and not confirmed:
        raise BoardsInvalid("Setting cleared needs confirm_school_authorization.")


def _out(row: AssessmentModel) -> AssessmentOut:
    return AssessmentOut(
        id=row.id,
        name=row.name,
        exam_type=cast(Any, row.exam_type),
        exam_date=date.fromisoformat(row.exam_date),
        score_value=row.score_value,
        score_unit=cast(Any, row.score_unit),
        target_threshold=row.target_threshold,
        blueprint_version=row.blueprint_version,
        breakdown=json.loads(row.breakdown_json) if row.breakdown_json else None,
        clearance_status=cast(Any, row.clearance_status),
        notes=row.notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class AssessmentsService:
    def __init__(self, database: Database, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._clock = clock

    def _stamp(self) -> str:
        return to_utc_iso(self._clock())

    def list(self) -> list[AssessmentOut]:
        with self._database.session() as session:
            rows = session.scalars(
                select(AssessmentModel).order_by(AssessmentModel.exam_date, AssessmentModel.name)
            ).all()
            return [_out(row) for row in rows]

    def create(self, body: AssessmentIn) -> AssessmentOut:
        _require_confirmation(body.clearance_status, body.confirm_school_authorization)
        _check_score(body.score_value, body.score_unit)
        stamp = self._stamp()
        with self._database.session() as session:
            row = AssessmentModel(
                id=str(uuid4()),
                name=body.name,
                exam_type=body.exam_type,
                exam_date=body.exam_date.isoformat(),
                score_value=body.score_value,
                score_unit=body.score_unit,
                target_threshold=body.target_threshold,
                blueprint_version=load_blueprint().version,
                breakdown_json=_breakdown_json(body.breakdown),
                clearance_status=body.clearance_status,
                notes=body.notes,
                created_at=stamp,
                updated_at=stamp,
            )
            session.add(row)
            session.flush()
            return _out(row)

    def update(self, assessment_id: str, patch: AssessmentPatch) -> AssessmentOut:
        changes = patch.model_dump(exclude_unset=True, exclude={"confirm_school_authorization"})
        if any(changes.get(key, "") is None for key in _REQUIRED):
            raise BoardsInvalid("Required assessment fields cannot be empty.")
        _require_confirmation(changes.get("clearance_status"), patch.confirm_school_authorization)
        with self._database.session() as session:
            row = session.get(AssessmentModel, assessment_id)
            if row is None:
                raise BoardsNotFound(assessment_id)
            _check_score(
                changes.get("score_value", row.score_value),
                changes.get("score_unit", row.score_unit),
            )
            for key, value in changes.items():
                if key == "breakdown":
                    row.breakdown_json = _breakdown_json(patch.breakdown)
                elif key == "exam_date":
                    row.exam_date = value.isoformat()
                else:
                    setattr(row, key, value)
            row.updated_at = self._stamp()
            session.flush()
            return _out(row)

    def delete(self, assessment_id: str) -> None:
        with self._database.session() as session:
            row = session.get(AssessmentModel, assessment_id)
            if row is None:
                raise BoardsNotFound(assessment_id)
            session.delete(row)

    def clearance_banner(self) -> ClearanceBanner:
        with self._database.session() as session:
            latest = session.scalars(
                select(AssessmentModel)
                .where(AssessmentModel.clearance_status.in_(("cleared", "remediation")))
                .order_by(AssessmentModel.exam_date.desc(), AssessmentModel.updated_at.desc())
                .limit(1)
            ).first()
            config = {
                **DEFAULT_CONFIG,
                **{row.key: row.value for row in session.scalars(select(BoardsConfigModel))},
            }
            booked = config["booked_exam_date"]
            return ClearanceBanner(
                status=cast(Any, latest.clearance_status if latest else "pending"),
                source_name=latest.name if latest else None,
                preferred_exam_date=date.fromisoformat(config["target_exam_date"]),
                booked_exam_date=date.fromisoformat(booked) if booked else None,
            )
