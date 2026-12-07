from sqlalchemy import select

from oms_hub.db import Database
from oms_hub.llm.catalog import FALLBACK_MODELS
from oms_hub.llm.domain import LLMTask, ProviderName
from oms_hub.llm.repository import DEFAULT_MODELS
from oms_hub.models import LLMTaskAssignmentModel


def test_fresh_database_seeds_every_task_with_openai_defaults(tmp_path):
    database = Database(f"sqlite:///{tmp_path / 'fresh.db'}")

    database.migrate()
    database.migrate()

    with database.session() as session:
        rows = {
            row.task: (row.provider, row.model)
            for row in session.scalars(select(LLMTaskAssignmentModel)).all()
        }
    database.close()

    openai = (ProviderName.OPENAI.value, DEFAULT_MODELS[ProviderName.OPENAI])
    assert set(rows) == {task.value for task in LLMTask}
    assert rows[LLMTask.TRANSCRIPTS.value] == openai
    assert rows[LLMTask.ACCURACY_REVIEW.value] == (
        ProviderName.OPENROUTER.value,
        FALLBACK_MODELS[ProviderName.OPENROUTER][0],
    )
