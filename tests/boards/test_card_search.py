import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from oms_hub.boards.anki_sync import AnkiUnavailable, PullResult
from oms_hub.boards.card_search import (
    CARDS_QUERY,
    CardCopyMissing,
    CardSearch,
    EmptyAnki,
    card_labels,
    clean_field,
    first_aid_words,
)
from oms_hub.boards.local_models import LocalModelError, LocalModels
from oms_hub.config import Settings
from tests.boards.fake_models import FakeModels
from tests.boards.test_anki_sync import FakeAnki

NOW = datetime(2027, 1, 7, 8, 30, tzinfo=UTC)


class CollectionAnki(FakeAnki):
    """Adds the AnKing-wide queries that the card copy uses."""

    def add(self, note_id: int, text: str, cards: list[int], *, active: bool = False) -> None:
        self.notes[note_id] = {
            "noteId": note_id,
            "fields": {
                "Text": {"value": text, "order": 0},
                "Extra": {"value": "extra words", "order": 1},
            },
            "tags": ["#AK_Step1_v12::#FirstAid::07_Cardio::01_Heart_Failure"],
            "cards": cards,
        }
        if not active:
            self.suspended |= set(cards)

    def answer(self, action: str, params: dict):
        if action == "findNotes" and params["query"].startswith(CARDS_QUERY):
            return list(self.notes)
        if action == "findCards" and params["query"].endswith(") is:suspended"):
            return sorted(self.suspended)
        return super().answer(action, params)


@pytest.fixture
def anki():
    fake = CollectionAnki()
    fake.add(1, "Pericarditis after {{c1::MI}} is {{c2::fibrinous::type}}", [11, 12])
    fake.add(2, "Digoxin inhibits {{c1::Na/K ATPase}}", [21], active=True)
    return fake


@pytest.fixture
def models():
    fake = FakeModels()
    fake.score_of("Pericarditis", 0.8)
    fake.score_of("Digoxin", 0.3)
    return fake


@pytest.fixture
def search(tmp_path):
    return CardSearch(tmp_path / "data" / "anking-search.db")


def _refresh(search, anki, models):
    return search.refresh(anki.client(), models.client(), lambda: NOW)


def test_clean_field_shows_cloze_answers_and_drops_markup():
    raw = (
        "<style>.x{}</style>{{c1::<b>Dressler</b>::syndrome}} &amp; more<br>next"
        "<div>[sound:a.mp3]https://x.test/a end</div>"
    )
    assert clean_field(raw) == "Dressler & more; next end"


def test_labels_follow_cloze_order_and_fall_back_to_numbers():
    text = "{{c2::two}} then {{c1::one}} and {{c1::uno}}"
    assert card_labels(text, 2) == ["one, uno", "two"]
    assert card_labels(text, 3) == ["Card 1", "Card 2", "Card 3"]


def test_first_aid_words_keep_only_first_aid_topics():
    tags = ["#AK_Step1_v12::#FirstAid::07_Cardio::01_Heart_Failure", "#AK_Step1_v12::#UWorld::1"]
    assert first_aid_words(tags) == "Cardio > Heart Failure"


def test_refresh_copies_notes_and_search_needs_no_anki(search, anki, models):
    result = _refresh(search, anki, models)

    assert (result.notes, result.embedded, result.removed) == (2, 2, 0)
    assert search.refreshed_at() == "2027-01-07T08:30:00Z"
    assert set(anki.actions()) == {"findNotes", "findCards", "notesInfo"}
    client = models.client()
    [[first, second]] = search.nearest(
        client.embed_queries(["anything"]), client.embedding_name(), 25
    )
    assert first[0].note_id == 1 and first[1] == pytest.approx(0.8)
    assert [(c.card_id, c.label, c.suspended) for c in first[0].cards] == [
        (11, "MI", True),
        (12, "fibrinous", True),
    ]
    assert second[0].cards[0].suspended is False


def test_refresh_embeds_only_what_changed_and_follows_anki(search, anki, models):
    _refresh(search, anki, models)
    models.embedded.clear()
    anki.suspended -= {11}
    assert _refresh(search, anki, models).embedded == 0
    anki.add(2, "Digoxin slows the {{c1::AV node}}", [21])
    del anki.notes[1]

    result = _refresh(search, anki, models)

    assert (result.notes, result.embedded, result.removed) == (1, 1, 1)
    assert models.embedded == [
        "title: none | text: Digoxin slows the AV node extra words Cardio > Heart Failure"
    ]


def test_another_embedding_model_rebuilds_every_vector(search, anki, models):
    _refresh(search, anki, models)
    models.model = "other.gguf"
    query = np.array([[1.0, 0.0]], dtype=np.float32)
    with pytest.raises(CardCopyMissing, match="another model"):
        search.nearest(query, "other.gguf", 25)
    assert _refresh(search, anki, models).embedded == 2
    assert len(search.nearest(query, "other.gguf", 25)[0]) == 2


def test_a_failed_refresh_keeps_the_last_copy(search, anki, models):
    _refresh(search, anki, models)
    with pytest.raises(AnkiUnavailable):
        _refresh(search, CollectionAnki(closed=True), models)
    with pytest.raises(EmptyAnki):
        _refresh(search, CollectionAnki(), models)
    assert len(search.nearest(np.array([[1.0, 0.0]]), models.model, 25)[0]) == 2


def test_an_interrupted_embedding_run_picks_up_where_it_stopped(search, anki, models):
    models.down = {18931}
    with pytest.raises(LocalModelError):
        _refresh(search, anki, models)
    assert search.refreshed_at() is None
    models.down = set()
    assert _refresh(search, anki, models).embedded == 2


@pytest.mark.parametrize(
    ("answer", "thought"),
    [
        ("B,A", (1, 0)),
        ("B,B", (1,)),
        ("A, J", (0,)),
        ("None.", ()),
        ("maybe", None),
        ("", None),
        (None, None),
    ],
)
def test_gemma_picks_from_the_cards_it_was_shown(models, answer, thought):
    models.pick = lambda prompt: answer
    cards = [("Digoxin", "x" * 900), ("Other", "")]
    [picks] = models.client().pick_cards([("t / p", cards)])
    assert picks.thought == thought
    assert (
        "Topic: t / p\n\nA. Card: Digoxin\nExtra notes: "
        + "x" * 200
        + "\n\nB. Card: Other\nExtra notes: none"
    ) in models.compared


def test_quick_passes_vote_for_the_card_and_not_its_letter(models):
    def pick(prompt):
        return next(line[0] for line in prompt.splitlines() if line.endswith("Card: right"))

    models.pick = pick
    cards = [(name, "") for name in ("w", "x", "right", "y", "z")]
    [picks] = models.client().pick_cards([("t / p", cards)])
    assert (picks.thought, picks.votes) == ((2,), (0, 0, 5, 0, 0))
    assert len(set(models.compared)) > 1
    thinking = [body["chat_template_kwargs"]["enable_thinking"] for body in models.asked]
    assert sorted(thinking) == [False] * 5 + [True]
    assert all(("grammar" in body) != on for body, on in zip(models.asked, thinking, strict=True))


@pytest.mark.parametrize(
    "url", ["https://api.example.com", "http://192.168.1.5:80", "http://127.0.0.1"]
)
def test_settings_refuse_a_model_that_is_not_on_this_computer(url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, judge_url=url)


SERVER = """#!{python}
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"{{}}")
    def log_message(self, *a): pass
HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), H).serve_forever()
"""


def _free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _starting(tmp_path: Path, script: str) -> LocalModels:
    server, model = tmp_path / "llama-server", tmp_path / "gemma.gguf"
    server.write_text(script)
    server.chmod(0o755)
    model.touch()
    url = f"http://127.0.0.1:{_free_port()}"
    return LocalModels(embedding_url=url, judge_url=url, server_path=server, judge_model=model)


def test_a_model_server_runs_only_while_it_is_needed(tmp_path):
    models = _starting(tmp_path, SERVER.format(python=sys.executable))
    url = models._judge_url
    with models.judge_server():
        assert models._healthy(url)
    assert not models._healthy(url)


def test_a_model_server_that_cannot_start_says_so(tmp_path):
    with pytest.raises(LocalModelError, match="stopped while it was starting"):
        with _starting(tmp_path, "#!/bin/sh\nexit 1\n").judge_server():
            pass
    with pytest.raises(LocalModelError, match="names no model"):
        with _starting(tmp_path, "").embedding_server():
            pass


def test_the_copy_is_outside_the_hub_database(boards, search, anki, models):
    _refresh(search, anki, models)
    with closing(sqlite3.connect(search._path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM note").fetchone() == (2,)
    assert "Pericarditis" not in boards.get("/api/boards/export").text


def test_cards_refresh_command_reports_what_it_did(tmp_path, anki, models, monkeypatch, capsys):
    import argparse

    from oms_hub import cli

    settings = Settings(_env_file=None, data_dir=tmp_path)
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "SafeAnkiConnect", anki.client)
    monkeypatch.setattr(cli, "local_models", lambda _: models.client())
    opened = []

    def wait(_):  # an idle Anki may have closed since the last copy
        opened.append(anki.closed)
        anki.closed = False
        return 0

    monkeypatch.setattr(cli, "wait_for_anki_job", wait)
    anki.closed = True
    assert cli.boards_cards_refresh(argparse.Namespace()) == 0
    assert capsys.readouterr().out == (
        "reports: notes=2 embedded=2 removed=0\nlectures: notes=2 embedded=2 removed=0\n"
        "related: suggested=0\nsend: waiting=0\n"
    )
    assert opened == [True, False, False]

    # What an approval could not send goes last, also when the copies fail.
    sent = []

    def pull(service, client):
        sent.append(opened[-1])
        return PullResult(synced=["a"])

    monkeypatch.setattr(cli, "pull_approved_queue", pull)
    assert cli.boards_cards_refresh(argparse.Namespace()) == 0
    assert "synced=1" in capsys.readouterr().out.splitlines()[-1]
    monkeypatch.setattr(cli, "wait_for_anki_job", lambda _: None)
    assert cli.boards_cards_refresh(argparse.Namespace()) == 1
    assert "Anki is not open" in capsys.readouterr().err
    assert len(sent) == 2
