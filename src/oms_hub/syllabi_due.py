"""Which uploaded syllabi School Scout should read now.

A cron job runs this first and starts the assistant only when a syllabus is waiting.
"""

import json
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

# A syllabus that still cannot be read after this long would only wake the assistant for
# nothing. Its class page tells the owner to upload it again.
TRY_FOR = timedelta(days=1)


def due(syllabi: Iterable[Mapping[str, Any]], now: datetime) -> list[Mapping[str, Any]]:
    """``syllabi`` as waiting_syllabi."""
    return [
        row for row in syllabi if now - datetime.fromisoformat(row["uploaded_at"]) < TRY_FOR
    ]


def report(rows: list[Mapping[str, Any]]) -> str:
    """What the cron job prints. Its last line keeps the assistant asleep when nothing waits."""
    if not rows:
        return json.dumps({"wakeAgent": False})
    return "\n".join(["Syllabi to read now:", *map(json.dumps, rows)])
