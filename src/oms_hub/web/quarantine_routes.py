from typing import Annotated, cast

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from oms_hub.ingestion.repository import IngestionRepository
from oms_hub.ingestion.service import IngestionService
from oms_hub.repositories import CatalogRepository

router = APIRouter(prefix="/quarantine")


def _repository(request: Request) -> IngestionRepository:
    return cast(
        IngestionRepository,
        request.app.state.ingestion_repository,
    )


def _service(request: Request) -> IngestionService:
    return cast(IngestionService, request.app.state.ingestion_service)


def unmatched_context(request: Request) -> dict[str, object]:
    """Unmatched uploads for the Uploads & processing page."""
    repository = _repository(request)
    items = repository.list_quarantined()
    lectures = CatalogRepository(request.app.state.database).list_lectures()
    return {
            "items": items,
            "deletable_ids": {
                item.id for item in items if repository.can_delete_unmatched(item.id)
            },
            "lecture_catalog": [
                {
                    "id": lecture.id,
                    "course": lecture.subject,
                    "exam": lecture.exam_number,
                    "label": f"{lecture.subject} · Exam {lecture.exam_number} · "
                    f"Lecture {lecture.lecture_number:02d} — {lecture.topic}",
                }
                for lecture in lectures
            ],
        }


@router.get("")
def quarantine_page() -> RedirectResponse:
    """Unmatched uploads moved to the Uploads & processing page (Part C4)."""
    return RedirectResponse("/processes#unmatched", status_code=303)


@router.post("/{item_id}/assign")
def assign_item(
    item_id: str,
    request: Request,
    lecture_id: Annotated[int, Form()],
) -> RedirectResponse:
    try:
        _service(request).assign(item_id, lecture_id)
    except KeyError as error:
        raise HTTPException(404, "upload or lecture not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return RedirectResponse("/processes#unmatched", status_code=303)
