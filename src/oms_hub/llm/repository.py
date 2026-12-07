from sqlalchemy.orm import Session

from oms_hub.db import Database
from oms_hub.llm.domain import ProviderName, ProviderPreference
from oms_hub.models import LLMProviderSettingModel

DEFAULT_MODEL = "gpt-5.2"


class LLMSettingsRepository:
    """The OpenAI model and last connection test, stored in llm_provider_settings.

    Rows that older releases kept for other providers are left untouched.
    """

    def __init__(self, database: Database, *, default_model: str = DEFAULT_MODEL) -> None:
        self.database = database
        self.default_model = validated_model(default_model)
        with self.database.session() as session:
            if session.get(LLMProviderSettingModel, ProviderName.OPENAI.value) is None:
                session.add(
                    LLMProviderSettingModel(
                        provider=ProviderName.OPENAI.value,
                        model=self.default_model,
                        active=True,
                    )
                )

    def get(self) -> ProviderPreference:
        with self.database.session() as session:
            return _preference(self._row(session))

    def set_model(self, model: str) -> ProviderPreference:
        normalized = validated_model(model)
        with self.database.session() as session:
            stored = self._row(session)
            stored.model = normalized
            _clear(stored)
            session.flush()
            return _preference(stored)

    def record_test(
        self,
        *,
        state: str,
        tested_at: str,
        diagnostic_source: str | None = None,
        diagnostic_message: str | None = None,
        http_status: int | None = None,
        provider_request_id: str | None = None,
    ) -> ProviderPreference:
        with self.database.session() as session:
            stored = self._row(session)
            stored.last_test_state = state
            stored.last_tested_at = tested_at
            stored.diagnostic_source = diagnostic_source
            stored.diagnostic_message = diagnostic_message
            stored.http_status = http_status
            stored.provider_request_id = provider_request_id
            session.flush()
            return _preference(stored)

    def clear_test(self) -> ProviderPreference:
        with self.database.session() as session:
            stored = self._row(session)
            _clear(stored)
            session.flush()
            return _preference(stored)

    @staticmethod
    def _row(session: Session) -> LLMProviderSettingModel:
        stored = session.get(LLMProviderSettingModel, ProviderName.OPENAI.value)
        if stored is None:
            raise KeyError(ProviderName.OPENAI.value)
        return stored


def validated_model(model: str) -> str:
    normalized = model.strip()
    if not normalized:
        raise ValueError("model cannot be empty")
    if len(normalized) > 200:
        raise ValueError("model is too long")
    return normalized


def _clear(stored: LLMProviderSettingModel) -> None:
    stored.last_test_state = None
    stored.last_tested_at = None
    stored.diagnostic_source = None
    stored.diagnostic_message = None
    stored.http_status = None
    stored.provider_request_id = None


def _preference(stored: LLMProviderSettingModel) -> ProviderPreference:
    return ProviderPreference(
        provider=ProviderName.OPENAI,
        model=stored.model,
        last_test_state=stored.last_test_state,
        last_tested_at=stored.last_tested_at,
        diagnostic_source=stored.diagnostic_source,
        diagnostic_message=stored.diagnostic_message,
        http_status=stored.http_status,
        provider_request_id=stored.provider_request_id,
    )
