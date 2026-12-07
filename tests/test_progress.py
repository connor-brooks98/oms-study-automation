import pytest

from oms_hub.domain import StepStatus, V2StepName
from oms_hub.progress import LectureOverallStatus, overall_status


@pytest.mark.parametrize('retired_status', [None, *StepStatus])
def test_materials_complete_regardless_of_retired_quiz_and_summary_steps(retired_status):
    steps = V2StepName.first_release()
    assert {step.value for step in steps}.isdisjoint({'quiz_published', 'summary_filed'})
    assert len(steps) == 10
    statuses = {step.value: StepStatus.COMPLETE.value for step in steps}
    if retired_status:
        statuses['quiz_published'] = retired_status.value
        statuses['summary_filed'] = retired_status.value
    assert overall_status(statuses) == LectureOverallStatus.COMPLETE


@pytest.mark.parametrize('state,expected', [
    ('waiting', LectureOverallStatus.PROCESSING), ('failed', LectureOverallStatus.FAILED),
    ('needs_review', LectureOverallStatus.NEEDS_REVIEW),
])
def test_real_incomplete_ingestion_remains_visible(state, expected):
    statuses = {step.value: 'complete' for step in V2StepName.first_release()}
    statuses['transcript_cleaned'] = state
    assert overall_status(statuses) is expected
