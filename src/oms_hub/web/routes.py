from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import OperationalError

from oms_hub.artifact_writes import ArtifactWriteClaimLost, ArtifactWriteContended
from oms_hub.domain import (
    StepStatus,
    V2StepName,
)
from oms_hub.filed_lists import Filed, by_course, filed_lists, filed_steps
from oms_hub.ingestion.domain import UploadKind
from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.lecture_groups import GroupConflict, LectureGroups, lecture_key
from oms_hub.lecture_materials import LectureMaterials, revision_readiness_problem
from oms_hub.models import LectureModel, LecturePassModel
from oms_hub.naming import group_display_title
from oms_hub.progress import overall_status
from oms_hub.repositories import CatalogRepository, LectureInput
from oms_hub.transcripts.pipeline import short_transcript_percent
from oms_hub.web.csrf import require_form_csrf
from oms_hub.web.lecture_labels import lecture_label
from oms_hub.web.lecture_urls import find_lecture, readable_url
from oms_hub.web.schemas import ExamDateUpdate, LectureApi, LecturePassUpdate, StepApi

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
router = APIRouter()

_COURSE_HUES = {
    "clinical neuroscience": 290,
    "neuro": 290,
    "neuroscience": 290,
    "msk": 50,
    "opp": 175,
    "epc": 95,
    "heme lymph": 15,
    "heme": 15,
    "cardio": 340,
    "renal": 135,
    "resp": 210,
    "respiratory": 210,
}
_V2_STEP_VALUES = {name.value for name in V2StepName}
_V2_RELEASE_VALUES = {
    name.value for name in V2StepName.first_release()
}


def _repo(request: Request) -> CatalogRepository:
    return CatalogRepository(request.app.state.database)


def _dashboard_context(request: Request) -> dict[str, object]:
    repository = _repo(request)
    ingestion = IngestionRepository(request.app.state.database)
    grouped: OrderedDict[str, dict[int, list[dict[str, object]]]] = (
        OrderedDict()
    )
    review_count = 0
    lectures = repository.list_lectures()
    hours: dict[int, list[LectureModel]] = {}
    for lecture in sorted(lectures, key=lambda item: item.lecture_number):
        hours.setdefault(lecture.combined_into_id or lecture.id, []).append(lecture)
    for lecture in lectures:
        if lecture.combined_into_id is not None:
            continue
        group = hours[lecture.id]
        needs_review = sum(
            item.name in _V2_STEP_VALUES and item.status == "needs_review"
            for item in lecture.steps
        )
        review_count += needs_review
        v2_steps = {
            step.name: step.status
            for step in lecture.steps
            if step.name in _V2_STEP_VALUES
        }
        status = overall_status(v2_steps)
        release_steps = [
            v2_steps.get(step.value, StepStatus.WAITING.value)
            for step in V2StepName.first_release()
        ]
        release_completed = sum(
            value in {StepStatus.COMPLETE.value, StepStatus.SKIPPED.value}
            for value in release_steps
        )
        current_kinds = {
            revision.kind
            for revision in ingestion.list_current_revisions(lecture.id)
        }
        transcripts_filed = all(
            any(
                revision.kind is UploadKind.TRANSCRIPTS
                for revision in ingestion.list_current_revisions(hour.id)
            )
            for hour in group
        )
        v2_row = {
            "lecture": lecture,
            "title": group_display_title([lecture_key(hour) for hour in group]),
            "status": status.value,
            "status_label": (
                "Materials ready"
                if status.value == "complete"
                else status.value.replace("_", " ").title()
            ),
            "completed": release_completed,
            "total": len(release_steps),
            "percent": round(
                release_completed / len(release_steps) * 100
            ),
            "has_slides": UploadKind.SLIDES in current_kinds,
            "has_transcript": transcripts_filed,
            "passes_completed": sum(bool(item.completed_on) for item in lecture.passes),
            "passes_total": len(lecture.passes),
            # Latest change to any hour's materials steps; empty when nothing was uploaded.
            "activity_at": max(
                (
                    step.updated_at
                    for hour in group
                    for step in hour.steps
                    if step.name in _V2_STEP_VALUES
                    and step.status != StepStatus.WAITING.value
                ),
                default="",
            ),
        }
        grouped.setdefault(lecture.subject, OrderedDict()).setdefault(
            lecture.exam_number,
            [],
        ).append(v2_row)
    review_count += len(repository.list_import_issues())
    rows = [row for exams in grouped.values() for lectures in exams.values() for row in lectures]
    return {
            "recent_rows": sorted(
                (row for row in rows if row["activity_at"]),
                key=lambda row: str(row["activity_at"]),
                reverse=True,
            )[:5],
            "recent_lectures": [
                {"id": cast(LectureModel, row["lecture"]).id, "title": row["title"]}
                for exams in grouped.values()
                for lectures in exams.values()
                for row in lectures
            ],
            "courses": [
                {
                    "name": subject,
                    "hue": _course_hue(subject),
                    "lecture_count": sum(
                        len(lectures) for lectures in exams.values()
                    ),
                    "exams": [
                        {
                            "number": exam_number,
                            "lectures": lectures,
                        }
                        for exam_number, lectures in sorted(exams.items())
                    ],
                }
                for subject, exams in grouped.items()
            ],
            "review_count": review_count,
            # Everything waiting on the owner on the Uploads & processing page.
            "attention_count": review_count
            + len(ingestion.list_quarantined())
            + len(ingestion.list_proposed_revisions()),
        }


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request) -> HTMLResponse:
    context = _dashboard_context(request)
    context["level1"] = request.app.state.boards_service.today()
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context=context,
    )


@router.get("/lectures", response_class=HTMLResponse)
def lecture_library(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context=_dashboard_context(request),
    )


@router.get("/lectures/filed", response_class=HTMLResponse)
def filed_lectures(request: Request) -> HTMLResponse:
    found = filed_lists(request.app.state.database, request.app.state.settings)
    sections = [
        {
            "id": kind.value,
            "title": title,
            "courses": by_course(found[kind]),
            "filed": sum(row.state is Filed.FILED for row in found[kind]),
            "total": len(found[kind]),
        }
        for kind, title in ((UploadKind.SLIDES, "Slides"), (UploadKind.TRANSCRIPTS, "Transcripts"))
    ]
    return templates.TemplateResponse(
        request=request,
        name="filed_lists.html",
        context={
            "sections": sections,
            "look_count": sum(
                row.state not in (Filed.FILED, Filed.MISSING)
                for rows in found.values()
                for row in rows
            ),
        },
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/lectures/exams/{exam_number}/passes", response_class=HTMLResponse)
def exam_passes(request: Request, exam_number: int, subject: str) -> HTMLResponse:
    lectures = [
        lecture
        for lecture in _repo(request).list_exam_lectures(subject, exam_number)
        if lecture.combined_into_id is None
    ]
    if not lectures:
        raise HTTPException(404, "exam was not found")
    dates = {lecture.exam_date for lecture in lectures}
    exam_date_conflict = len(dates) > 1
    exam_date = dates.pop() if not exam_date_conflict else None
    return templates.TemplateResponse(
        request=request,
        name="exam_passes.html",
        context={
            "subject": subject,
            "exam_number": exam_number,
            "lectures": lectures,
            "exam_date": exam_date,
            "exam_date_conflict": exam_date_conflict,
            "course_hue": _course_hue(subject),
        },
    )


@router.get("/lectures/{lecture_id}")
def lecture_by_id(request: Request, lecture_id: int) -> RedirectResponse:
    return RedirectResponse(readable_url(request, lecture_id), status_code=303)


@router.get("/lectures/{course}/{number:int}", response_class=HTMLResponse)
def lecture_detail(
    request: Request, course: str, number: int, exam: int | None = None
) -> Response:
    lecture_id = find_lecture(request, course, number, exam)
    if isinstance(lecture_id, RedirectResponse):
        return lecture_id
    repository = _repo(request)
    lecture = repository.get_lecture(lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found.")
    group = repository.lecture_group(lecture_id)
    v2_steps = {
        step.name: step.status
        for step in lecture.steps
        if step.name in _V2_STEP_VALUES
    }
    status = overall_status(v2_steps)
    step_by_name = {
        step.name: step
        for step in lecture.steps
        if step.name in _V2_RELEASE_VALUES
    }
    release_steps = [
        step_by_name[name.value]
        for name in V2StepName.first_release()
        if name.value in step_by_name
    ]
    completed = sum(
        step.status in {StepStatus.COMPLETE.value, StepStatus.SKIPPED.value}
        for step in release_steps
    )
    revisions = {
        revision.kind: revision
        for revision in IngestionRepository(
            request.app.state.database
        ).list_current_revisions(lecture_id)
    }
    slide_revision = revisions.get(UploadKind.SLIDES)
    transcript_revision = revisions.get(UploadKind.TRANSCRIPTS)
    materials = LectureMaterials(request.app.state.database, request.app.state.settings)
    ingestion = IngestionRepository(request.app.state.database)
    transcript_parts = []
    for hour in group:
        revision = (
            transcript_revision
            if hour.id == lecture.id
            else next(
                (
                    item
                    for item in ingestion.list_current_revisions(hour.id)
                    if item.kind is UploadKind.TRANSCRIPTS
                ),
                None,
            )
        )
        transcript_parts.append(
            {
                "lecture": hour,
                "revision": revision,
                "roles": materials.available_roles(revision),
                "removed": materials.list_removed(hour.id),
                "cleaned_by": ingestion.cleaned_by(revision.id) if revision else None,
                "short_percent": short_transcript_percent(
                    revision, request.app.state.settings.transcript_min_clean_ratio
                ),
                "heading": f"Transcript · Lecture {hour.lecture_number}: {hour.topic}",
            }
        )
    all_lectures = repository.list_lectures()
    subject_lectures = sorted(
        (
            item
            for item in all_lectures
            if item.subject == lecture.subject and item.combined_into_id is None
        ),
        key=lambda item: (item.exam_number, item.lecture_number, item.id),
    )
    position = next(index for index, item in enumerate(subject_lectures) if item.id == lecture.id)
    joined = {item.combined_into_id for item in all_lectures if item.combined_into_id}
    combine_candidate = next(
        (
            item
            for item in all_lectures
            if item.subject == lecture.subject
            and item.exam_number == lecture.exam_number
            and item.lecture_number == group[-1].lecture_number + 1
            and item.combined_into_id is None
            and item.id not in joined
        ),
        None,
    )
    return templates.TemplateResponse(
        request=request,
        name="lecture.html",
        context={
            "lecture": lecture,
            "anki_deck": request.app.state.lecture_cards.overview(lecture_id),
            "title": group_display_title([lecture_key(hour) for hour in group]),
            "group_members": group,
            "combine_candidate": combine_candidate,
            "transcript_parts": transcript_parts,
            "status": status.value,
            "status_label": status.value.replace("_", " ").title(),
            "progress_percent": round(
                completed / len(release_steps) * 100
            )
            if release_steps
            else 0,
            "release_steps": release_steps,
            "slide_revision": slide_revision,
            "material_roles": {
                "slides": materials.available_roles(slide_revision),
                "transcripts": materials.available_roles(transcript_revision),
            },
            "proposed_revisions": tuple(
                revision for revision in IngestionRepository(
                    request.app.state.database
                ).list_proposed_revisions() if revision.lecture_id == lecture_id
            ),
            "removed_materials": LectureMaterials(
                request.app.state.database, request.app.state.settings
            ).list_removed(lecture_id),
            "slide_problem": revision_readiness_problem(slide_revision),
            "transcript_revision": transcript_revision,
            "transcript_problem": revision_readiness_problem(
                transcript_revision
            ),
            "course_hue": _course_hue(lecture.subject),
            "previous_lecture": subject_lectures[position - 1] if position else None,
            "next_lecture": (
                subject_lectures[position + 1]
                if position + 1 < len(subject_lectures)
                else None
            ),
            "pass_resources": repository.list_pass_resources(),
        },
    )


def _regroup(
    request: Request, lecture_id: int, csrf_token: str | None, *, combine: bool
) -> Response:
    owner = getattr(request.state, "study_owner_id", None)
    if not isinstance(owner, str) or not owner:
        raise HTTPException(403, "Private study owner required.")
    require_form_csrf(request, csrf_token)
    groups = LectureGroups(request.app.state.database, request.app.state.settings)
    try:
        primary = (groups.combine_next if combine else groups.separate_last)(lecture_id)
    except KeyError as error:
        raise HTTPException(404, "Lecture not found.") from error
    except GroupConflict as error:
        raise HTTPException(409, str(error)) from error
    except (ArtifactWriteContended, ArtifactWriteClaimLost, OperationalError) as error:
        raise HTTPException(
            409, "A lecture operation is active. Wait for it to stop and try again."
        ) from error
    return RedirectResponse(
        f"/lectures/{primary}", status_code=303, headers={"Cache-Control": "private, no-store"}
    )


@router.post("/lectures/{lecture_id}/combine-next")
def combine_next_lecture(
    request: Request, lecture_id: int, csrf_token: str | None = Form(default=None)
) -> Response:
    """Make the next lecture the next hour of this one (a multi-hour lecture)."""
    return _regroup(request, lecture_id, csrf_token, combine=True)


@router.post("/lectures/{lecture_id}/separate-last")
def separate_last_lecture(
    request: Request, lecture_id: int, csrf_token: str | None = Form(default=None)
) -> Response:
    return _regroup(request, lecture_id, csrf_token, combine=False)


@router.get("/review")
def review() -> RedirectResponse:
    """Review moved to the Uploads & processing page (Part C4)."""
    return RedirectResponse("/processes#replacements", status_code=303)


def review_context(request: Request) -> dict[str, object]:
    """Replacements, lecture steps and tracker issues for the Uploads & processing page."""
    repository = _repo(request)
    proposed_revisions = IngestionRepository(
        request.app.state.database
    ).list_proposed_revisions()
    proposed_revision_labels = {
        revision.id: lecture_label(lecture.subject, lecture.lecture_number)
        for revision in proposed_revisions
        if (lecture := repository.get_lecture(revision.lecture_id)) is not None
    }
    lectures = [
        item
        for item in repository.list_lectures()
        if any(
            step.name in _V2_STEP_VALUES and step.status == "needs_review"
            for step in item.steps
        )
    ]
    return {
        "review_lectures": lectures,
        "lecture_hues": {lecture.id: _course_hue(lecture.subject) for lecture in lectures},
        "import_issues": repository.list_import_issues(),
        "proposed_revisions": proposed_revisions,
        "proposed_revision_labels": proposed_revision_labels,
    }


@router.post("/lectures/{lecture_id}/metadata")
def update_lecture_metadata(
    lecture_id: int,
    request: Request,
    subject: str = Form(),
    exam_number: int = Form(),
    lecture_number: int = Form(),
    topic: str = Form(),
    lecturer: str = Form(default=""),
    exam_date: str = Form(default=""),
) -> RedirectResponse:
    _repo(request).update_lecture(
        lecture_id,
        LectureInput(
            subject.strip(),
            exam_number,
            lecture_number,
            topic.strip(),
            lecturer.strip(),
            exam_date or None,
        ),
    )
    return RedirectResponse(f"/lectures/{lecture_id}", status_code=303)


@router.post("/review/import-issues/{issue_id}/resolve")
def resolve_import_issue(
    issue_id: int,
    request: Request,
    subject: str = Form(),
    exam_number: int = Form(),
    lecture_number: int = Form(),
    topic: str = Form(),
    lecturer: str = Form(default=""),
) -> RedirectResponse:
    repository = _repo(request)
    repository.upsert_lecture(
        LectureInput(
            subject=subject.strip(),
            exam_number=exam_number,
            lecture_number=lecture_number,
            topic=topic.strip(),
            lecturer=lecturer.strip(),
            exam_date=None,
        )
    )
    repository.resolve_import_issue(issue_id)
    return RedirectResponse("/processes#import-issues", status_code=303)


@router.get("/api/lectures", response_model=list[LectureApi])
def lecture_api(request: Request) -> list[LectureApi]:
    # School Scout fetches what isn't complete here, so a lecture whose filed copy is in use
    # stays complete while a replacement waits for the owner.
    filed = filed_steps(request.app.state.database)
    return [
        LectureApi(
            id=lecture.id,
            subject=lecture.subject,
            exam_number=lecture.exam_number,
            lecture_number=lecture.lecture_number,
            topic=lecture.topic,
            lecturer=lecture.lecturer,
            exam_date=lecture.exam_date,
            scheduled_start_utc=lecture.scheduled_start_utc,
            campus=lecture.campus,
            combined_into_id=lecture.combined_into_id,
            steps=[
                StepApi(
                    name=step.name,
                    status=(
                        StepStatus.COMPLETE.value
                        if (lecture.id, step.name) in filed
                        else step.status
                    ),
                    detail=step.detail,
                )
                for step in lecture.steps
            ],
        )
        for lecture in _repo(request).list_lectures()
    ]


def _pass_payload(lecture_pass: LecturePassModel) -> dict[str, int | str | None]:
    return {
        "position": lecture_pass.position,
        "completed_on": lecture_pass.completed_on,
        "resource": lecture_pass.resource,
    }


@router.patch("/api/lectures/{lecture_id}/passes/{position}")
def update_lecture_pass(
    request: Request,
    lecture_id: int,
    position: int,
    update: LecturePassUpdate,
) -> JSONResponse:
    require_form_csrf(request, None)
    if not update.model_fields_set:
        raise HTTPException(422, "at least one pass field is required")

    repository = _repo(request)
    update_completed = "completed" in update.model_fields_set
    replace_completed = "completed_on" in update.model_fields_set
    if update_completed and replace_completed:
        raise HTTPException(422, "completed and completed_on cannot be combined")
    update_completed = update_completed or replace_completed
    completed_on = (
        update.completed_on.isoformat()
        if replace_completed and update.completed_on is not None
        else datetime.now(
            ZoneInfo(request.app.state.settings.timezone)
        ).date().isoformat()
        if update.completed
        else None
    )
    update_resource = "resource" in update.model_fields_set
    resource = (
        update.resource.strip() or None
        if update_resource and update.resource
        else None
    )
    if resource and resource.casefold() == "other":
        raise HTTPException(422, "resource cannot be Other")
    try:
        saved = repository.update_pass(
            lecture_id,
            position,
            update_completed=update_completed,
            completed_on=completed_on,
            replace_completed=replace_completed,
            update_resource=update_resource,
            resource=resource,
        )
    except KeyError as error:
        raise HTTPException(404, "lecture pass was not found") from error
    return JSONResponse(
        _pass_payload(saved),
        headers={"Cache-Control": "no-store"},
    )


@router.patch("/api/lectures/exams/{exam_number}/date")
def update_exam_date(
    request: Request,
    exam_number: int,
    subject: str,
    update: ExamDateUpdate,
) -> JSONResponse:
    require_form_csrf(request, None)
    try:
        exam_date = _repo(request).update_exam_date(
            subject,
            exam_number,
            update.exam_date.isoformat(),
        )
    except KeyError as error:
        raise HTTPException(404, "exam was not found") from error
    return JSONResponse({"exam_date": exam_date}, headers={"Cache-Control": "no-store"})


@router.post("/api/lectures/{lecture_id}/passes")
def add_lecture_pass(request: Request, lecture_id: int) -> JSONResponse:
    require_form_csrf(request, None)
    try:
        lecture_pass = _repo(request).append_pass(lecture_id)
    except KeyError as error:
        raise HTTPException(404, "lecture was not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return JSONResponse(
        _pass_payload(lecture_pass),
        status_code=201,
        headers={"Cache-Control": "no-store"},
    )


def _course_hue(subject: str) -> int:
    normalized = " ".join(
        subject.casefold().replace("&", " ").replace("/", " ").split()
    )
    for name, hue in _COURSE_HUES.items():
        if name in normalized or normalized in name:
            return hue
    return 255
