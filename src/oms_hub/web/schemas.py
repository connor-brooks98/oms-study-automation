from datetime import date

from pydantic import BaseModel, Field


class StepApi(BaseModel):
    name: str
    status: str
    detail: str | None


class LecturePassUpdate(BaseModel):
    completed: bool = False
    completed_on: date | None = None
    resource: str | None = Field(default=None, max_length=100)


class ExamDateUpdate(BaseModel):
    exam_date: date


class LectureApi(BaseModel):
    id: int
    subject: str
    exam_number: int
    lecture_number: int
    topic: str
    lecturer: str
    exam_date: str | None
    scheduled_start_utc: str | None
    campus: str | None
    # Set on a later hour of a combined lecture: the first hour, which holds the slides.
    combined_into_id: int | None = None
    steps: list[StepApi]
