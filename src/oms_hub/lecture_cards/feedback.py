"""What the owner's choices on earlier decks tell Claude when it builds the next one.

Owner, December 24, 2026: the cards they said no to should teach the next round which cards to
choose and how to write them. Claude does both, so the choices go into its instructions.
"""

import html
import re
from collections import Counter
from collections.abc import Sequence

from sqlalchemy import select

from oms_hub.db import Database
from oms_hub.lecture_cards.anki_deck import WRITTEN_COURSES
from oms_hub.lecture_cards.models import LectureCardFeedbackModel
from oms_hub.models import LectureModel

# Enough to show a pattern without crowding out the lecture. This lecture's own come first,
# then its course's, then the newest.
LIMITS = {"rejected": 30, "edited": 20, "added": 10}
MAX_CHARS = 400


def past_choices(database: Database, lecture_id: int) -> str:
    """The owner's choices that fit this lecture, or an empty string when there are none.

    EPC and OPP decks are written by other rules, so they learn only from each other.
    """
    with database.session() as session:
        lecture = session.get(LectureModel, lecture_id)
        if lecture is None:
            return ""
        written = WRITTEN_COURSES.match(lecture.subject) is not None
        found = [
            (row, subject)
            for row, subject in session.execute(
                select(LectureCardFeedbackModel, LectureModel.subject)
                .join(LectureModel, LectureModel.id == LectureCardFeedbackModel.lecture_id)
                .order_by(LectureCardFeedbackModel.decided_at.desc())
            )
            if (WRITTEN_COURSES.match(subject) is not None) is written
        ]
        found.sort(key=lambda pair: (pair[0].lecture_id != lecture_id, pair[1] != lecture.subject))
        parts = []
        for action, limit in LIMITS.items():
            # A deck that was built and reviewed again can hold the same choice twice.
            lines = dict.fromkeys(
                _line(row, subject, row.lecture_id == lecture_id)
                for row, subject in found
                if row.action == action
            )
            parts += list(lines)[:limit]
        if not parts:
            return ""
        reasons = _reasons([row for row, _ in found])
    return "<past_choices>\n" + "\n".join([*reasons, *parts]) + "\n</past_choices>"


def _reasons(rows: Sequence[LectureCardFeedbackModel]) -> list[str]:
    counts = Counter(row.reason for row in rows if row.action == "rejected" and row.reason)
    if not counts:
        return []
    listed = ", ".join(f"{_words(reason)} {count}" for reason, count in counts.most_common())
    return [f"Reasons given for rejected cards so far: {listed}."]


def _line(row: LectureCardFeedbackModel, subject: str, same: bool) -> str:
    where = "this same lecture" if same else subject
    kind = "own" if row.kind == "custom" else "AnKing"
    if row.action == "added":
        return f"- Added by the student ({where}): {_card(row.text_after, row.extra_after)}"
    before = _card(row.text_before, row.extra_before)
    if row.action == "edited":
        after = _card(
            row.text_before if row.text_after is None else row.text_after,
            row.extra_before if row.extra_after is None else row.extra_after,
        )
        return f"- Changed ({where}, {kind} card): {before} => {after}"
    why = ", ".join(filter(None, [_words(row.reason or ""), _short(row.note or "")]))
    return f"- Rejected ({where}, {kind} card, {why or 'no reason given'}): {before}"


def _card(front: str | None, back: str | None) -> str:
    return " | back: ".join(filter(None, [_short(front or ""), _short(back or "")]))


def _words(reason: str) -> str:
    return reason.replace("_", " ")


def _short(text: str) -> str:
    """Card HTML on one line, with only bold, underline and italics, which are part of the style."""
    text = re.sub(r"<img\b[^>]*>", "[picture]", text)
    text = html.unescape(re.sub(r"<(?!/?[bui]>)[^>]*>", " ", text))
    text = " ".join(text.split())
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS].rstrip() + "..."
