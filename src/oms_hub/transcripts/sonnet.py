"""Clean transcripts with Sonnet, and with the OpenAI model when Sonnet cannot.

Sonnet gets the request that OpenAI gets, through the owner's Claude sign-in. Each cleaner is
tried once per cleaning.
"""

import logging
from typing import Protocol

from oms_hub.lecture_cards.claude_cli import ClaudeError, ClaudeText
from oms_hub.llm.domain import CleanResult, ProviderName
from oms_hub.llm.provider import (
    FIXED_TRANSCRIPT_CONSTRAINTS,
    SLIDE_CONSTRAINTS,
    transcript_input,
)
from oms_hub.transcripts.cleaner import TranscriptCleaner
from oms_hub.transcripts.pipeline import TranscriptValidationError, check_cleaned
from oms_hub.transcripts.prompt import ApprovedPrompt

logger = logging.getLogger(__name__)

SONNET = "claude-sonnet-5-6"
# A one-hour lecture took about two minutes in the December 2026 trial. With OpenAI's five
# minutes after it, this must stay under the 15 that WorkerSupervisor calls a stuck worker.
CLEAN_TIMEOUT_SECONDS = 540


class ClaudeWriter(Protocol):
    def write(self, model: str, system: str, prompt: str) -> ClaudeText: ...


class SonnetCleaner:
    def __init__(self, claude: ClaudeWriter, backup: TranscriptCleaner, max_ratio: float) -> None:
        self._claude = claude
        self._backup = backup
        self._max_ratio = max_ratio

    def clean(self, raw_text: str, prompt: ApprovedPrompt, slides: str = "") -> CleanResult:
        try:
            reply = self._claude.write(
                SONNET,
                FIXED_TRANSCRIPT_CONSTRAINTS + (SLIDE_CONSTRAINTS if slides else ""),
                transcript_input(raw_text, prompt, slides),
            )
            check_cleaned(raw_text, reply.text, self._max_ratio)
        except (ClaudeError, TranscriptValidationError) as error:
            logger.warning("Sonnet could not clean a transcript, so OpenAI does it: %s", error)
            return self._backup.clean(raw_text, prompt, slides)
        # The owner's Claude plan covers the call, so it has no cost of its own.
        return CleanResult(
            text=reply.text,
            provider=ProviderName.ANTHROPIC,
            model=SONNET,
            request_id=reply.request_id,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cost_microusd=0,
        )
