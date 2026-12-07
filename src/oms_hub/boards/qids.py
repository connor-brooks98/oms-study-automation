"""Missed-QID paste parsing. ``boards.js`` ``parseQids`` mirrors this exactly
(shared cases: ``tests/fixtures/boards_qid_cases.json``)."""

import re

MAX_QID_LENGTH = 32
_SEPARATORS = re.compile(r"[\s,;]+")
_PREFIX = re.compile(r"^(?:qid[:#-]?|#)", re.IGNORECASE)
_QID = re.compile(rf"^[A-Za-z0-9-]{{1,{MAX_QID_LENGTH}}}$")


class InvalidQid(ValueError):
    def __init__(self, token: str) -> None:
        super().__init__(f"“{token}” is not a QID (letters, digits and dashes, up to 32).")
        self.token = token


def parse_qids(raw: str) -> list[str]:
    """Split on commas, semicolons and whitespace; drop a leading ``QID``/``#``;
    keep each QID verbatim (leading zeros too); de-duplicate in order."""
    seen: dict[str, None] = {}
    for token in _SEPARATORS.split(raw):
        qid = _PREFIX.sub("", token)
        if not qid:
            continue
        if not _QID.match(qid):
            raise InvalidQid(token)
        seen.setdefault(qid, None)
    return list(seen)
