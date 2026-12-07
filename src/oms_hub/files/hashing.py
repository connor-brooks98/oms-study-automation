"""Stable digests of JSON-compatible payloads."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel


def canonical_payload_sha256(value: Any) -> str:
    """SHA-256 of sorted, compact JSON; models exclude their own ``payload_sha256``."""
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude={"payload_sha256"})
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()
