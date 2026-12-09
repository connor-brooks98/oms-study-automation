from pydantic import BaseModel, Field

from oms_hub.transcripts.prompt import MAX_PROMPT_BYTES


class CredentialUpdate(BaseModel):
    credential: str = Field(default="", max_length=8192)


class ModelUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=200)


class PromptUpdate(BaseModel):
    # Characters never outnumber UTF-8 bytes; the store enforces the byte limit.
    text: str = Field(max_length=MAX_PROMPT_BYTES)
