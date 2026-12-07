"""A realistic nested JSON schema (unions, optionals, bounded arrays) for provider tests.

Frozen from the retired quiz-extraction contract so provider schema handling keeps
its coverage without depending on removed feature code.
"""

import json
from pathlib import Path
from typing import Any


def structured_output_schema() -> dict[str, Any]:
    path = Path(__file__).parent / "fixtures" / "structured_output_schema.json"
    return json.loads(path.read_text(encoding="utf-8"))
