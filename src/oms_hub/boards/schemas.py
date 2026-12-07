"""Request and response bodies for ``/api/boards`` (unknown fields are refused)."""

from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

Provider = Literal["truelearn", "uworld"]
TimingMode = Literal["timed", "untimed"]
SelectionMode = Literal["targeted", "mixed"]
PassType = Literal["first_pass", "repeat", "mixed"]
ReviewStatus = Literal["not_reviewed", "in_review", "reviewed"]
RuleStatus = Literal["provisional", "verified"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _blank_to_none(value: object) -> object:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


class BlockIn(_Strict):
    id: UUID | None = None
    completed_at: AwareDatetime
    week_id: str | None = None
    provider: Provider
    attempted: int = Field(ge=1, le=500)
    correct: int = Field(ge=0, le=500)
    timing_mode: TimingMode
    selection_mode: SelectionMode
    pass_type: PassType = "first_pass"
    block_topic: str | None = Field(default=None, max_length=80)
    review_status: ReviewStatus = "not_reviewed"
    counts_toward_dosys: bool = True
    duration_min: int | None = Field(default=None, ge=1, le=600)
    external_test_id: str | None = Field(default=None, max_length=64)

    _blank_topic = field_validator("block_topic", "external_test_id", "week_id", mode="before")(
        _blank_to_none
    )

    @model_validator(mode="after")
    def _correct_within_attempted(self) -> Self:
        if self.correct > self.attempted:
            raise ValueError("correct cannot be more than attempted")
        return self


class BlockPatch(_Strict):
    completed_at: AwareDatetime | None = None
    provider: Provider | None = None
    attempted: int | None = Field(default=None, ge=1, le=500)
    correct: int | None = Field(default=None, ge=0, le=500)
    timing_mode: TimingMode | None = None
    selection_mode: SelectionMode | None = None
    pass_type: PassType | None = None
    block_topic: str | None = Field(default=None, max_length=80)
    review_status: ReviewStatus | None = None
    counts_toward_dosys: bool | None = None
    duration_min: int | None = Field(default=None, ge=1, le=600)
    external_test_id: str | None = Field(default=None, max_length=64)

    _blank_topic = field_validator("block_topic", "external_test_id", mode="before")(_blank_to_none)


class BlockOut(BaseModel):
    id: str
    completed_at: str
    eastern_date: date
    week_id: str | None
    provider: Provider
    attempted: int
    correct: int
    timing_mode: TimingMode
    selection_mode: SelectionMode
    pass_type: PassType
    block_topic: str | None
    review_status: ReviewStatus
    counts_toward_dosys: bool
    duration_min: int | None
    external_test_id: str | None
    deleted_at: str | None
    updated_at: str


class WeekComplianceOut(BaseModel):
    week_id: str
    week_number: int
    start_date: date
    end_date: date
    deadline_at: str
    min_questions: int
    min_truelearn_pct: float
    completion_pct: float
    required_mode: TimingMode
    video_required: bool
    video_completed: bool
    rule_status: RuleStatus
    rule_version: str
    completed_questions: int
    required_questions: int
    remaining_questions: int
    completion_ratio: float
    completion_ok: bool
    truelearn_questions: int
    truelearn_share: float | None
    truelearn_ok: bool
    timed_questions: int
    untimed_questions: int
    timing_warning: bool
    video_ok: bool
    accuracy: float | None
    status: Literal["upcoming", "in_progress", "met", "deficit"]


class SavedBlock(BaseModel):
    block: BlockOut
    created: bool
    week: WeekComplianceOut | None
    warnings: list[str] = []


class BlockPage(BaseModel):
    items: list[BlockOut]
    total: int
    limit: int
    offset: int


class WeekPatch(_Strict):
    video_completed: bool | None = None
    start_date: date | None = None
    end_date: date | None = None
    deadline_at: AwareDatetime | None = None
    min_questions: int | None = Field(default=None, ge=1, le=2000)
    required_mode: TimingMode | None = None
    rule_status: RuleStatus | None = None
