"""Request and response bodies for ``/api/boards`` (unknown fields are refused)."""

from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from oms_hub.boards.models import DIM1_CODES, DIM2_CODES, PLAN_FLAGS

Provider = Literal["truelearn", "uworld", "amboss"]
TimingMode = Literal["timed", "untimed"]
SelectionMode = Literal["targeted", "mixed"]
PassType = Literal["first_pass", "repeat", "mixed"]
ReviewStatus = Literal["not_reviewed", "in_review", "reviewed"]
RuleStatus = Literal["provisional", "verified"]
AssessmentType = Literal["truelearn_midterm", "comsae", "uworld_sa", "other"]
ScoreUnit = Literal["percent", "comsae_3digit"]
ClearanceStatus = Literal["pending", "cleared", "remediation", "not_applicable"]
Rating = Literal["low", "borderline", "high"]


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


SystemTag = Literal[
    "Unknown",
    "Cardio",
    "Resp",
    "Renal",
    "GI",
    "Endo",
    "Repro",
    "MSK",
    "Neuro",
    "Psych",
    "Heme/Onc",
    "Immuno",
    "Derm",
    "Multisystem",
]
DisciplineTag = Literal["Unknown", "Path", "Pharm", "Micro", "Physio", "Biochem", "OMM", "Other"]
ErrorType = Literal["knowledge", "reasoning", "test_taking"]
ErrorSubtype = Literal["misread", "premature_closure", "pacing"]


class QidPaste(_Strict):
    provider: Provider
    raw_qids: list[str] | None = Field(default=None, max_length=500)
    raw_text: str | None = Field(default=None, max_length=20000)

    @model_validator(mode="after")
    def _exactly_one_source(self) -> Self:
        if (self.raw_qids is None) == (self.raw_text is None):
            raise ValueError("send raw_qids or raw_text, not both")
        return self


class AnkingMatch(BaseModel):
    note_id: int
    card_preview: str | None
    source_tag: str
    queued: bool


class MissedOut(BaseModel):
    id: str
    block_id: str
    provider: Provider
    raw_qid: str
    system_tag: SystemTag
    discipline_tag: DisciplineTag
    is_omm: bool
    error_type: ErrorType | None
    error_subtype: ErrorSubtype | None
    takeaway: str | None
    dim1_competency: str | None
    dim2_presentation: str | None
    created_at: str
    matches: list[AnkingMatch]


class MissedList(BaseModel):
    block_id: str
    missed_count: int
    items: list[MissedOut]


class MissedPatch(_Strict):
    system_tag: SystemTag | None = None
    discipline_tag: DisciplineTag | None = None
    is_omm: bool | None = None
    error_type: ErrorType | None = None
    error_subtype: ErrorSubtype | None = None
    takeaway: str | None = Field(default=None, max_length=220)
    # Blueprint overrides: a code from the Feb 2025 blueprint, or null for the rollup.
    dim1_competency: str | None = None
    dim2_presentation: str | None = None

    _blank_takeaway = field_validator(
        "takeaway", "dim1_competency", "dim2_presentation", mode="before"
    )(_blank_to_none)

    @field_validator("dim1_competency")
    @classmethod
    def _dim1_code(cls, value: str | None) -> str | None:
        if value is not None and value not in DIM1_CODES:
            raise ValueError(f"unknown Dimension 1 code: {value}")
        return value

    @field_validator("dim2_presentation")
    @classmethod
    def _dim2_code(cls, value: str | None) -> str | None:
        if value is not None and value not in DIM2_CODES:
            raise ValueError(f"unknown Dimension 2 code: {value}")
        return value


class AnkingIndexRow(_Strict):
    provider: Provider
    raw_qid: str = Field(min_length=1, max_length=32)
    note_id: int = Field(gt=0)
    card_preview: str | None = Field(default=None, max_length=200)
    source_tag: str = Field(min_length=1, max_length=300)
    snapshot_date: date


CapacityFlag = Literal["light", "normal", "heavy", "exam"]


class QueueCard(BaseModel):
    id: str
    note_id: int
    card_preview: str | None
    source_tag: str | None
    created_at: str
    # True for a related (keyword) suggestion the owner queued: not a QID match.
    related: bool = False


class QueueGroup(BaseModel):
    missed_q_id: str | None
    raw_qid: str | None
    provider: Provider | None
    block_id: str | None
    block_eastern_date: date | None
    system_tag: str | None
    discipline_tag: str | None
    items: list[QueueCard]


class QueueOut(BaseModel):
    groups: list[QueueGroup]
    pending_count: int
    approved_waiting_count: int
    approved_today_count: int
    daily_card_cap: int
    remaining_today: int
    overdue_paused: bool
    overdue_pause_threshold: int
    last_mac_pull_at: str
    last_mac_overdue_count: int


class QueueSend(_Strict):
    """Queue items to unsuspend now, every waiting match of one block, or all approved ones."""

    item_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)
    block_id: str | None = None
    approved: Literal[True] | None = None

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if [self.item_ids, self.block_id, self.approved].count(None) != 2:
            raise ValueError("send one of item_ids, block_id or approved")
        return self


class SendOut(BaseModel):
    anki_open: bool
    cards_unsuspended: int
    # Matches (queue items) whose cards were all active already.
    already_active: int
    # Still approved: for another send, or the nightly job.
    waiting: int
    sync_started: bool
    message: str


class DecidedOut(QueueOut):
    """The queue after a decision, and what sending the approved cards did."""

    sent: SendOut | None


class QueueDecision(_Strict):
    approve_ids: list[str] = Field(default_factory=list, max_length=500)
    skip_ids: list[str] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _disjoint(self) -> Self:
        if set(self.approve_ids) & set(self.skip_ids):
            raise ValueError("an item cannot be approved and skipped at once")
        return self


class BoardsSettings(BaseModel):
    target_exam_date: date
    daily_card_cap: int
    overdue_pause_threshold: int
    last_mac_pull_at: str
    last_mac_overdue_count: int
    booked_exam_date: date | None = None


class SettingsPatch(_Strict):
    target_exam_date: date | None = None
    booked_exam_date: date | None = None
    daily_card_cap: int | None = Field(default=None, ge=0, le=100)
    overdue_pause_threshold: int | None = Field(default=None, ge=0, le=10000)


class EventIn(_Strict):
    title: str = Field(min_length=1, max_length=120)
    event_date: date
    capacity_flag: CapacityFlag = "heavy"

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class EventPatch(_Strict):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    event_date: date | None = None
    capacity_flag: CapacityFlag | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _strip_title(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class EventOut(BaseModel):
    external_id: str
    source: str
    title: str
    event_date: date
    capacity_flag: CapacityFlag
    manual_override: bool
    # A calendar event the owner has not kept yet (Keep / Dismiss on the plan page).
    suggested: bool
    days: int


class CalendarStatus(BaseModel):
    last_calendar_sync_at: datetime | None
    is_stale: bool  # more than 48 hours since the last sync, or never synced
    never_synced: bool


class Countdown(BaseModel):
    date: date
    days: int
    name: str | None = None


class QueueSummary(BaseModel):
    pending: int
    approved_today: int
    cap: int
    overdue_paused: bool
    last_mac_pull_at: str


class NextBlockHint(BaseModel):
    remaining_questions: int
    required_mode: TimingMode


class TodayOut(BaseModel):
    today: date
    countdowns: dict[str, Countdown]
    current_week: WeekComplianceOut | None
    today_capacity: CapacityFlag
    next_exam: EventOut | None
    queue_summary: QueueSummary
    next_block_hint: NextBlockHint | None


class Breakdown(_Strict):
    """Owner-entered ratings per blueprint category; codes are checked by the service."""

    dim1: dict[str, Rating] = Field(default_factory=dict)
    dim2: dict[str, Rating] = Field(default_factory=dict)


class AssessmentIn(_Strict):
    name: str = Field(min_length=1, max_length=80)
    exam_type: AssessmentType
    exam_date: date
    score_value: float | None = None
    score_unit: ScoreUnit
    target_threshold: float
    breakdown: Breakdown | None = None
    clearance_status: ClearanceStatus = "pending"
    notes: str | None = Field(default=None, max_length=1000)
    confirm_school_authorization: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class AssessmentPatch(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    exam_type: AssessmentType | None = None
    exam_date: date | None = None
    score_value: float | None = None
    score_unit: ScoreUnit | None = None
    target_threshold: float | None = None
    breakdown: Breakdown | None = None
    clearance_status: ClearanceStatus | None = None
    notes: str | None = Field(default=None, max_length=1000)
    confirm_school_authorization: bool = False

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class AssessmentOut(BaseModel):
    id: str
    name: str
    exam_type: AssessmentType
    exam_date: date
    score_value: float | None
    score_unit: ScoreUnit
    target_threshold: float
    blueprint_version: str
    breakdown: dict[str, dict[str, Rating]] | None
    clearance_status: ClearanceStatus
    notes: str | None
    created_at: str
    updated_at: str


class ClearanceBanner(BaseModel):
    status: ClearanceStatus
    source_name: str | None
    preferred_exam_date: date
    booked_exam_date: date | None


PlanFlag = Literal[PLAN_FLAGS]  # type: ignore[valid-type]


class PacingSettings(BaseModel):
    """The stored pacing values, for prefilling the plan form."""

    dedicated_start_date: date
    target_exam_date: date
    dedicated_q_target: int
    review_min_per_q: float


class PacingPatch(_Strict):
    target_exam_date: date | None = None
    dedicated_q_target: int | None = Field(default=None, ge=0, le=10000)
    review_min_per_q: float | None = Field(default=None, ge=0.5, le=10)

    @model_validator(mode="after")
    def _something_to_change(self) -> Self:
        if (
            self.target_exam_date is None
            and self.dedicated_q_target is None
            and self.review_min_per_q is None
        ):
            raise ValueError("Give at least one pacing value to change.")
        return self


class DayOverrideIn(_Strict):
    capacity_flag: PlanFlag
    available_minutes: int = Field(ge=0, le=1440)
    planned_questions: int = Field(ge=0, le=400)
    is_stamina_day: bool = False
