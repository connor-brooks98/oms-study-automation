from oms_hub.llm.domain import (
    CleanResult,
    DiagnosticSource,
    LLMRequestError,
    ProviderConnection,
)
from oms_hub.llm.provider import LLMProvider
from oms_hub.llm.repository import LLMSettingsRepository
from oms_hub.security.secret_store import SecretStore
from oms_hub.transcripts.prompt import ApprovedPrompt

OPENAI_SECRET_KEY = "openai-api-key"


class LLMService:
    """Transcript cleaning through OpenAI with the model chosen in Settings."""

    def __init__(
        self,
        settings: LLMSettingsRepository,
        secrets: SecretStore,
        provider: LLMProvider,
    ) -> None:
        self.settings = settings
        self.secrets = secrets
        self.provider = provider

    def clean(self, raw_text: str, prompt: ApprovedPrompt, slides: str = "") -> CleanResult:
        # Read the model and key per call so Settings changes apply without restart.
        model = self.settings.get().model
        return self.provider.clean(
            raw_text, prompt, slides=slides, api_key=self.credential(), model=model
        )

    def test_connection(self) -> ProviderConnection:
        return self.provider.test_connection(self.credential(), self.settings.get().model)

    def list_models(self) -> tuple[str, ...]:
        return self.provider.list_models(self.credential())

    def save_credential(self, value: str) -> None:
        self.secrets.set(OPENAI_SECRET_KEY, value)

    def credential_configured(self) -> bool:
        try:
            value = self.secrets.get(OPENAI_SECRET_KEY)
        except Exception:  # noqa: BLE001 - read-only status fails closed
            return False
        return bool(value and value.strip())

    def credential(self) -> str:
        value = self.secrets.get(OPENAI_SECRET_KEY)
        if not value or not value.strip():
            raise LLMRequestError(
                "OpenAI credential is not configured",
                source=DiagnosticSource.AUTHENTICATION,
            )
        return value
