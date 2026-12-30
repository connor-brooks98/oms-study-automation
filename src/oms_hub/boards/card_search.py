"""A local, searchable copy of the AnKing Step 1 notes: ``oms-hub boards cards-refresh``.

It lives in its own SQLite file beside the Hub's database, because it holds
AnKing's card text and can always be rebuilt: Hub backups and exports leave it
out. Refreshing only reads from Anki; searching never needs Anki open.
"""

import hashlib
import html
import json
import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from oms_hub.boards.anki_sync import NOTES_INFO_BATCH, SafeAnkiConnect
from oms_hub.boards.clock import parse_utc_iso, to_utc_iso
from oms_hub.boards.local_models import EMBED_BATCH, LocalModels

# In the Hub's data folder.
CARD_COPY_NAME = "anking-search.db"
# The copy is made every night at 3:30, so one missed night shows by late morning.
CARDS_STALE_AFTER = timedelta(hours=30)
CARDS_QUERY = "tag:#AK_Step1_v12::*"
EXTRA_CHARS = 1200
FIRST_AID_CHARS = 300
_CLOZE = re.compile(r"\{\{c(\d+)::(.*?)(?:::[^{}]*?)?\}\}", re.S)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS note (
    note_id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    extra TEXT NOT NULL,
    first_aid TEXT NOT NULL,
    cards TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    vector_hash TEXT,
    vector BLOB
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class CardCopyMissing(RuntimeError):
    """The searchable copy has not been built yet."""


class EmptyAnki(RuntimeError):
    """Anki answered, but without any AnKing Step 1 notes."""


@dataclass(frozen=True)
class SearchCard:
    card_id: int
    label: str
    suspended: bool


@dataclass(frozen=True)
class SearchNote:
    note_id: int
    text: str
    extra: str
    cards: tuple[SearchCard, ...]


@dataclass(frozen=True)
class RefreshResult:
    notes: int
    embedded: int
    removed: int


def clean_field(value: str) -> str:
    """An Anki field as one line of plain text, with cloze answers shown."""
    value = re.sub(r"<(script|style)\b.*?</\1>", " ", value, flags=re.S | re.I)
    value = _CLOZE.sub(r"\2", value)
    value = re.sub(r"\[sound:[^\]]*\]", " ", value)
    value = re.sub(r"<br\s*/?>|</(div|li|p|tr)>", " ; ", value, flags=re.I)
    value = html.unescape(re.sub(r"<[^>]+>", " ", value))
    value = re.sub(r"https?://\S+", " ", value)
    return re.sub(r"\s+", " ", re.sub(r"(\s*;\s*)+", "; ", value)).strip(" ;")


def first_aid_words(tags: Sequence[str]) -> str:
    words: list[str] = []
    for tag in tags:
        if "#FirstAid" not in tag:
            continue
        for part in tag.split("::")[2:]:
            part = re.sub(r"^[\d_\W]+", "", part).replace("_", " ").strip()
            if part and part not in words:
                words.append(part)
    return " > ".join(words)


def document_text(text: str, extra: str, first_aid: str) -> str:
    parts = (text, extra[:EXTRA_CHARS], first_aid[:FIRST_AID_CHARS])
    return " ".join(part for part in parts if part)


def card_labels(raw_text: str, count: int) -> list[str]:
    """What each cloze card hides, in card order; plain numbers when that is unclear."""
    hidden: dict[int, list[str]] = {}
    for number, answer in _CLOZE.findall(raw_text):
        hidden.setdefault(int(number), []).append(clean_field(answer))
    if len(hidden) != count:
        return [f"Card {number}" for number in range(1, count + 1)]
    return [", ".join(filter(None, hidden[key]))[:80] or f"Card {key}" for key in sorted(hidden)]


class CardSearch:
    def __init__(self, path: Path, query: str = CARDS_QUERY) -> None:
        self._path = path
        self._query = query

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path, timeout=30.0)) as connection:
            connection.executescript(_SCHEMA)
            with connection:
                yield connection

    def refreshed_at(self) -> str | None:
        """When the copy was last completed, or ``None`` if it never was."""
        if not self._path.is_file():
            return None
        with self._open() as connection:
            row = connection.execute("SELECT value FROM meta WHERE key='refreshed_at'").fetchone()
        return str(row[0]) if row else None

    def is_stale(self, now: datetime) -> bool:
        """Whether a nightly refresh was missed. A copy that was never made is not stale."""
        value = self.refreshed_at()
        return value is not None and now - parse_utc_iso(value) > CARDS_STALE_AFTER

    def refresh(
        self, anki: SafeAnkiConnect, models: LocalModels, clock: Callable[[], datetime]
    ) -> RefreshResult:
        """Copy the notes from Anki, then embed only those whose text changed.

        Everything is read from Anki before anything is written, and vectors are
        saved a batch at a time, so an interrupted run loses little work.
        """
        note_ids = [int(note_id) for note_id in anki.invoke("findNotes", query=self._query)]
        if not note_ids:
            raise EmptyAnki("Anki has no AnKing notes, so the copy was left as it is.")
        found = anki.invoke("findCards", query=f"({self._query}) is:suspended")
        suspended = {int(card) for card in found}
        rows = []
        for start in range(0, len(note_ids), NOTES_INFO_BATCH):
            batch = note_ids[start : start + NOTES_INFO_BATCH]
            for note in anki.invoke("notesInfo", notes=batch):
                if note:
                    rows.append(_note_row(note, suspended))
        with self._open() as connection:
            before = {row[0] for row in connection.execute("SELECT note_id FROM note")}
            gone = before - {row[0] for row in rows}
            connection.executemany(
                "INSERT INTO note (note_id, text, extra, first_aid, cards, text_hash)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (note_id) DO UPDATE SET"
                " text=excluded.text, extra=excluded.extra, first_aid=excluded.first_aid,"
                " cards=excluded.cards, text_hash=excluded.text_hash",
                rows,
            )
            connection.executemany("DELETE FROM note WHERE note_id=?", [(note,) for note in gone])
        embedded = self._embed_changed(models)
        with self._open() as connection:
            connection.execute(
                "INSERT INTO meta (key, value) VALUES ('refreshed_at', ?)"
                " ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                (to_utc_iso(clock()),),
            )
        return RefreshResult(notes=len(rows), embedded=embedded, removed=len(gone))

    def _embed_changed(self, models: LocalModels) -> int:
        with models.embedding_server():
            model = models.embedding_name()
            with self._open() as connection:
                stale = [
                    (note_id, document_text(text, extra, first_aid), wanted)
                    for note_id, text, extra, first_aid, text_hash, vector_hash in (
                        connection.execute(
                            "SELECT note_id, text, extra, first_aid, text_hash, vector_hash"
                            " FROM note ORDER BY note_id"
                        )
                    )
                    if vector_hash != (wanted := f"{model}:{text_hash}")
                ]
            for start in range(0, len(stale), EMBED_BATCH):
                batch = stale[start : start + EMBED_BATCH]
                vectors = models.embed_documents([text for _, text, _ in batch])
                with self._open() as connection:
                    connection.executemany(
                        "UPDATE note SET vector=?, vector_hash=? WHERE note_id=?",
                        [
                            (vector.astype("<f4").tobytes(), wanted, note_id)
                            for vector, (note_id, _, wanted) in zip(vectors, batch, strict=True)
                        ],
                    )
        return len(stale)

    def nearest(
        self, queries: NDArray[np.float32], model: str, limit: int
    ) -> list[list[tuple[SearchNote, float]]]:
        """For each query vector, the closest notes with their cosine scores, best first."""
        if self.refreshed_at() is None:
            raise CardCopyMissing(
                "The searchable copy of your AnKing cards has not been built yet."
            )
        with self._open() as connection:
            stored = connection.execute(
                "SELECT note_id, vector FROM note"
                " WHERE vector_hash = ? || ':' || text_hash ORDER BY note_id",
                (model,),
            ).fetchall()
            if not stored:
                raise CardCopyMissing(
                    "The searchable copy was built with another model. Refresh it first."
                )
            ids = [row[0] for row in stored]
            matrix = np.frombuffer(b"".join(row[1] for row in stored), dtype="<f4")
            scores = queries @ matrix.reshape(len(ids), -1).T
            found = []
            for row in scores:
                order = np.argsort(-row, kind="stable")[:limit]
                found.append(
                    [(self._note(connection, ids[index]), float(row[index])) for index in order]
                )
        return found

    @staticmethod
    def _note(connection: sqlite3.Connection, note_id: int) -> SearchNote:
        text, extra, cards = connection.execute(
            "SELECT text, extra, cards FROM note WHERE note_id=?", (note_id,)
        ).fetchone()
        return SearchNote(
            note_id, text, extra, tuple(SearchCard(*card) for card in json.loads(cards))
        )


def _note_row(note: dict[str, Any], suspended: set[int]) -> tuple[int, str, str, str, str, str]:
    fields = note.get("fields", {})
    raw = str(fields.get("Text", {}).get("value", ""))
    text = clean_field(raw)
    extra = clean_field(str(fields.get("Extra", {}).get("value", "")))
    first_aid = first_aid_words(note.get("tags", []))
    # AnkiConnect lists a note's cards in card order, which is cloze order.
    cards = [int(card) for card in note.get("cards", [])]
    stored = [
        (card, label, card in suspended)
        for card, label in zip(cards, card_labels(raw, len(cards)), strict=True)
    ]
    digest = hashlib.sha256(document_text(text, extra, first_aid).encode()).hexdigest()
    return int(note["noteId"]), text, extra, first_aid, json.dumps(stored), digest
